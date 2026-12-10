"""Batch extraction pipeline.

Reads cleaned reviews from the SQLite warehouse, asks a model for structured
aspect mentions, validates every response against the fixed schema, retries
failures, caches results, and writes the outcome to the warehouse.

Two properties matter for the project's acceptance criteria:

*Throughput* — reviews are batched (one request covers N reviews), requests
run concurrently, and every request is cached by content hash, so a re-run
costs nothing and a partial run resumes where it stopped.

*Auditability* — every run writes a row to ``llm_runs`` with counters, and
every raw model response is kept in ``llm_raw_responses`` so the schema
validity rate quoted in the report can be recomputed from the logs rather
than trusted.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Callable, Iterable, Sequence

from .config import (
    DEFAULT_BATCH_SIZE,
    DEFAULT_CONCURRENCY,
    DEFAULT_MAX_RETRIES,
    DEFAULT_MAX_TOKENS,
    DEFAULT_TEMPERATURE,
    DEFAULT_TIMEOUT,
    DB_PATH,
    EXTRACTOR_VERSION,
    PROMPT_VERSION,
)
from .prompts import build_few_shot_messages, build_system_prompt, build_user_prompt
from .providers import BaseProvider, LLMResponse, ProviderError
from .schema import SchemaError, parse_batched, parse_json_loose, validate_mentions

log = logging.getLogger(__name__)

# Only this exact validation error may be repaired locally. Everything else
# keeps the strict behaviour of schema.validate_mentions().
_DUPLICATE_ASPECT_RE = re.compile(
    r"^\[\d+\] duplicate aspect '[^']+' \(first seen at \d+\)$"
)
_INDEX_OBJECT_RE = re.compile(r'\{\s*"index"\s*:\s*(\d+)\s*,')


# --------------------------------------------------------------------------
# Storage for LLM-side tables (kept separate from the DE schema)
# --------------------------------------------------------------------------
LLM_SCHEMA_SQL = """
-- Runs of the LLM extraction pipeline: one row per (model, prompt style) sweep.
CREATE TABLE IF NOT EXISTS llm_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    model           TEXT    NOT NULL,
    prompt_style    TEXT    NOT NULL,
    prompt_version  TEXT    NOT NULL,
    started_at      TEXT    NOT NULL,
    finished_at     TEXT,
    reviews_total   INTEGER NOT NULL DEFAULT 0,
    reviews_ok      INTEGER NOT NULL DEFAULT 0,
    reviews_failed  INTEGER NOT NULL DEFAULT 0,
    mentions_total  INTEGER NOT NULL DEFAULT 0,
    schema_valid    INTEGER NOT NULL DEFAULT 0,
    schema_invalid  INTEGER NOT NULL DEFAULT 0,
    requests_total  INTEGER NOT NULL DEFAULT 0,
    requests_retried INTEGER NOT NULL DEFAULT 0,
    requests_cached INTEGER NOT NULL DEFAULT 0,
    prompt_tokens   INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cost_cny        REAL    NOT NULL DEFAULT 0,
    wall_seconds    REAL    NOT NULL DEFAULT 0,
    notes           TEXT    NOT NULL DEFAULT ''
);

-- One row per (review, aspect) produced by the LLM extractor.
CREATE TABLE IF NOT EXISTS llm_mentions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id       INTEGER NOT NULL REFERENCES llm_runs(id) ON DELETE CASCADE,
    review_id    INTEGER NOT NULL REFERENCES reviews(id) ON DELETE CASCADE,
    product_id   TEXT    NOT NULL,
    review_date  TEXT    NOT NULL,
    aspect       TEXT    NOT NULL,
    sentiment    TEXT    NOT NULL CHECK (sentiment IN ('positive','neutral','negative')),
    severity     INTEGER NOT NULL CHECK (severity BETWEEN 1 AND 5),
    evidence     TEXT    NOT NULL,
    actionable   INTEGER NOT NULL DEFAULT 0,
    rating       INTEGER,
    extractor    TEXT    NOT NULL DEFAULT 'llm-v1',
    model        TEXT    NOT NULL,
    prompt_style TEXT    NOT NULL,
    created_at   TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (run_id, review_id, aspect)
);

-- Every raw model response, so the schema validity rate is auditable.
CREATE TABLE IF NOT EXISTS llm_raw_responses (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id        INTEGER NOT NULL REFERENCES llm_runs(id) ON DELETE CASCADE,
    request_hash  TEXT    NOT NULL,
    review_ids    TEXT    NOT NULL DEFAULT '',
    created_at    TEXT    NOT NULL DEFAULT (datetime('now')),
    latency_ms    INTEGER NOT NULL DEFAULT 0,
    attempts      INTEGER NOT NULL DEFAULT 1,
    cached        INTEGER NOT NULL DEFAULT 0,
    valid         INTEGER NOT NULL DEFAULT 0,
    problems      TEXT    NOT NULL DEFAULT '',
    response_text TEXT    NOT NULL DEFAULT '',
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0
);

-- Per-review outcome, one row per (model, prompt_style, review_id).
--
-- Two jobs:
--   * it is the ledger that lets a re-run skip reviews that already
--     succeeded, so the same review is not paid for twice;
--   * it keeps the error text of a failed review, which the raw-response
--     log cannot do on its own (a provider error has no response body).
CREATE TABLE IF NOT EXISTS llm_review_status (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id       INTEGER NOT NULL REFERENCES llm_runs(id) ON DELETE CASCADE,
    review_id    INTEGER NOT NULL REFERENCES reviews(id) ON DELETE CASCADE,
    model        TEXT    NOT NULL,
    prompt_style TEXT    NOT NULL,
    status       TEXT    NOT NULL CHECK (status IN ('ok', 'failed')),
    error        TEXT    NOT NULL DEFAULT '',
    attempts     INTEGER NOT NULL DEFAULT 1,
    created_at   TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (model, prompt_style, review_id)
);

CREATE INDEX IF NOT EXISTS idx_llm_mentions_review ON llm_mentions(review_id);
CREATE INDEX IF NOT EXISTS idx_llm_mentions_aspect  ON llm_mentions(aspect);
CREATE INDEX IF NOT EXISTS idx_llm_mentions_run    ON llm_mentions(run_id);
CREATE INDEX IF NOT EXISTS idx_llm_raw_run         ON llm_raw_responses(run_id);
CREATE INDEX IF NOT EXISTS idx_llm_status_review   ON llm_review_status(review_id);
CREATE INDEX IF NOT EXISTS idx_llm_status_lookup   ON llm_review_status(model, prompt_style, status);
"""


def connect(db_path: "str | None" = None) -> sqlite3.Connection:
    path = db_path or DB_PATH
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def init_llm_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(LLM_SCHEMA_SQL)
    conn.commit()


# --------------------------------------------------------------------------
# Review source
# --------------------------------------------------------------------------
@dataclass
class ReviewRow:
    id: int
    product_id: str
    review_date: str
    rating: int
    sentiment: str
    text: str


def fetch_reviews(
    conn: sqlite3.Connection,
    limit: int | None = None,
    product_id: str | None = None,
    start: str | None = None,
    end: str | None = None,
    ids: Sequence[int] | None = None,
    skip_done: "tuple[str, str] | None" = None,
) -> list[ReviewRow]:
    """Read the reviews to extract, in a stable order.

    ``skip_done`` is a ``(model, prompt_style)`` pair. When given, reviews
    that already succeeded under that combination are excluded, so a re-run
    only pays for the reviews that still need work. The exclusion is driven
    by the ``llm_review_status`` ledger, not by the mention table: a review
    with zero aspects is still a *successful* extraction and must not be
    re-billed.
    """
    sql = (
        "SELECT id, product_id, review_date, rating, sentiment, review_text "
        "FROM reviews WHERE is_informative = 1"
    )
    params: list = []
    clauses: list[str] = []
    if product_id:
        clauses.append("product_id = ?")
        params.append(product_id)
    if start:
        clauses.append("review_date >= ?")
        params.append(start)
    if end:
        clauses.append("review_date <= ?")
        params.append(end)
    if ids:
        placeholders = ",".join("?" for _ in ids)
        clauses.append(f"id IN ({placeholders})")
        params.extend(int(i) for i in ids)
    if skip_done:
        model, prompt_style = skip_done
        clauses.append(
            "id NOT IN (SELECT review_id FROM llm_review_status"
            " WHERE model = ? AND prompt_style = ? AND status = 'ok')"
        )
        params.extend([model, prompt_style])
    if clauses:
        sql += " AND " + " AND ".join(clauses)
    sql += " ORDER BY id"
    if limit:
        sql += " LIMIT ?"
        params.append(int(limit))
    return [
        ReviewRow(
            id=row["id"],
            product_id=row["product_id"],
            review_date=row["review_date"],
            rating=row["rating"],
            sentiment=row["sentiment"],
            text=row["review_text"],
        )
        for row in conn.execute(sql, params)
    ]


# --------------------------------------------------------------------------
# Cache
# --------------------------------------------------------------------------
class ResponseCache:
    """Content-addressed cache of raw model responses.

    The key is the hash of (model, prompt style, prompt version, request
    body), so changing the prompt automatically invalidates the cache and
    changing the model does not serve another model's answers.
    """

    def __init__(self, path: "str | None" = None) -> None:
        from .config import CACHE_DIR

        self.path = path or str(CACHE_DIR / "responses.jsonl")
        self._entries: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        import os

        if not os.path.exists(self.path):
            return
        with open(self.path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                # Skip records without a key rather than crashing the run: a
                # partially written cache line must never block extraction.
                if isinstance(record, dict) and record.get("key"):
                    self._entries[record["key"]] = record

    @staticmethod
    def key_for(model: str, prompt_style: str, body: str) -> str:
        digest = hashlib.sha256(
            f"{model}|{prompt_style}|{PROMPT_VERSION}|{body}".encode("utf-8")
        ).hexdigest()
        return digest

    def get(self, key: str) -> dict | None:
        return self._entries.get(key)

    def put(self, key: str, record: dict) -> None:
        stored = dict(record)
        stored["key"] = key
        self._entries[key] = stored

    def flush(self) -> None:
        import os

        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as fh:
            for record in self._entries.values():
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def __len__(self) -> int:
        return len(self._entries)


# --------------------------------------------------------------------------
# Extraction
# --------------------------------------------------------------------------
@dataclass
class BatchOutcome:
    """What one request produced."""

    review_ids: list[int]
    mentions: dict[int, list[dict]] = field(default_factory=dict)
    valid: bool = False
    problems: list[str] = field(default_factory=list)
    attempts: int = 1
    cached: bool = False
    latency_ms: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    response_text: str = ""
    error: str | None = None
    # The cache key of this request, so the audit trail can link a stored
    # response back to the exact prompt that produced it.
    request_hash: str = ""
    # Reviews whose extraction could not be trusted (batch failed to parse,
    # or the review's mentions violated the contract).
    failed_ids: set[int] = field(default_factory=set)


@dataclass
class RunSummary:
    run_id: int = 0
    model: str = ""
    prompt_style: str = ""
    reviews_total: int = 0
    reviews_ok: int = 0
    reviews_failed: int = 0
    mentions_total: int = 0
    schema_valid: int = 0
    schema_invalid: int = 0
    requests_total: int = 0
    requests_retried: int = 0
    requests_cached: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_cny: float = 0.0
    wall_seconds: float = 0.0

    @property
    def schema_validity(self) -> float:
        total = self.schema_valid + self.schema_invalid
        return self.schema_valid / total if total else 0.0

    @property
    def cost_per_review(self) -> float:
        return self.cost_cny / self.reviews_total if self.reviews_total else 0.0

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "model": self.model,
            "prompt_style": self.prompt_style,
            "reviews_total": self.reviews_total,
            "reviews_ok": self.reviews_ok,
            "reviews_failed": self.reviews_failed,
            "mentions_total": self.mentions_total,
            "schema_validity": round(self.schema_validity, 4),
            "requests_total": self.requests_total,
            "requests_retried": self.requests_retried,
            "requests_cached": self.requests_cached,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "cost_cny": round(self.cost_cny, 4),
            "cost_per_review_cny": round(self.cost_per_review, 6),
            "wall_seconds": round(self.wall_seconds, 2),
        }


def build_messages(reviews: Sequence[ReviewRow], prompt_style: str) -> list[dict]:
    """Assemble the chat messages for one batch."""
    messages: list[dict] = [
        {"role": "system", "content": build_system_prompt(prompt_style)}
    ]
    if prompt_style == "few-shot":
        messages.extend(build_few_shot_messages())
    payload = [
        {
            "index": index,
            "text": review.text,
            "rating": review.rating,
            "sentiment": review.sentiment,
        }
        for index, review in enumerate(reviews)
    ]
    messages.append({"role": "user", "content": build_user_prompt(payload)})
    return messages


def _balanced_object_end(text: str, start: int) -> int | None:
    """Return the end offset of the first balanced {...} starting at ``start``."""
    depth = 0
    in_string = False
    escape = False
    for position in range(start, len(text)):
        char = text[position]
        if escape:
            escape = False
            continue
        if char == "\\":
            escape = True
            continue
        if char == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
            if depth == 0 and char == "}":
                return position + 1
    return None


def _salvage_indexed_objects(text: str, wanted: set[int]) -> dict[int, str]:
    """Recover complete ``{"index": N, "mentions": [...]}`` objects.

    ``schema.parse_json_loose`` intentionally repairs a truncated tail by
    closing the open brackets and dropping everything after the cut. When a
    model omits a *middle* closing bracket, the objects that follow are
    complete but sit inside the broken object from the parser's point of
    view. Scanning for balanced objects keeps those reviews instead of
    silently treating them as omitted.
    """
    salvaged: dict[int, str] = {}
    for match in _INDEX_OBJECT_RE.finditer(text):
        index = int(match.group(1))
        if index not in wanted or index in salvaged:
            continue
        end = _balanced_object_end(text, match.start())
        if end is None:
            continue
        fragment = text[match.start() : end]
        try:
            payload = parse_json_loose(fragment)
        except SchemaError:
            continue
        if (
            isinstance(payload, dict)
            and isinstance(payload.get("mentions"), list)
        ):
            salvaged[index] = fragment
    return salvaged


def _raw_mention_counts(text: str) -> dict[int | None, int]:
    """Count mentions per index before coercion drops malformed ones.

    An explicit ``"mentions": []`` and a group whose every mention was
    dropped are both represented by an empty list after parsing, but only
    the former is a trustworthy zero-aspect prediction.
    """
    try:
        payload = parse_json_loose(text)
    except SchemaError:
        return {}
    counts: dict[int | None, int] = {}
    if isinstance(payload, dict):
        if isinstance(payload.get("mentions"), list):
            return {None: len(payload["mentions"])}
        if isinstance(payload.get("results"), list):
            payload = payload["results"]
    if isinstance(payload, list):
        for item in payload:
            if not isinstance(item, dict):
                continue
            index = item.get("index")
            if index is None:
                continue
            try:
                index = int(index)
            except (TypeError, ValueError):
                continue
            mentions = item.get("mentions")
            counts[index] = len(mentions) if isinstance(mentions, list) else 0
    return counts


def _deduplicate_aspects(
    mentions: list[dict], problems: list[str]
) -> "tuple[list[dict], list[str], str]":
    """Keep the first mention of each aspect; report what was discarded."""
    seen: set[str] = set()
    kept: list[dict] = []
    dropped: list[str] = []
    for index, mention in enumerate(mentions):
        aspect = str(mention.get("aspect", ""))
        if aspect in seen:
            dropped.append(f"[{index}] {aspect}")
            continue
        seen.add(aspect)
        kept.append(mention)
    audit = (
        "duplicate_aspect_deduplicated:"
        f" original_validation_errors={' | '.join(problems)};"
        f" dropped_mentions={','.join(dropped) or 'none'}"
    )
    return kept, dropped, audit


def response_format_for(prompt_style: str, supports_json_schema: bool) -> dict | None:
    """The ``response_format`` to request for a prompt style.

    Providers that speak strict structured output (``json_schema``) get the
    full mention schema. Everything else — including DeepSeek, which offers
    JSON Output but not ``json_schema`` — gets ``json_object``. The prompt
    already asks for a JSON body, which is what the JSON Output mode
    requires.
    """
    if prompt_style != "few-shot":
        return {"type": "json_object"}
    from .schema import MENTION_JSON_SCHEMA

    if supports_json_schema:
        return {
            "type": "json_schema",
            "json_schema": {
                "name": "aspect_mentions",
                "schema": MENTION_JSON_SCHEMA,
                "strict": True,
            },
        }
    return {"type": "json_object"}


def _extract_reviews_from_body(messages: list[dict]) -> list[dict]:
    for message in reversed(messages):
        if message.get("role") == "user" and "### 评论" in message.get("content", ""):
            from .providers import _extract_reviews_from_messages

            return _extract_reviews_from_messages(messages)
    return []


class Extractor:
    """Runs the extraction pipeline for one (model, prompt style) pair."""

    def __init__(
        self,
        provider: BaseProvider,
        conn: sqlite3.Connection,
        model: str,
        prompt_style: str = "few-shot",
        batch_size: int = DEFAULT_BATCH_SIZE,
        concurrency: int = DEFAULT_CONCURRENCY,
        max_retries: int = DEFAULT_MAX_RETRIES,
        temperature: float = DEFAULT_TEMPERATURE,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        timeout: float = DEFAULT_TIMEOUT,
        pricing: dict | None = None,
        cache: ResponseCache | None = None,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> None:
        self.provider = provider
        self.conn = conn
        self.model = model
        self.prompt_style = prompt_style
        self.batch_size = max(1, batch_size)
        self.concurrency = max(1, concurrency)
        self.max_retries = max(1, max_retries)
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.pricing = pricing or {"prompt": 0.0, "completion": 0.0}
        self.cache = cache if cache is not None else ResponseCache()
        self.on_progress = on_progress

    # -- one batch ---------------------------------------------------------
    def _run_batch(self, reviews: Sequence[ReviewRow]) -> BatchOutcome:
        outcome = BatchOutcome(review_ids=[r.id for r in reviews])
        messages = build_messages(reviews, self.prompt_style)
        body = messages[-1]["content"]
        key = ResponseCache.key_for(self.model, self.prompt_style, body)
        # Recorded up front so a failed request is still traceable to the
        # exact prompt that produced it.
        outcome.request_hash = key

        cached = self.cache.get(key)
        if cached is not None:
            outcome.cached = True
            outcome.response_text = cached.get("text", "")
            outcome.prompt_tokens = cached.get("prompt_tokens", 0)
            outcome.completion_tokens = cached.get("completion_tokens", 0)
            outcome.latency_ms = cached.get("latency_ms", 0)
            outcome.request_hash = key
            parsed = self._parse(outcome, reviews)
            outcome.valid = parsed
            return outcome

        for attempt in range(1, self.max_retries + 1):
            outcome.attempts = attempt
            try:
                response = self.provider.complete(
                    messages,
                    temperature=self.temperature,
                    max_tokens=self.max_tokens,
                    response_format=self._response_format(),
                )
            except ProviderError as exc:
                outcome.error = f"{type(exc).__name__}: {exc}"
                outcome.problems = [outcome.error]
                # A provider that retries transport failures internally has
                # already exhausted its budget; repeating the request here
                # would multiply the number of HTTP calls for no benefit.
                if (
                    getattr(self.provider, "retries_transport", False)
                    or not getattr(exc, "retryable", False)
                    or attempt >= self.max_retries
                ):
                    outcome.failed_ids = {review.id for review in reviews}
                    return outcome
                time.sleep(min(2 ** (attempt - 1), 8))
                continue
            if response.error:
                outcome.error = response.error
                outcome.problems = [outcome.error]
                if attempt >= self.max_retries:
                    outcome.failed_ids = {review.id for review in reviews}
                    return outcome
                time.sleep(min(2 ** (attempt - 1), 8))
                continue
            if not response.text.strip():
                outcome.error = "empty response"
                outcome.problems = [outcome.error]
                if attempt >= self.max_retries:
                    outcome.failed_ids = {review.id for review in reviews}
                    return outcome
                continue

            outcome.request_hash = key
            outcome.response_text = response.text
            outcome.latency_ms = response.latency_ms
            outcome.prompt_tokens = response.usage.prompt_tokens
            outcome.completion_tokens = response.usage.completion_tokens

            parsed = self._parse(outcome, reviews)
            if parsed:
                outcome.valid = True
                self.cache.put(
                    key,
                    {
                        "text": response.text,
                        "prompt_tokens": outcome.prompt_tokens,
                        "completion_tokens": outcome.completion_tokens,
                        "latency_ms": outcome.latency_ms,
                    },
                )
                return outcome
            # The response parsed but violated the contract: retry with the
            # same prompt, which usually recovers a truncated answer.
            if attempt < self.max_retries:
                # A retry starts from a clean slate.
                outcome.failed_ids = set()
                time.sleep(min(2 ** (attempt - 1), 4))
                continue
            return outcome

        return outcome

    def _response_format(self) -> dict | None:
        return response_format_for(
            self.prompt_style,
            getattr(self.provider, "supports_json_schema", False),
        )

    def _parse(self, outcome: BatchOutcome, reviews: Sequence[ReviewRow]) -> bool:
        """Parse and validate the response; fill ``outcome.mentions``.

        Two narrow repairs are allowed here, and both are written to
        ``outcome.problems`` as audit records alongside the original parser /
        validation errors:

        * a validation result that contains *only* duplicate-aspect errors is
          normalised by keeping the first mention per aspect;
        * complete indexed objects after a mid-response brace error are
          salvaged instead of being treated as missing reviews.

        Everything else — non-verbatim evidence, bad sentiment, missing
        review index that cannot be recovered, and so on — still marks the
        review as failed. ``schema.py`` keeps its strict rules.
        """
        parse_problems: list[str] = []
        try:
            groups = parse_batched(outcome.response_text, parse_problems)
        except SchemaError as exc:
            outcome.problems = [f"parse error: {exc}"]
            outcome.failed_ids = {review.id for review in reviews}
            return False

        # Map the model's index back onto real review ids.
        resolved: dict[int, list[dict]] = {}
        for index, mentions in groups.items():
            if index is None:
                if len(reviews) == 1:
                    resolved[reviews[0].id] = mentions
                continue
            if 0 <= index < len(reviews):
                resolved[reviews[index].id] = mentions
            else:
                parse_problems.append(f"index {index} outside the batch")

        repairs: list[str] = []
        missing_indices = [
            index for index, review in enumerate(reviews) if review.id not in resolved
        ]
        salvaged: dict[int, str] = {}
        if missing_indices:
            salvaged = _salvage_indexed_objects(
                outcome.response_text, set(missing_indices)
            )
            for index, fragment in salvaged.items():
                fragment_problems: list[str] = []
                try:
                    recovered = parse_batched(fragment, fragment_problems)
                except SchemaError:
                    continue
                mentions = recovered.get(index, recovered.get(None))
                if mentions is None:
                    continue
                resolved[reviews[index].id] = mentions
                repairs.append(
                    f"json_object_recovered: review {reviews[index].id}"
                    f" (index {index}) salvaged from raw response"
                )

        raw_counts = _raw_mention_counts(outcome.response_text)
        for index, fragment in salvaged.items():
            raw_counts[index] = _raw_mention_counts(fragment).get(index, 0)

        blocking: list[str] = []
        for index, review in enumerate(reviews):
            mentions = resolved.get(review.id)
            if mentions is None:
                resolved[review.id] = []
                blocking.append(f"review {review.id} missing from the response")
                outcome.failed_ids.add(review.id)
                continue

            # An empty result is trustworthy only when the model actually
            # returned an empty mentions array for this review.
            if not mentions and raw_counts.get(index, 0) > 0:
                resolved[review.id] = []
                blocking.append(
                    f"review {review.id}: all {raw_counts[index]} mention(s)"
                    " dropped during parsing"
                )
                outcome.failed_ids.add(review.id)
                continue

            found = validate_mentions(mentions, review.text)
            if found and all(_DUPLICATE_ASPECT_RE.match(item) for item in found):
                deduped, _dropped, audit = _deduplicate_aspects(mentions, found)
                after = validate_mentions(deduped, review.text)
                if after:
                    blocking.extend(f"review {review.id}: {item}" for item in after)
                    outcome.failed_ids.add(review.id)
                    resolved[review.id] = []
                else:
                    resolved[review.id] = deduped
                    repairs.append(f"review {review.id}: {audit}")
            elif found:
                blocking.extend(f"review {review.id}: {item}" for item in found)
                outcome.failed_ids.add(review.id)
                # Drop the invalid mentions but keep the review accounted for.
                resolved[review.id] = []

        outcome.mentions = resolved
        outcome.problems = parse_problems + repairs + blocking
        # Repaired reviews have been fully revalidated; only genuine failures
        # make the batch invalid. The original errors remain in problems.
        return not blocking

    # -- full run ----------------------------------------------------------
    def run(
        self,
        reviews: Sequence[ReviewRow],
        write_mentions: bool = True,
        notes: str = "",
    ) -> RunSummary:
        summary = RunSummary(model=self.model, prompt_style=self.prompt_style)
        started_wall = time.perf_counter()
        started_at = time.strftime("%Y-%m-%d %H:%M:%S")
        cursor = self.conn.execute(
            "INSERT INTO llm_runs (model, prompt_style, prompt_version, started_at, notes)"
            " VALUES (?,?,?,?,?)",
            (self.model, self.prompt_style, PROMPT_VERSION, started_at, notes),
        )
        run_id = int(cursor.lastrowid)
        self.conn.commit()
        summary.run_id = run_id
        summary.reviews_total = len(reviews)

        batches = [
            reviews[i : i + self.batch_size]
            for i in range(0, len(reviews), self.batch_size)
        ]
        processed = 0
        mention_rows: list[tuple] = []
        raw_rows: list[tuple] = []
        status_rows: list[tuple] = []
        # Built once, not per batch: rebuilding it for every batch made the
        # run quadratic in the number of reviews.
        by_id = {r.id: r for r in reviews}

        def handle(outcome: BatchOutcome) -> None:
            nonlocal processed
            summary.requests_total += 1
            if outcome.cached:
                summary.requests_cached += 1
            if outcome.attempts > 1:
                summary.requests_retried += 1
            summary.prompt_tokens += outcome.prompt_tokens
            summary.completion_tokens += outcome.completion_tokens
            if outcome.valid:
                summary.schema_valid += 1
            else:
                summary.schema_invalid += 1

            for review_id in outcome.review_ids:
                review = by_id.get(review_id)
                if review is None:
                    continue
                # Every review in the batch is accounted for exactly once:
                # either the extraction is trustworthy, or it is a failure.
                if review_id in outcome.failed_ids:
                    summary.reviews_failed += 1
                    status_rows.append(
                        (
                            run_id,
                            review_id,
                            self.model,
                            self.prompt_style,
                            "failed",
                            (outcome.error or " | ".join(outcome.problems))[:2000],
                            outcome.attempts,
                        )
                    )
                    continue
                summary.reviews_ok += 1
                status_rows.append(
                    (
                        run_id,
                        review_id,
                        self.model,
                        self.prompt_style,
                        "ok",
                        "",
                        outcome.attempts,
                    )
                )
                mentions = outcome.mentions.get(review_id, [])
                summary.mentions_total += len(mentions)
                for mention in mentions:
                    mention_rows.append(
                        (
                            run_id,
                            review.id,
                            review.product_id,
                            review.review_date,
                            mention["aspect"],
                            mention["sentiment"],
                            mention["severity"],
                            mention["evidence"],
                            int(mention["actionable"]),
                            review.rating,
                            EXTRACTOR_VERSION,
                            self.model,
                            self.prompt_style,
                        )
                    )
            raw_rows.append(
                (
                    run_id,
                    outcome.request_hash,
                    ",".join(str(i) for i in outcome.review_ids),
                    outcome.latency_ms,
                    outcome.attempts,
                    int(outcome.cached),
                    int(outcome.valid),
                    " | ".join(outcome.problems)[:2000],
                    outcome.response_text[:8000],
                    outcome.prompt_tokens,
                    outcome.completion_tokens,
                )
            )
            processed += len(outcome.review_ids)
            if self.on_progress:
                self.on_progress(processed, len(reviews))

        def handle_crash(batch: Sequence[ReviewRow], exc: BaseException) -> None:
            """Account for a batch that raised before producing an outcome.

            Without this the reviews in the batch vanished from the run
            counters entirely: they were neither counted as succeeded nor
            as failed.
            """
            outcome = BatchOutcome(review_ids=[r.id for r in batch])
            outcome.valid = False
            outcome.error = f"{type(exc).__name__}: {exc}"
            outcome.problems = [outcome.error]
            outcome.failed_ids = {r.id for r in batch}
            handle(outcome)

        try:
            if self.concurrency == 1:
                for batch in batches:
                    try:
                        handle(self._run_batch(batch))
                    except Exception as exc:  # pragma: no cover - defensive
                        log.exception("batch failed: %s", exc)
                        handle_crash(batch, exc)
            else:
                # Warm the shared rule baseline before the pool starts, so
                # worker threads never race on the lazy import.
                from . import rules

                rules.available()
                with ThreadPoolExecutor(max_workers=self.concurrency) as pool:
                    futures = {
                        pool.submit(self._run_batch, batch): batch
                        for batch in batches
                    }
                    for future in as_completed(futures):
                        batch = futures[future]
                        try:
                            handle(future.result())
                        except Exception as exc:  # pragma: no cover - defensive
                            log.exception("batch failed: %s", exc)
                            handle_crash(batch, exc)
        except BaseException:
            # The run record must not be left open: a row with
            # finished_at=NULL is indistinguishable from a run in flight.
            summary.wall_seconds = time.perf_counter() - started_wall
            self._persist(
                run_id, summary, mention_rows, raw_rows, status_rows, write_mentions
            )
            self.cache.flush()
            raise

        summary.wall_seconds = time.perf_counter() - started_wall
        summary.cost_cny = (
            summary.prompt_tokens / 1000 * self.pricing.get("prompt", 0.0)
            + summary.completion_tokens / 1000 * self.pricing.get("completion", 0.0)
        )

        self._persist(
            run_id, summary, mention_rows, raw_rows, status_rows, write_mentions
        )
        self.cache.flush()
        return summary

    def _persist(
        self,
        run_id: int,
        summary: RunSummary,
        mention_rows: list[tuple],
        raw_rows: list[tuple],
        status_rows: list[tuple],
        write_mentions: bool = True,
    ) -> None:
        """Write the results and close the run record."""
        if write_mentions and mention_rows:
            self.conn.executemany(
                "INSERT OR REPLACE INTO llm_mentions"
                " (run_id, review_id, product_id, review_date, aspect, sentiment,"
                "  severity, evidence, actionable, rating, extractor, model, prompt_style)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                mention_rows,
            )
        if raw_rows:
            self.conn.executemany(
                "INSERT INTO llm_raw_responses"
                " (run_id, request_hash, review_ids, latency_ms, attempts, cached,"
                "  valid, problems, response_text, prompt_tokens, completion_tokens)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                raw_rows,
            )
        if status_rows:
            # REPLACE rather than INSERT: a review that is retried in a later
            # run keeps exactly one ledger row, and the newest outcome wins.
            self.conn.executemany(
                "INSERT OR REPLACE INTO llm_review_status"
                " (run_id, review_id, model, prompt_style, status, error, attempts)"
                " VALUES (?,?,?,?,?,?,?)",
                status_rows,
            )
        self.conn.execute(
            "UPDATE llm_runs SET finished_at=?, reviews_total=?, reviews_ok=?,"
            " reviews_failed=?, mentions_total=?, schema_valid=?, schema_invalid=?,"
            " requests_total=?, requests_retried=?, requests_cached=?,"
            " prompt_tokens=?, completion_tokens=?, cost_cny=?, wall_seconds=?"
            " WHERE id=?",
            (
                time.strftime("%Y-%m-%d %H:%M:%S"),
                summary.reviews_total,
                summary.reviews_ok,
                summary.reviews_failed,
                summary.mentions_total,
                summary.schema_valid,
                summary.schema_invalid,
                summary.requests_total,
                summary.requests_retried,
                summary.requests_cached,
                summary.prompt_tokens,
                summary.completion_tokens,
                summary.cost_cny,
                summary.wall_seconds,
                run_id,
            ),
        )
        self.conn.commit()


def list_runs(
    conn: sqlite3.Connection,
    limit: int = 10,
    include_benchmarks: bool = False,
) -> list[int]:
    """Run ids worth evaluating, newest first.

    Benchmark runs are excluded by default: they sweep reviews the gold set
    does not cover, so scoring them against the gold set would produce
    meaningless F1 numbers.
    """
    sql = "SELECT id FROM llm_runs"
    params: list = []
    if not include_benchmarks:
        sql += " WHERE notes != ?"
        params.append("benchmark")
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(int(limit))
    return [row["id"] for row in conn.execute(sql, params)]


def estimate_cost(prompt_tokens: int, completion_tokens: int, pricing: dict) -> float:
    """Cost in CNY for a token count, given a per-1,000-token price table."""
    return (
        prompt_tokens / 1000 * pricing.get("prompt", 0.0)
        + completion_tokens / 1000 * pricing.get("completion", 0.0)
    )
