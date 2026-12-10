"""Tests for the provider and extractor layers.

These cover the behaviours that the pipeline depends on and that the
offline simulator alone cannot reach:

* retry then success;
* retry budget exhausted;
* timeout and URL errors;
* non-retryable HTTP errors (400 / 401 must not be retried);
* transport retry budget not stacking with the extractor's own retry;
* statistics after a concurrent batch fails;
* cache hits;
* a repeated run;
* failure status and error text reaching the database.

Everything runs offline: the providers are fakes that raise typed errors or
return canned payloads, and the extractor is exercised against a throwaway
SQLite database in a temp directory. No network, no real model, no cost.

Run with:  python tests/test_pipeline.py
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import socket
import sqlite3
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from llmx import extract  # noqa: E402
from llmx.providers import (  # noqa: E402
    BaseProvider,
    LocalSimulatorProvider,
    NonRetryableProviderError,
    OpenAICompatibleProvider,
    ProviderError,
    RetryableProviderError,
    build_provider,
    is_retryable_status,
)

# The retry backoff is skipped so the suite stays fast.
extract.time.sleep = lambda *_: None


# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------
TEXTS = [
    "物流太慢了，下单到收货等了九天",
    "发货很快，两三天就到了，性价比很高",
    "人参发霉了，肉苁蓉都没干",
    "味道不错，包装也很精美",
]


def make_db(tmp: Path, tag: str = "t", n_reviews: int = 8) -> sqlite3.Connection:
    """A throwaway database with the LLM tables and a few reviews."""
    path = tmp / f"{tag}.db"
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(
        """
        CREATE TABLE reviews (
            id INTEGER PRIMARY KEY,
            product_id TEXT NOT NULL,
            review_date TEXT NOT NULL,
            rating INTEGER NOT NULL,
            sentiment TEXT NOT NULL,
            review_text TEXT NOT NULL,
            is_informative INTEGER NOT NULL DEFAULT 1
        );
        """
    )
    for i in range(n_reviews):
        conn.execute(
            "INSERT INTO reviews VALUES (?,?,?,?,?,?,1)",
            (i + 1, "P1", "2024-01-01", 3, "neutral", TEXTS[i % len(TEXTS)]),
        )
    conn.commit()
    extract.init_llm_schema(conn)
    # Register the connection for cleanup: on Windows an open handle blocks
    # the removal of the temp directory.
    _OPEN_CONNECTIONS.append(conn)
    return conn


_OPEN_CONNECTIONS: list[sqlite3.Connection] = []


def _close_connections() -> None:
    while _OPEN_CONNECTIONS:
        try:
            _OPEN_CONNECTIONS.pop().close()
        except Exception:  # pragma: no cover - best effort cleanup
            pass


class FakeProvider(BaseProvider):
    """Raises a scripted sequence of errors, then succeeds.

    ``errors`` is a list of exceptions raised in order; once it is
    exhausted the provider returns a valid payload. Set ``fail_forever``
    to fail every call.
    """

    name = "fake"

    # This fake does not retry transport failures on its own, so the
    # extractor's own retry budget is what applies. Declared on the class so
    # a subclass can override it.
    retries_transport = False

    def __init__(self, errors=None, fail_forever: bool = False, **kwargs):
        super().__init__(model="fake", **kwargs)
        self.errors = list(errors or [])
        self.fail_forever = fail_forever
        self.calls = 0

    def complete(self, messages, **kwargs):
        self.calls += 1
        if self.fail_forever:
            raise RetryableProviderError("boom")
        if self.errors:
            raise self.errors.pop(0)
        return _ok_response(messages)


def _ok_payload() -> dict:
    return {
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        [{"index": 0, "mentions": []}],
                        ensure_ascii=False,
                    )
                }
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }


def _ok_response(messages=None):
    """A valid LLMResponse covering every review in the batch.

    A payload that answers only the first review of a batch is a schema
    violation, and the extractor would (correctly) retry it.
    """
    from llmx.providers import LLMResponse

    count = 1
    if messages:
        for message in messages:
            if message.get("role") == "user" and "### 评论" in message.get("content", ""):
                count = message["content"].count("### 评论")
                break
    text = json.dumps(
        [{"index": i, "mentions": []} for i in range(count)], ensure_ascii=False
    )
    payload = {
        "choices": [{"message": {"content": text}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }
    return LLMResponse(text=text, model="fake", raw=payload)


# --------------------------------------------------------------------------
# Provider: error classification
# --------------------------------------------------------------------------
def test_http_status_classification():
    """4xx is permanent except for the transient ones; 5xx is transient."""
    assert is_retryable_status(429)
    assert is_retryable_status(408)
    assert is_retryable_status(500)
    assert is_retryable_status(503)
    assert not is_retryable_status(400)
    assert not is_retryable_status(401)
    assert not is_retryable_status(403)
    assert not is_retryable_status(404)


def test_provider_raises_retryable_for_503():
    """A 503 must produce a retryable error, not a generic one."""
    provider = OpenAICompatibleProvider(
        model="deepseek-chat", base_url="http://x.invalid", api_key="k", max_retries=1
    )
    provider._post = lambda url, payload: (_ for _ in ()).throw(
        ProviderError("HTTP 503: unavailable")
    )
    # Build the error the same way the transport does.
    err = provider._http_error(503, "unavailable")
    assert isinstance(err, RetryableProviderError)
    assert err.retryable is True


def test_provider_raises_non_retryable_for_400_and_401():
    """400 and 401 must not be retried."""
    provider = OpenAICompatibleProvider(
        model="deepseek-chat", base_url="http://x.invalid", api_key="k", max_retries=1
    )
    for status in (400, 401, 403, 404):
        err = provider._http_error(status, "bad")
        assert isinstance(err, NonRetryableProviderError), status
        assert err.retryable is False


def test_network_error_is_retryable():
    """A timeout or a refused connection is transient."""
    provider = OpenAICompatibleProvider(
        model="deepseek-chat", base_url="http://x.invalid", api_key="k", max_retries=1
    )
    for exc in (
        urllib.error.URLError("name resolution failed"),
        socket.timeout("timed out"),
        TimeoutError("timed out"),
        ConnectionError("connection refused"),
    ):
        err = provider._transport_error(exc)
        assert isinstance(err, RetryableProviderError), exc
        assert err.retryable is True


def test_unknown_error_is_not_retryable():
    """An unexpected exception type is permanent: retrying will not help."""
    provider = OpenAICompatibleProvider(
        model="deepseek-chat", base_url="http://x.invalid", api_key="k", max_retries=1
    )
    err = provider._transport_error(ValueError("bad payload"))
    assert isinstance(err, NonRetryableProviderError)


def test_urllib_path_converts_http_error():
    """The urllib branch must convert an HTTPError into a typed error."""
    provider = OpenAICompatibleProvider(
        model="deepseek-chat", base_url="http://x.invalid", api_key="k", max_retries=1
    )

    def raise_http(request, timeout=None):
        raise urllib.error.HTTPError(
            "http://x.invalid", 429, "Too Many Requests", {}, None
        )

    original = urllib.request.urlopen
    urllib.request.urlopen = raise_http
    try:
        provider._post("http://x.invalid/v1/chat/completions", {})
    except ProviderError as exc:
        assert isinstance(exc, RetryableProviderError)
        assert "429" in str(exc)
    else:
        raise AssertionError("expected a ProviderError")
    finally:
        urllib.request.urlopen = original


def test_urllib_path_converts_network_error():
    """A URLError must become a retryable ProviderError, not escape."""
    provider = OpenAICompatibleProvider(
        model="deepseek-chat", base_url="http://x.invalid", api_key="k", max_retries=1
    )

    def raise_url(request, timeout=None):
        raise urllib.error.URLError("connection refused")

    original = urllib.request.urlopen
    urllib.request.urlopen = raise_url
    try:
        provider._post("http://x.invalid/v1/chat/completions", {})
    except ProviderError as exc:
        assert isinstance(exc, RetryableProviderError)
    else:
        raise AssertionError("expected a ProviderError")
    finally:
        urllib.request.urlopen = original


# --------------------------------------------------------------------------
# Provider: retry behaviour
# --------------------------------------------------------------------------
def test_provider_retries_then_succeeds():
    """A transient failure is retried and the call then succeeds."""
    provider = OpenAICompatibleProvider(
        model="deepseek-chat", base_url="http://x.invalid", api_key="k", max_retries=3
    )
    calls = {"n": 0}

    def flaky(url, payload):
        calls["n"] += 1
        if calls["n"] < 3:
            raise RetryableProviderError("HTTP 503: unavailable")
        return _ok_payload()

    provider._post = flaky
    response = provider.complete([{"role": "user", "content": "x"}])
    assert calls["n"] == 3
    assert response.text


def test_provider_retry_budget_is_bounded():
    """A permanently failing endpoint is called at most max_retries times."""
    provider = OpenAICompatibleProvider(
        model="deepseek-chat", base_url="http://x.invalid", api_key="k", max_retries=3
    )
    calls = {"n": 0}

    def always_fail(url, payload):
        calls["n"] += 1
        raise RetryableProviderError("HTTP 503: unavailable")

    provider._post = always_fail
    try:
        provider.complete([{"role": "user", "content": "x"}])
    except ProviderError as exc:
        assert isinstance(exc, RetryableProviderError)
    else:
        raise AssertionError("expected a ProviderError")
    assert calls["n"] == 3


def test_provider_does_not_retry_non_retryable():
    """A 401 must be attempted exactly once."""
    provider = OpenAICompatibleProvider(
        model="deepseek-chat", base_url="http://x.invalid", api_key="k", max_retries=3
    )
    calls = {"n": 0}

    def always_401(url, payload):
        calls["n"] += 1
        raise NonRetryableProviderError("HTTP 401: invalid api key")

    provider._post = always_401
    try:
        provider.complete([{"role": "user", "content": "x"}])
    except NonRetryableProviderError:
        pass
    else:
        raise AssertionError("expected a NonRetryableProviderError")
    assert calls["n"] == 1, "a 401 must not be retried"


def test_provider_exhaustion_raises_typed_error_not_unbound():
    """Regression: exhausting the budget must raise a typed error.

    The old implementation used a `for ... else` whose `break` skipped the
    `else` clause, so `data` was read while unbound and an
    UnboundLocalError escaped instead of a ProviderError.
    """
    provider = OpenAICompatibleProvider(
        model="deepseek-chat", base_url="http://x.invalid", api_key="k", max_retries=2
    )

    def always_fail(url, payload):
        raise RetryableProviderError("HTTP 503: unavailable")

    provider._post = always_fail
    try:
        provider.complete([{"role": "user", "content": "x"}])
    except ProviderError as exc:
        assert not isinstance(exc, UnboundLocalError)
        assert "503" in str(exc)
    else:
        raise AssertionError("expected a ProviderError")


# --------------------------------------------------------------------------
# Extractor: retry and statistics
# --------------------------------------------------------------------------
def test_extractor_retries_then_succeeds():
    """The extractor retries a failed batch and the run still succeeds."""
    with _temp_dir() as td:
        tmp = Path(td)
        conn = make_db(tmp, n_reviews=4)
        reviews = extract.fetch_reviews(conn)
        provider = FakeProvider(errors=[RetryableProviderError("boom")])
        engine = extract.Extractor(
            provider=provider, conn=conn, model="fake", batch_size=4,
            concurrency=1, max_retries=3,
            cache=extract.ResponseCache(path=str(tmp / "c.jsonl")),
        )
        summary = engine.run(reviews)
        data = summary.to_dict()
        assert provider.calls == 2, "one failure then one success"
        assert data["reviews_ok"] == len(reviews)
        assert data["reviews_failed"] == 0


def test_extractor_retry_exhausted_marks_failures():
    """When the budget is exhausted the reviews are counted as failures."""
    with _temp_dir() as td:
        tmp = Path(td)
        conn = make_db(tmp, n_reviews=4)
        reviews = extract.fetch_reviews(conn)
        provider = FakeProvider(fail_forever=True)
        engine = extract.Extractor(
            provider=provider, conn=conn, model="fake", batch_size=4,
            concurrency=1, max_retries=3,
            cache=extract.ResponseCache(path=str(tmp / "c.jsonl")),
        )
        summary = engine.run(reviews)
        data = summary.to_dict()
        assert data["reviews_failed"] == len(reviews)
        assert data["reviews_ok"] == 0
        assert data["reviews_ok"] + data["reviews_failed"] == len(reviews)
        assert provider.calls == 3, "one batch, three attempts"


def test_extractor_does_not_retry_non_retryable_error():
    """A non-retryable provider error is attempted once per batch."""
    with _temp_dir() as td:
        tmp = Path(td)
        conn = make_db(tmp, n_reviews=4)
        reviews = extract.fetch_reviews(conn)
        provider = FakeProvider(
            errors=[NonRetryableProviderError("HTTP 401: bad key")] * 10
        )
        engine = extract.Extractor(
            provider=provider, conn=conn, model="fake", batch_size=4,
            concurrency=1, max_retries=3,
            cache=extract.ResponseCache(path=str(tmp / "c.jsonl")),
        )
        summary = engine.run(reviews)
        assert provider.calls == 1, "a 401 must not be retried"
        assert summary.to_dict()["reviews_failed"] == 4


def test_provider_and_extractor_retries_do_not_stack():
    """The total number of requests must not be the product of both budgets.

    The provider retries transport failures itself; the extractor must not
    repeat a call the provider already gave up on.
    """
    with _temp_dir() as td:
        tmp = Path(td)
        conn = make_db(tmp, n_reviews=4)
        reviews = extract.fetch_reviews(conn)

        class RetryingProvider(FakeProvider):
            """Retries transport failures internally, like the real one."""

            retries_transport = True
            max_retries = 3

            def complete(self, messages, **kwargs):
                self.calls += 1
                raise RetryableProviderError("HTTP 503: unavailable")

        provider = RetryingProvider()
        engine = extract.Extractor(
            provider=provider, conn=conn, model="fake", batch_size=4,
            concurrency=1, max_retries=3,
            cache=extract.ResponseCache(path=str(tmp / "c.jsonl")),
        )
        summary = engine.run(reviews)
        # One batch -> the provider tried its own budget and gave up; the
        # extractor must not call it again.
        assert provider.calls == 1, (
            f"expected 1 provider call, got {provider.calls} "
            f"(budgets stacked)"
        )
        assert summary.to_dict()["reviews_failed"] == 4


def test_concurrent_batch_failure_is_still_counted():
    """A batch that raises must not vanish from the statistics."""
    with _temp_dir() as td:
        tmp = Path(td)
        conn = make_db(tmp, n_reviews=8)
        reviews = extract.fetch_reviews(conn)

        class ExplodingProvider(BaseProvider):
            name = "exploding"
            retries_transport = False

            def complete(self, messages, **kwargs):
                raise RuntimeError("unexpected boom")

        provider = ExplodingProvider()
        engine = extract.Extractor(
            provider=provider, conn=conn, model="exploding", batch_size=2,
            concurrency=4, max_retries=1,
            cache=extract.ResponseCache(path=str(tmp / "c.jsonl")),
        )
        summary = engine.run(reviews)
        data = summary.to_dict()
        assert data["reviews_ok"] + data["reviews_failed"] == len(reviews), (
            f"reviews vanished: {data}"
        )
        assert data["reviews_failed"] == len(reviews)
        # The crash must also be recorded, not silently swallowed.
        raw = conn.execute(
            "SELECT problems FROM llm_raw_responses WHERE run_id = ?", (summary.run_id,)
        ).fetchall()
        assert any("boom" in row["problems"] for row in raw)


def test_sequential_crash_leaves_consistent_run_row():
    """A crash must close the run record and flush the cache."""
    with _temp_dir() as td:
        tmp = Path(td)
        conn = make_db(tmp, n_reviews=4)
        reviews = extract.fetch_reviews(conn)
        cache_path = str(tmp / "c.jsonl")

        class ExplodingProvider(BaseProvider):
            name = "exploding"
            retries_transport = False

            def complete(self, messages, **kwargs):
                raise RuntimeError("boom")

        engine = extract.Extractor(
            provider=ExplodingProvider(), conn=conn, model="exploding",
            batch_size=2, concurrency=1, max_retries=1,
            cache=extract.ResponseCache(path=cache_path),
        )
        summary = engine.run(reviews)
        row = conn.execute(
            "SELECT * FROM llm_runs WHERE id = ?", (summary.run_id,)
        ).fetchone()
        assert row["finished_at"] is not None, "the run record must be closed"
        assert row["reviews_ok"] + row["reviews_failed"] == len(reviews)
        assert os.path.exists(cache_path), "the cache must be flushed"


# --------------------------------------------------------------------------
# Extractor: persistence
# --------------------------------------------------------------------------
def test_failure_status_and_error_text_are_stored():
    """A failed review keeps its status and the error that caused it."""
    with _temp_dir() as td:
        tmp = Path(td)
        conn = make_db(tmp, n_reviews=4)
        reviews = extract.fetch_reviews(conn)
        provider = FakeProvider(
            errors=[RetryableProviderError("HTTP 503: service down")] * 20
        )
        engine = extract.Extractor(
            provider=provider, conn=conn, model="fake", batch_size=2,
            concurrency=1, max_retries=2,
            cache=extract.ResponseCache(path=str(tmp / "c.jsonl")),
        )
        summary = engine.run(reviews)

        statuses = conn.execute(
            "SELECT review_id, status, error FROM llm_review_status WHERE run_id = ?",
            (summary.run_id,),
        ).fetchall()
        assert len(statuses) == 4
        assert all(row["status"] == "failed" for row in statuses)
        assert all("503" in row["error"] for row in statuses), (
            "the error text must survive into the ledger"
        )

        # And the raw-response log carries it too.
        raw = conn.execute(
            "SELECT problems, request_hash FROM llm_raw_responses WHERE run_id = ?",
            (summary.run_id,),
        ).fetchall()
        assert all(row["problems"] for row in raw), "problems must not be empty"
        assert all(row["request_hash"] for row in raw), (
            "request_hash must be populated so the audit trail is usable"
        )


def test_successful_status_is_recorded():
    """A successful review is marked 'ok' in the ledger."""
    with _temp_dir() as td:
        tmp = Path(td)
        conn = make_db(tmp, n_reviews=4)
        reviews = extract.fetch_reviews(conn)
        provider = LocalSimulatorProvider(model="local-sim", latency_ms=0, error_rate=0.0)
        engine = extract.Extractor(
            provider=provider, conn=conn, model="local-sim", batch_size=2,
            concurrency=1, max_retries=2,
            cache=extract.ResponseCache(path=str(tmp / "c.jsonl")),
        )
        summary = engine.run(reviews)
        rows = conn.execute(
            "SELECT status FROM llm_review_status WHERE run_id = ?", (summary.run_id,)
        ).fetchall()
        assert len(rows) == 4
        assert all(row["status"] == "ok" for row in rows)


# --------------------------------------------------------------------------
# Extractor: cache and repeated runs
# --------------------------------------------------------------------------
def test_cache_hit_on_second_run():
    """The second run of the same batch is served from the cache."""
    with _temp_dir() as td:
        tmp = Path(td)
        conn = make_db(tmp, n_reviews=4)
        reviews = extract.fetch_reviews(conn)
        cache = extract.ResponseCache(path=str(tmp / "c.jsonl"))

        provider = LocalSimulatorProvider(model="local-sim", latency_ms=0, error_rate=0.0)
        engine = extract.Extractor(
            provider=provider, conn=conn, model="local-sim", batch_size=2,
            concurrency=1, max_retries=2, cache=cache,
        )
        first = engine.run(reviews).to_dict()
        assert first["requests_cached"] == 0

        provider2 = LocalSimulatorProvider(model="local-sim", latency_ms=0, error_rate=0.0)
        engine2 = extract.Extractor(
            provider=provider2, conn=conn, model="local-sim", batch_size=2,
            concurrency=1, max_retries=2,
            cache=extract.ResponseCache(path=str(tmp / "c.jsonl")),
        )
        second = engine2.run(reviews).to_dict()
        assert second["requests_cached"] == first["requests_total"], (
            "the second run must be served entirely from the cache"
        )


def test_skip_done_avoids_reprocessing():
    """`skip_done` excludes reviews that already succeeded."""
    with _temp_dir() as td:
        tmp = Path(td)
        conn = make_db(tmp, n_reviews=6)
        all_reviews = extract.fetch_reviews(conn)
        provider = LocalSimulatorProvider(model="local-sim", latency_ms=0, error_rate=0.0)
        engine = extract.Extractor(
            provider=provider, conn=conn, model="local-sim", batch_size=2,
            concurrency=1, max_retries=2,
            cache=extract.ResponseCache(path=str(tmp / "c.jsonl")),
        )
        engine.run(all_reviews)

        pending = extract.fetch_reviews(
            conn, skip_done=("local-sim", "few-shot")
        )
        assert pending == [], "successful reviews must be skipped"

        # A different prompt style has not been run yet, so nothing is skipped.
        other = extract.fetch_reviews(
            conn, skip_done=("local-sim", "zero-shot")
        )
        assert len(other) == 6


def test_failed_reviews_are_retried_not_skipped():
    """A review that failed stays eligible for the next run."""
    with _temp_dir() as td:
        tmp = Path(td)
        conn = make_db(tmp, n_reviews=4)
        reviews = extract.fetch_reviews(conn)
        provider = FakeProvider(errors=[RetryableProviderError("boom")] * 40)
        engine = extract.Extractor(
            provider=provider, conn=conn, model="fake", batch_size=2,
            concurrency=1, max_retries=1,
            cache=extract.ResponseCache(path=str(tmp / "c.jsonl")),
        )
        engine.run(reviews)

        pending = extract.fetch_reviews(conn, skip_done=("fake", "few-shot"))
        assert len(pending) == 4, "failed reviews must be retried"


def test_repeated_run_creates_a_new_run_record():
    """Each run gets its own record; the ledger keeps one row per review."""
    with _temp_dir() as td:
        tmp = Path(td)
        conn = make_db(tmp, n_reviews=4)
        reviews = extract.fetch_reviews(conn)
        cache = extract.ResponseCache(path=str(tmp / "c.jsonl"))

        first = extract.Extractor(
            provider=LocalSimulatorProvider(model="local-sim", latency_ms=0, error_rate=0.0),
            conn=conn, model="local-sim", batch_size=2, concurrency=1, max_retries=2,
            cache=cache,
        ).run(reviews)
        second = extract.Extractor(
            provider=LocalSimulatorProvider(model="local-sim", latency_ms=0, error_rate=0.0),
            conn=conn, model="local-sim", batch_size=2, concurrency=1, max_retries=2,
            cache=extract.ResponseCache(path=str(tmp / "c.jsonl")),
        ).run(reviews)

        assert second.run_id != first.run_id
        runs = conn.execute("SELECT COUNT(*) FROM llm_runs").fetchone()[0]
        assert runs == 2
        # The ledger is keyed by (model, prompt_style, review_id): one row
        # per review, not one per run.
        status_rows = conn.execute(
            "SELECT COUNT(*) FROM llm_review_status WHERE model = 'local-sim'"
            " AND prompt_style = 'few-shot'"
        ).fetchone()[0]
        assert status_rows == 4


# --------------------------------------------------------------------------
# Parser repairs: duplicate aspect and mid-response JSON damage
# --------------------------------------------------------------------------
def _parse_reviews(pairs):
    return [
        extract.ReviewRow(review_id, "P1", "2024-01-01", 3, "neutral", text)
        for review_id, text in pairs
    ]


def _parse_response(text, reviews):
    """Run only the in-memory parse/validate step (no DB, no provider)."""
    outcome = extract.BatchOutcome(review_ids=[r.id for r in reviews])
    outcome.response_text = text
    engine = extract.Extractor.__new__(extract.Extractor)
    return engine._parse(outcome, reviews), outcome


def _mention(aspect, sentiment, severity, evidence, actionable=True):
    return {
        "aspect": aspect,
        "sentiment": sentiment,
        "severity": severity,
        "evidence": evidence,
        "actionable": actionable,
    }


def test_parser_deduplicates_aspect_and_records_audit():
    """Duplicate aspect: keep the first mention, keep the original error."""
    reviews = _parse_reviews([(1, "人参发霉了，肉苁蓉都没干")])
    response = json.dumps(
        [{
            "index": 0,
            "mentions": [
                _mention("Quality", "negative", 5, "人参发霉了"),
                _mention("Quality", "negative", 3, "肉苁蓉都没干"),
            ],
        }],
        ensure_ascii=False,
    )
    valid, outcome = _parse_response(response, reviews)
    assert valid is True
    assert outcome.failed_ids == set()
    assert len(outcome.mentions[1]) == 1
    assert outcome.mentions[1][0]["evidence"] == "人参发霉了"
    assert any("duplicate_aspect_deduplicated" in p for p in outcome.problems)
    assert any("duplicate aspect 'Quality'" in p for p in outcome.problems)


def test_parser_keeps_distinct_aspects():
    """Different aspects must pass untouched, with no repair audit."""
    reviews = _parse_reviews([(1, "物流太慢，质量很差")])
    response = json.dumps(
        [{
            "index": 0,
            "mentions": [
                _mention("Quality", "negative", 4, "质量很差"),
                _mention("Logistics", "negative", 3, "物流太慢"),
            ],
        }],
        ensure_ascii=False,
    )
    valid, outcome = _parse_response(response, reviews)
    assert valid is True
    assert outcome.failed_ids == set()
    assert [m["aspect"] for m in outcome.mentions[1]] == ["Quality", "Logistics"]
    assert all("duplicate_aspect_deduplicated" not in p for p in outcome.problems)


def test_parser_evidence_must_still_be_verbatim():
    """The evidence repair must not relax the verbatim-span rule."""
    reviews = _parse_reviews([(1, "这个药味道好")])
    response = json.dumps(
        [{"index": 0, "mentions": [_mention("Taste", "positive", 1, "根本不在原文里")]}],
        ensure_ascii=False,
    )
    valid, outcome = _parse_response(response, reviews)
    assert valid is False
    assert 1 in outcome.failed_ids
    assert any("verbatim" in p for p in outcome.problems)


def test_parser_non_duplicate_schema_error_still_fails():
    """A schema error other than duplicate aspect is never repaired."""
    reviews = _parse_reviews([(1, "这个药味道好")])
    response = json.dumps(
        [{"index": 0, "mentions": [_mention("Taste", "positive", 9, "味道好")]}],
        ensure_ascii=False,
    )
    valid, outcome = _parse_response(response, reviews)
    assert valid is False
    assert 1 in outcome.failed_ids
    assert any("severity" in p for p in outcome.problems)


def test_parser_marks_missing_review_index_as_failed():
    """A review omitted by the model can no longer be counted as ok."""
    reviews = _parse_reviews([(1, "味道好"), (2, "物流太慢")])
    response = '[{"index": 0, "mentions": []}]'
    valid, outcome = _parse_response(response, reviews)
    assert valid is False
    assert 2 in outcome.failed_ids
    assert 1 not in outcome.failed_ids
    assert any("review 2 missing from the response" in p for p in outcome.problems)


def test_parser_recovers_complete_objects_after_broken_brace():
    """A missing middle brace must not silently drop the later reviews."""
    reviews = _parse_reviews(
        [(1, "质量很差"), (2, "人参发霉了"), (3, "物流太慢")]
    )
    second = json.dumps(_mention("Quality", "negative", 5, "人参发霉了"), ensure_ascii=False)
    third = json.dumps(_mention("Logistics", "negative", 3, "物流太慢"), ensure_ascii=False)
    # index 1 is missing the closing `]}` before index 2 starts.
    response = (
        '[{"index": 0, "mentions": []}, {"index": 1, "mentions": ['
        + second
        + ', {"index": 2, "mentions": ['
        + third
        + ']}]'
    )
    valid, outcome = _parse_response(response, reviews)
    assert valid is True
    assert 3 not in outcome.failed_ids
    assert [m["aspect"] for m in outcome.mentions[3]] == ["Logistics"]
    assert any("json_object_recovered" in p for p in outcome.problems)


def test_parser_does_not_accept_all_dropped_mentions_as_empty():
    """Empty after coercion is not the same as an explicit empty array."""
    reviews = _parse_reviews([(1, "味道好")])
    response = '[{"index": 0, "mentions": [{"aspect": "Taste"}]}]'
    valid, outcome = _parse_response(response, reviews)
    assert valid is False
    assert 1 in outcome.failed_ids
    assert outcome.mentions[1] == []
    assert any("dropped during parsing" in p for p in outcome.problems)


def test_parser_accepts_explicit_empty_mentions():
    """A real zero-aspect prediction is still a valid extraction."""
    reviews = _parse_reviews([(1, "味道好")])
    response = '[{"index": 0, "mentions": []}]'
    valid, outcome = _parse_response(response, reviews)
    assert valid is True
    assert outcome.failed_ids == set()
    assert outcome.mentions[1] == []


def test_schema_rules_remain_strict_after_parser_repairs():
    """Parser repairs must not change schema.validate_mentions itself."""
    from llmx import schema

    base = _mention("Quality", "negative", 5, "人参发霉了")
    assert schema.validate_mentions([base, dict(base)], "人参发霉了")
    assert any(
        "verbatim" in p
        for p in schema.validate_mentions(
            [_mention("Quality", "negative", 5, "不在原文")], "人参发霉了"
        )
    )


# --------------------------------------------------------------------------
# Simulator-level checks
# --------------------------------------------------------------------------
def test_simulator_retry_then_succeeds():
    """The simulator can script a transient failure for the retry path."""
    with _temp_dir() as td:
        tmp = Path(td)
        conn = make_db(tmp, n_reviews=4)
        reviews = extract.fetch_reviews(conn)
        provider = LocalSimulatorProvider(
            model="local-sim", latency_ms=0, error_rate=0.0, fail_attempts=1
        )
        engine = extract.Extractor(
            provider=provider, conn=conn, model="local-sim", batch_size=2,
            concurrency=1, max_retries=3,
            cache=extract.ResponseCache(path=str(tmp / "c.jsonl")),
        )
        summary = engine.run(reviews)
        assert summary.to_dict()["reviews_ok"] == 4
        assert provider._call_counter >= 2, "the first call must have failed"


def test_simulator_error_is_retryable():
    """The simulator's upstream failure is a retryable error."""
    provider = LocalSimulatorProvider(model="local-sim", latency_ms=0, error_rate=1.0)
    try:
        provider.complete([{"role": "user", "content": "### 评论 0\n内容：x\n"}])
    except ProviderError as exc:
        assert isinstance(exc, RetryableProviderError)
    else:
        raise AssertionError("expected a ProviderError")


# --------------------------------------------------------------------------
# runner
# --------------------------------------------------------------------------
@contextlib.contextmanager
def _temp_dir():
    """A temp directory that is removed after the connection is closed."""
    td = tempfile.mkdtemp(prefix="llmx_test_")
    try:
        yield Path(td)
    finally:
        _close_connections()
        shutil.rmtree(td, ignore_errors=True)


def test_deepseek_flash_registry_entry_matches_the_official_api():
    """The DeepSeek entry must carry the wire-correct name and base URL.

    The registry key doubles as the model name sent on the wire, and the
    base URL is concatenated with ``/chat/completions``.
    """
    from llmx import config

    entry = config.resolve_model("deepseek-flash")
    assert entry["provider"] == "deepseek"
    assert entry["base_url"] == "https://api.deepseek.com"
    # DeepSeek offers JSON Output but not strict json_schema.
    assert entry["supports_json_schema"] is False
    assert entry["disable_thinking"] is True


def test_deepseek_request_payload_is_accepted_by_the_official_api():
    """The request must carry the documented fields and nothing exotic.

    ``json_object`` (not ``json_schema``) is what DeepSeek supports, and
    the thinking toggle has to be the documented ``{"type": "disabled"}``.
    """
    provider = OpenAICompatibleProvider(
        model="deepseek-flash", api_key="k", max_retries=1
    )
    captured = {}

    def fake_post(url, payload):
        captured["url"] = url
        captured["payload"] = payload
        return {"choices": [{"message": {"content": "[]"}}]}

    provider._post = fake_post
    provider.complete(
        [{"role": "user", "content": "x"}],
        temperature=0.0,
        max_tokens=2048,
        response_format=extract.response_format_for(
            "few-shot", provider.supports_json_schema
        ),
    )

    assert captured["url"] == "https://api.deepseek.com/chat/completions"
    payload = captured["payload"]
    assert payload["model"] == "deepseek-flash"
    assert payload["response_format"] == {"type": "json_object"}
    assert payload["thinking"] == {"type": "disabled"}
    assert payload["stream"] is False


def test_response_format_falls_back_to_json_object_without_schema_support():
    """A provider without json_schema support gets plain JSON Output."""
    assert extract.response_format_for("few-shot", False) == {
        "type": "json_object"
    }
    assert extract.response_format_for("zero-shot", False) == {
        "type": "json_object"
    }
    # A provider that does support it keeps the strict schema.
    strict = extract.response_format_for("few-shot", True)
    assert strict["type"] == "json_schema"
    assert strict["json_schema"]["strict"] is True


def test_missing_api_key_names_the_environment_variable():
    """The error must point at the variable the user has to set."""
    original = os.environ.pop("DEEPSEEK_API_KEY", None)
    try:
        OpenAICompatibleProvider(model="deepseek-flash", api_key="")
    except ProviderError as exc:
        assert "DEEPSEEK_API_KEY" in str(exc)
    else:
        raise AssertionError("expected a ProviderError")
    finally:
        if original is not None:
            os.environ["DEEPSEEK_API_KEY"] = original


def test_local_simulator_is_unaffected_by_the_deepseek_entry():
    """The offline simulator must keep working exactly as before."""
    provider = build_provider("local-sim")
    assert isinstance(provider, LocalSimulatorProvider)
    assert provider.model == "local-sim"
    # No thinking toggle on the simulator: it is not a hosted API.
    assert getattr(provider, "disable_thinking", False) is False


def _run_all() -> int:
    tests = [
        (name, obj)
        for name, obj in sorted(globals().items())
        if name.startswith("test_") and callable(obj)
    ]
    failures = 0
    for name, func in tests:
        try:
            func()
            print(f"  ok   {name}")
        except AssertionError as exc:
            failures += 1
            print(f"  FAIL {name}: {exc}")
        except Exception as exc:  # pragma: no cover
            failures += 1
            print(f"  ERR  {name}: {type(exc).__name__}: {exc}")
        finally:
            # Windows will not delete a temp directory while a handle is open.
            _close_connections()
    print(f"\n{len(tests) - failures}/{len(tests)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run_all())
