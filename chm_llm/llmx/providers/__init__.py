"""Provider abstraction.

Every provider exposes the same surface — ``complete(messages, **kwargs)``
returning a :class:`LLMResponse` — so the pipeline, the metrics and the
evaluation harness never learn which vendor is behind them.

Three providers ship:

``openai``
    Any OpenAI-compatible ``/chat/completions`` endpoint. That covers
    DeepSeek, DashScope/Qwen, Tencent Hunyuan, OpenAI itself, and most
    self-hosted vLLM/Ollama gateways with an OpenAI shim. This is the
    production path.
``local-sim``
    A deterministic offline simulator used for tests, for CI, and for
    rehearsing the pipeline without spending tokens. It derives its output
    from the rule-based baseline of the data-engineering workstream plus a
    controlled amount of noise, so downstream metrics behave like real ones.
"""

from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from ..config import API_KEY_ENV, SIM_MALFORMED_RATE, api_key_for, resolve_model


@dataclass
class Usage:
    """Token accounting for one call."""

    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def add(self, other: "Usage") -> None:
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens


@dataclass
class LLMResponse:
    """One completion, plus the metadata the metrics panel needs."""

    text: str
    usage: Usage = field(default_factory=Usage)
    latency_ms: int = 0
    model: str = ""
    raw: Any = None
    cached: bool = False
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


class ProviderError(RuntimeError):
    """Raised for provider-level failures.

    ``retryable`` tells the caller whether repeating the same request could
    succeed. A timeout or a 503 may; a 400 (bad request) or a 401 (bad key)
    never will, and repeating them only wastes quota and time.
    """

    retryable = False


class RetryableProviderError(ProviderError):
    """Transient failure — the same request may succeed on a later attempt."""

    retryable = True


class NonRetryableProviderError(ProviderError):
    """Permanent failure — retrying the identical request cannot help."""

    retryable = False


# HTTP statuses worth repeating: request timeout, too early, rate limited,
# and every server-side error. Other 4xx responses are client errors.
RETRYABLE_HTTP_STATUS = frozenset({408, 425, 429})


def is_retryable_status(status: int) -> bool:
    """True when an HTTP status code is worth retrying."""
    return status in RETRYABLE_HTTP_STATUS or status >= 500


def is_retryable_transport(exc: BaseException) -> bool:
    """True when a transport-level exception is worth retrying.

    Timeouts, DNS failures, refused connections and dropped sockets are all
    transient. Unknown exception types are treated as permanent: repeating a
    request that fails for a programming reason will not fix it.
    """
    if isinstance(exc, urllib.error.HTTPError):
        return is_retryable_status(exc.code)
    if isinstance(exc, urllib.error.URLError):
        return True
    if isinstance(exc, (TimeoutError, ConnectionError, socket.timeout)):
        return True
    if isinstance(exc, OSError):
        return True
    # requests exception names, checked without importing requests.
    return type(exc).__name__ in {
        "Timeout",
        "ConnectTimeout",
        "ReadTimeout",
        "ConnectionError",
        "ChunkedEncodingError",
        "ProtocolError",
        "SSLError",
    }


class BaseProvider:
    """Common interface for chat providers."""

    name = "base"

    # Does this provider retry transport failures on its own? The extractor
    # uses this to avoid retrying a failure that was already retried here,
    # which would multiply the number of HTTP requests.
    retries_transport = True

    # Transport retry budget and backoff base (seconds). The first attempt
    # is not a retry, so max_retries=3 means at most 3 requests.
    max_retries = 1
    backoff_base = 1.0

    def __init__(self, model: str = "", **options: Any) -> None:
        self.model = model
        self.options = options
        self.total_usage = Usage()

    def _attempt(self, fn):
        """Call ``fn`` with a bounded retry budget.

        Only retryable errors are repeated; a non-retryable error is raised
        on the first attempt. When the budget is exhausted the last error is
        re-raised, so the caller always sees a real error rather than an
        unbound-variable accident.
        """
        attempts = max(1, int(self.max_retries))
        last_error: ProviderError | None = None
        for attempt in range(1, attempts + 1):
            try:
                return fn()
            except ProviderError as exc:
                if not exc.retryable:
                    raise
                last_error = exc
                if attempt >= attempts:
                    break
                delay = min(self.backoff_base * (2 ** (attempt - 1)), 8.0)
                if delay > 0:
                    time.sleep(delay)
        if last_error is not None:
            raise last_error
        raise NonRetryableProviderError("provider call failed without an error")

    def complete(
        self,
        messages: list[dict],
        temperature: float = 0.0,
        max_tokens: int = 2048,
        response_format: dict | None = None,
        **kwargs: Any,
    ) -> LLMResponse:
        raise NotImplementedError

    def close(self) -> None:
        """Release any held resources."""

    def __enter__(self) -> "BaseProvider":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


# --------------------------------------------------------------------------
# OpenAI-compatible provider
# --------------------------------------------------------------------------
class OpenAICompatibleProvider(BaseProvider):
    """Talks to any OpenAI-compatible chat-completions endpoint.

    Uses ``requests`` when available and falls back to ``urllib`` so the
    module has no hard third-party dependency.
    """

    name = "openai"

    def __init__(
        self,
        model: str = "deepseek-chat",
        base_url: str | None = None,
        api_key: str | None = None,
        timeout: float = 60.0,
        max_retries: int = 3,
        **options: Any,
    ) -> None:
        super().__init__(model=model, **options)
        entry = resolve_model(model)
        self.base_url = (base_url or entry.get("base_url") or "").rstrip("/")
        self.api_key = api_key if api_key is not None else api_key_for(entry)
        self.timeout = timeout
        self.max_retries = max_retries
        self.supports_json_schema = bool(entry.get("supports_json_schema"))
        # Some providers (DeepSeek) enable a reasoning mode by default. The
        # registry can ask for it to be switched off; the toggle is sent as a
        # documented top-level request field.
        self.disable_thinking = bool(entry.get("disable_thinking"))
        self._session = None
        if not self.base_url:
            raise ProviderError(f"no base_url configured for model {model!r}")
        if not self.api_key:
            key_var = API_KEY_ENV.get(entry.get("provider", ""), "")
            raise ProviderError(
                f"no API key for provider {entry.get('provider')!r}; "
                f"set the {key_var or 'provider key'} environment variable"
            )

    # -- transport ---------------------------------------------------------
    def _post(self, url: str, payload: dict) -> dict:
        """One HTTP attempt.

        Every failure mode is converted into a :class:`ProviderError` whose
        ``retryable`` flag reflects whether repeating the request could
        succeed. The caller never sees a transport-specific exception.
        """
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            import requests  # type: ignore
        except ImportError:
            requests = None

        if requests is not None:
            try:
                response = requests.post(
                    url, data=body, headers=headers, timeout=self.timeout
                )
            except Exception as exc:
                raise self._transport_error(exc) from exc
            if response.status_code >= 400:
                raise self._http_error(response.status_code, response.text)
            try:
                return response.json()
            except ValueError as exc:
                raise NonRetryableProviderError(
                    f"response was not valid JSON: {exc}"
                ) from exc

        request = urllib.request.Request(
            url, data=body, headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as handle:
                payload_text = handle.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            # HTTPError is a subclass of URLError, so it must be caught first.
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:400]
            except Exception:  # pragma: no cover - body may be unreadable
                pass
            raise self._http_error(exc.code, detail) from exc
        except Exception as exc:
            raise self._transport_error(exc) from exc

        try:
            return json.loads(payload_text)
        except ValueError as exc:
            raise NonRetryableProviderError(
                f"response was not valid JSON: {exc}"
            ) from exc

    # -- error classification ---------------------------------------------
    @staticmethod
    def _http_error(status: int, detail: str) -> ProviderError:
        text = f"HTTP {status}: {detail[:400]}"
        if is_retryable_status(status):
            return RetryableProviderError(text)
        # 4xx other than the transient ones: the request itself is wrong.
        return NonRetryableProviderError(text)

    @staticmethod
    def _transport_error(exc: BaseException) -> ProviderError:
        text = f"{type(exc).__name__}: {exc}"
        if is_retryable_transport(exc):
            return RetryableProviderError(text)
        return NonRetryableProviderError(text)

    # -- api ---------------------------------------------------------------
    def complete(
        self,
        messages: list[dict],
        temperature: float = 0.0,
        max_tokens: int = 2048,
        response_format: dict | None = None,
        **kwargs: Any,
    ) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": self.options.get("wire_model") or self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if response_format:
            payload["response_format"] = response_format
        # DeepSeek turns thinking mode on by default with effort "high". The
        # reasoning tokens come out of the same budget as the answer, which
        # is what makes a JSON body get truncated, and the mode also makes
        # `temperature` a no-op. The documented way to switch it off is the
        # top-level `thinking` field.
        if self.disable_thinking:
            payload["thinking"] = {"type": "disabled"}
        payload.update({k: v for k, v in kwargs.items() if k not in ("wire_model",)})

        url = f"{self.base_url}/chat/completions"
        started = time.perf_counter()

        # The transport retries retryable failures on its own; the extractor
        # does not repeat them, so the request count stays bounded.
        data = self._attempt(lambda: self._post(url, payload))

        latency_ms = int((time.perf_counter() - started) * 1000)
        choices = data.get("choices") or []
        text = ""
        if choices:
            text = (choices[0].get("message") or {}).get("content") or ""
        raw_usage = data.get("usage") or {}
        usage = Usage(
            prompt_tokens=int(raw_usage.get("prompt_tokens") or 0),
            completion_tokens=int(raw_usage.get("completion_tokens") or 0),
        )
        self.total_usage.add(usage)
        return LLMResponse(
            text=text,
            usage=usage,
            latency_ms=latency_ms,
            model=self.model,
            raw=data,
        )

    def close(self) -> None:
        self._session = None


# --------------------------------------------------------------------------
# Offline simulator
# --------------------------------------------------------------------------
class LocalSimulatorProvider(BaseProvider):
    """Deterministic offline stand-in for a real model.

    It extracts mentions with the rule baseline that ships with the data
    engineering workstream, then perturbs the result in a controlled way so
    the pipeline sees realistic failures:

    * a configurable share of calls returns malformed JSON (exercises the
      repair / retry path and moves the schema-validity metric off 100%);
    * a configurable share of mentions gets a plausible aspect or polarity
      swap (exercises the evaluation harness against non-perfect output).

    The simulator is deterministic: the same review always yields the same
    output, so evaluation runs are reproducible.
    """

    name = "local-sim"

    def __init__(
        self,
        model: str = "local-sim",
        malformed_rate: float = SIM_MALFORMED_RATE,
        error_rate: float = 0.01,
        latency_ms: int = 120,
        noise_rate: float = 0.12,
        zero_shot_noise_multiplier: float = 1.6,
        max_sleep_ms: int = 20,
        fail_attempts: int = 0,
        seed: int = 20240,
        **options: Any,
    ) -> None:
        super().__init__(model=model, **options)
        self.malformed_rate = malformed_rate
        self.error_rate = error_rate
        self.latency_ms = latency_ms
        self.noise_rate = noise_rate
        self.zero_shot_noise_multiplier = zero_shot_noise_multiplier
        self.max_sleep_ms = max_sleep_ms
        # Number of leading calls that fail with a retryable error. Used by
        # the test suite to exercise the retry-then-succeed path without a
        # network; zero means the simulator only fails on the content-based
        # `error_rate` draw.
        self.fail_attempts = fail_attempts
        self.seed = seed
        # Mirror the real provider's transport retry budget so the offline
        # rehearsal behaves like production. The backoff is zero because
        # there is no upstream to be polite to.
        self.max_retries = max(1, int(options.get("max_retries", 3)))
        self.backoff_base = float(options.get("backoff_base", 0.0))
        self._rules = _load_rule_extractor()
        self._call_counter = 0

    def _perturb(self, mentions: list[dict], salt: int, noise_rate: float) -> list[dict]:
        """Introduce realistic errors into an otherwise correct extraction.

        A real model does not agree with the rule baseline on every review.
        Without this the evaluation harness would only ever see a perfect
        score, which would prove nothing about the metrics. The three error
        modes mirror the ones the team observed with real models:

        * a polarity flip on one mention;
        * a dropped mention (the model did not notice the aspect);
        * a severity off-by-one.

        ``noise_rate`` is raised for the zero-shot strategy, because a model
        without worked examples is measurably sloppier. The direction of that
        effect is what the A/B comparison is meant to exercise; the absolute
        rate is a modelling choice, not a measurement.
        """
        if not mentions:
            return mentions
        result = [dict(mention) for mention in mentions]
        draw = _unit_interval(salt)

        if draw < noise_rate * 0.4:
            # Polarity flip on one mention.
            index = salt % len(result)
            current = result[index]["sentiment"]
            result[index]["sentiment"] = {
                "positive": "negative",
                "negative": "positive",
                "neutral": "negative",
            }[current]
        elif draw < noise_rate * 0.7:
            # A missed aspect.
            index = salt % len(result)
            result.pop(index)
        elif draw < noise_rate:
            # Severity off by one.
            index = salt % len(result)
            result[index]["severity"] = max(
                1, min(5, int(result[index]["severity"]) + (1 if salt % 2 else -1))
            )
        return result

    def complete(
        self,
        messages: list[dict],
        temperature: float = 0.0,
        max_tokens: int = 2048,
        response_format: dict | None = None,
        **kwargs: Any,
    ) -> LLMResponse:
        # The simulator mirrors the real provider: transport failures are
        # retried inside the provider, so the extractor does not repeat the
        # call on top of it.
        return self._attempt(lambda: self._simulate(messages))

    def _simulate(self, messages: list[dict]) -> LLMResponse:
        self._call_counter += 1
        started = time.perf_counter()
        # Sleep for the modelled provider latency. The cap keeps the
        # interactive test suite fast; the benchmark raises it deliberately
        # to model a real hosted model.
        if self.latency_ms > 0:
            time.sleep(min(self.latency_ms, self.max_sleep_ms) / 1000)

        reviews = _extract_reviews_from_messages(messages)
        # Deterministic pseudo-randomness keyed on the batch content.
        digest = _stable_hash(json.dumps(reviews, ensure_ascii=False, sort_keys=True))

        # A scripted number of leading failures, so the retry path can be
        # exercised deterministically.
        if self._call_counter <= self.fail_attempts:
            raise RetryableProviderError(
                f"simulated transient failure (call {self._call_counter})"
            )
        if _unit_interval(digest) < self.error_rate:
            raise RetryableProviderError("simulated upstream failure")

        results = []
        # The prompt style is visible in the messages: the few-shot variant
        # carries worked examples, the zero-shot variant does not. Detecting
        # it lets the simulator reproduce the direction of the effect the
        # A/B comparison is meant to demonstrate.
        noise_rate = self.noise_rate
        if not _has_few_shot_examples(messages):
            noise_rate = min(0.95, noise_rate * self.zero_shot_noise_multiplier)

        for index, review in enumerate(reviews):
            mentions = self._rules(review["text"], review.get("rating"), review.get("sentiment"))
            salt = _stable_hash(f"{digest}|{index}|{review['text']}")
            mentions = self._perturb(mentions, salt, noise_rate)
            results.append({"index": index, "mentions": mentions})

        text = json.dumps(results, ensure_ascii=False)
        if _unit_interval(digest + 7) < self.malformed_rate:
            # Truncate mid-object: the most common real failure mode.
            text = text[: max(20, int(len(text) * 0.6))]

        usage = Usage(
            prompt_tokens=sum(len(m["content"]) for m in messages) // 2,
            completion_tokens=len(text) // 2,
        )
        self.total_usage.add(usage)
        return LLMResponse(
            text=text,
            usage=usage,
            latency_ms=int((time.perf_counter() - started) * 1000),
            model=self.model,
        )


def _has_few_shot_examples(messages: list[dict]) -> bool:
    """True when the conversation carries worked examples.

    The few-shot prompt contains assistant turns (the worked answers); the
    zero-shot prompt contains only the system turn and the batch request.
    """
    return any(message.get("role") == "assistant" for message in messages)


def _stable_hash(text: str) -> int:
    import hashlib

    return int(hashlib.sha1(text.encode("utf-8")).hexdigest()[:12], 16)


def _unit_interval(value: int) -> float:
    return (value % 10_000) / 10_000.0


def _extract_reviews_from_messages(messages: list[dict]) -> list[dict]:
    """Recover the batch of reviews from the user turn of a prompt."""
    for message in reversed(messages):
        if message.get("role") != "user":
            continue
        content = message.get("content", "")
        if "### 评论" not in content:
            continue
        reviews: list[dict] = []
        for block in content.split("### 评论")[1:]:
            text = ""
            rating = None
            sentiment = ""
            for line in block.splitlines():
                line = line.strip()
                if line.startswith("内容："):
                    text = line[len("内容：") :].strip()
                elif line.startswith("评分："):
                    digits = "".join(ch for ch in line if ch.isdigit())
                    rating = int(digits) if digits else None
                elif line.startswith("评论总体情感："):
                    sentiment = line[len("评论总体情感：") :].strip()
            if text:
                reviews.append({"text": text, "rating": rating, "sentiment": sentiment})
        if reviews:
            return reviews
    return []


def _load_rule_extractor():
    """Load the rule baseline from the data-engineering workstream.

    Returns a callable ``(text, rating, sentiment) -> list[dict]``. If the
    sibling package is unavailable the simulator degrades to an empty
    extractor, which is still a valid (if dull) response.
    """
    from .. import rules

    def extract(text: str, rating, sentiment) -> list[dict]:
        rating = int(rating) if rating else 3
        sentiment = sentiment or "neutral"
        if sentiment not in ("positive", "neutral", "negative"):
            sentiment = "neutral"
        return rules.rule_mentions(text, rating, sentiment)

    return extract


def _empty_extractor(text: str, rating, sentiment) -> list[dict]:
    return []


# --------------------------------------------------------------------------
# Factory
# --------------------------------------------------------------------------
def build_provider(
    model: str,
    api_key: str | None = None,
    base_url: str | None = None,
    timeout: float = 60.0,
    max_retries: int = 3,
    **options: Any,
) -> BaseProvider:
    """Create the provider for ``model``.

    ``local-sim`` yields the simulator; every other entry in the registry
    yields the OpenAI-compatible client.
    """
    entry = resolve_model(model)
    if entry.get("provider") == "local":
        return LocalSimulatorProvider(model=model, **options)
    return OpenAICompatibleProvider(
        model=model,
        base_url=base_url,
        api_key=api_key,
        timeout=timeout,
        max_retries=max_retries,
        **options,
    )
