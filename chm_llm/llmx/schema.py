"""The fixed extraction schema, plus validation and repair.

The project plan fixes one output shape for the whole system::

    {"aspect": "Logistics", "sentiment": "Negative", "severity": 3,
     "evidence": "物流太慢了，下单到收货等了九天", "actionable": true}

A review may carry several aspects, so the wire format is a batch of those
objects. Three envelope shapes are accepted on input (bare list, single
object, ``{"mentions": [...]}``) because different models wrap structured
output differently and we would rather be liberal on the way in than lose
rows to a formatting difference.
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterable

from .config import (
    ACTIONABLE_ASPECTS,
    ASPECT_KEYS,
    SEVERITY_MAX,
    SEVERITY_MIN,
    SENTIMENTS,
)

MAX_EVIDENCE_LEN = 60

# The JSON Schema handed to providers that support strict structured output.
# `severity` is bounded, `aspect`/`sentiment` are closed vocabularies, and
# `additionalProperties` is false so the model cannot invent fields.
MENTION_JSON_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "mentions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "aspect": {"type": "string", "enum": list(ASPECT_KEYS)},
                    "sentiment": {"type": "string", "enum": list(SENTIMENTS)},
                    "severity": {
                        "type": "integer",
                        "minimum": SEVERITY_MIN,
                        "maximum": SEVERITY_MAX,
                    },
                    "evidence": {"type": "string"},
                    "actionable": {"type": "boolean"},
                },
                "required": [
                    "aspect",
                    "sentiment",
                    "severity",
                    "evidence",
                    "actionable",
                ],
                "additionalProperties": False,
            },
        }
    },
    "required": ["mentions"],
    "additionalProperties": False,
}

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.S)
# Chinese and ASCII quotation marks both show up in free-text model output.
_QUOTE_MAP = {
    "“": '"',
    "”": '"',
    "‘": "'",
    "’": "'",
    "，": ",",
    "：": ":",
}


class SchemaError(ValueError):
    """Raised when a model output cannot be coerced into the fixed schema."""


def _split_batched(
    payload: Any, problems: "list[str] | None" = None
) -> "list[tuple[int | None, list[dict]]]":
    """Split a batched response into ``(index, mentions)`` pairs.

    Three batch shapes are accepted:

    * ``[{"index": 0, "mentions": [...]}, ...]`` — the shape the prompt asks
      for;
    * ``[{"aspect": ...}, ...]`` — a bare list of mentions, treated as one
      unnamed group;
    * ``{"mentions": [...]}`` — a single group with no index.
    """
    if isinstance(payload, dict):
        if "results" in payload and isinstance(payload["results"], list):
            payload = payload["results"]
        elif "mentions" in payload:
            return [(None, normalise_mentions(payload, problems))]
        else:
            raise SchemaError("object without a recognisable mention array")

    if not isinstance(payload, list):
        raise SchemaError(f"unsupported payload type {type(payload).__name__}")

    # A bare list of mention objects (no wrapper) -> one unnamed group.
    if payload and all(isinstance(item, dict) and "mentions" not in item for item in payload):
        return [(None, normalise_mentions(payload, problems))]

    groups: list[tuple[int | None, list[dict]]] = []
    for item in payload:
        if not isinstance(item, dict):
            raise SchemaError("batch entry must be an object")
        index = item.get("index")
        if index is not None:
            try:
                index = int(index)
            except (TypeError, ValueError) as exc:
                raise SchemaError(f"bad index {item.get('index')!r}") from exc
        groups.append((index, normalise_mentions(item, problems)))
    return groups


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------
def strip_fences(text: str) -> str:
    """Remove a markdown code fence, if the model wrapped its JSON in one."""
    if not text:
        return ""
    match = _FENCE_RE.search(text)
    return match.group(1).strip() if match else text.strip()


def _balance_braces(text: str) -> str:
    """Repair a JSON fragment that was cut off mid-object.

    Token limits are the most common failure mode for structured output, and
    a truncated response usually still contains complete mentions before the
    cut. We close the open string and the open brackets so the prefix becomes
    parseable; anything after the cut is dropped.
    """
    depth = 0
    in_string = False
    escape = False
    stack: list[str] = []
    for char in text:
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
            stack.append("}" if char == "{" else "]")
        elif char in "}]":
            depth -= 1
            if stack:
                stack.pop()
    if depth <= 0 and not in_string:
        return text
    repaired = text
    if in_string:
        repaired += '"'
    # Drop a dangling key or comma before closing.
    repaired = repaired.rstrip().rstrip(",")
    if repaired.endswith(":"):
        repaired = repaired[:-1]
    repaired += "".join(reversed(stack))
    return repaired


def parse_json_loose(text: str) -> Any:
    """Parse JSON out of a model response, tolerating the usual noise.

    Raises :class:`SchemaError` when nothing parseable is found.
    """
    if text is None:
        raise SchemaError("empty response")
    candidate = strip_fences(text)
    if not candidate:
        raise SchemaError("empty response")

    attempts = [candidate]
    # Balance braces in case the response was cut off mid-object.
    balanced = _balance_braces(candidate)
    if balanced != candidate:
        attempts.append(balanced)
    # A bare object / array embedded in prose.
    for opener, closer in (("{", "}"), ("[", "]")):
        start = candidate.find(opener)
        end = candidate.rfind(closer)
        if start != -1 and end > start:
            attempts.append(candidate[start : end + 1])

    last_error: Exception | None = None
    for attempt in attempts:
        for variant in (attempt, _normalise_quotes(attempt)):
            try:
                return json.loads(variant)
            except json.JSONDecodeError as exc:
                last_error = exc
    raise SchemaError(f"invalid JSON: {last_error}")


def _normalise_quotes(text: str) -> str:
    """Replace Chinese full-width punctuation that breaks strict JSON."""
    for bad, good in _QUOTE_MAP.items():
        text = text.replace(bad, good)
    return text


# --------------------------------------------------------------------------
# Coercion
# --------------------------------------------------------------------------
_SENTIMENT_ALIASES = {
    "positive": "positive",
    "pos": "positive",
    "p": "positive",
    "good": "positive",
    "好评": "positive",
    "正面": "positive",
    "neutral": "neutral",
    "neu": "neutral",
    "n": "neutral",
    "mid": "neutral",
    "mixed": "neutral",
    "中评": "neutral",
    "中性": "neutral",
    "negative": "negative",
    "neg": "negative",
    "n": "negative",
    "bad": "negative",
    "差评": "negative",
    "负面": "negative",
}

_ASPECT_ALIASES = {
    "efficacy": "Efficacy",
    "effect": "Efficacy",
    "effectiveness": "Efficacy",
    "疗效": "Efficacy",
    "功效": "Efficacy",
    "quality": "Quality",
    "品质": "Quality",
    "质量": "Quality",
    "taste": "Taste",
    "taste&smell": "Taste",
    "flavour": "Taste",
    "口感": "Taste",
    "味道": "Taste",
    "packaging": "Packaging",
    "包装": "Packaging",
    "logistics": "Logistics",
    "delivery": "Logistics",
    "shipping": "Logistics",
    "物流": "Logistics",
    "快递": "Logistics",
    "freshness": "Freshness",
    "expiry&freshness": "Freshness",
    "expiry": "Freshness",
    "新鲜": "Freshness",
    "保质期": "Freshness",
    "price": "Price",
    "价格": "Price",
    "authenticity": "Authenticity",
    "genuine": "Authenticity",
    "正品": "Authenticity",
    "service": "Service",
    "服务": "Service",
    "sideeffect": "SideEffect",
    "sideeffect": "SideEffect",
    "sideeffects": "SideEffect",
    "副作用": "SideEffect",
    "description": "Description",
    "descriptionmatch": "Description",
    "描述": "Description",
    "usage": "Usage",
    "usage&dosage": "Usage",
    "dosage": "Usage",
    "用法": "Usage",
}

# Chinese severity words occasionally appear instead of an integer.
_SEVERITY_WORDS = {
    "无": 1,
    "轻微": 1,
    "轻微": 2,
    "一般": 2,
    "中等": 3,
    "较严重": 4,
    "严重": 4,
    "非常严重": 5,
    "致命": 5,
}


def coerce_sentiment(value: Any) -> str:
    text = str(value).strip().lower()
    if text in SENTIMENTS:
        return text
    if text in _SENTIMENT_ALIASES:
        return _SENTIMENT_ALIASES[text]
    for key, mapped in _SENTIMENT_ALIASES.items():
        if key in text:
            return mapped
    raise SchemaError(f"unknown sentiment {value!r}")


def coerce_aspect(value: Any) -> str:
    text = str(value).strip()
    if text in ASPECT_KEYS:
        return text
    lowered = text.lower().replace(" ", "")
    if lowered in _ASPECT_ALIASES:
        return _ASPECT_ALIASES[lowered]
    for key, mapped in _ASPECT_ALIASES.items():
        if key in lowered:
            return mapped
    raise SchemaError(f"unknown aspect {value!r}")


def coerce_severity(value: Any) -> int:
    if isinstance(value, bool):
        raise SchemaError("severity must not be a boolean")
    if isinstance(value, (int, float)):
        number = int(round(value))
    else:
        text = str(value).strip()
        if text in _SEVERITY_WORDS:
            number = _SEVERITY_WORDS[text]
        else:
            try:
                number = int(round(float(text)))
            except ValueError as exc:
                raise SchemaError(f"unknown severity {value!r}") from exc
    if number < SEVERITY_MIN or number > SEVERITY_MAX:
        raise SchemaError(f"severity {number} out of range")
    return number


def coerce_actionable(value: Any, aspect: str) -> bool:
    """Coerce the flag, then enforce the business rule for `Price`."""
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "yes", "1", "是", "y"):
            flag = True
        elif lowered in ("false", "no", "0", "否", "n", ""):
            flag = False
        else:
            raise SchemaError(f"unknown actionable {value!r}")
    elif isinstance(value, bool):
        flag = value
    elif isinstance(value, (int, float)):
        flag = bool(value)
    elif value is None:
        flag = False
    else:
        raise SchemaError(f"unknown actionable {value!r}")
    # Price is a business decision, not an operational fix — never actionable.
    if aspect not in ACTIONABLE_ASPECTS:
        return False
    return flag


def _clip_evidence(text: str) -> str:
    text = " ".join(str(text).split())
    if len(text) > MAX_EVIDENCE_LEN:
        return text[:MAX_EVIDENCE_LEN].rstrip() + "…"
    return text


def coerce_mention(raw: Any) -> dict:
    """Coerce one raw object into the fixed mention schema."""
    if not isinstance(raw, dict):
        raise SchemaError(f"mention must be an object, got {type(raw).__name__}")
    missing = [
        field
        for field in ("aspect", "sentiment", "severity", "evidence", "actionable")
        if field not in raw
    ]
    if missing:
        raise SchemaError(f"missing field(s): {', '.join(missing)}")

    aspect = coerce_aspect(raw["aspect"])
    sentiment = coerce_sentiment(raw["sentiment"])
    severity = coerce_severity(raw["severity"])
    evidence = _clip_evidence(raw["evidence"])
    if not evidence:
        raise SchemaError("empty evidence")
    actionable = coerce_actionable(raw["actionable"], aspect)
    return {
        "aspect": aspect,
        "sentiment": sentiment,
        "severity": severity,
        "evidence": evidence,
        "actionable": actionable,
    }


def normalise_mentions(payload: Any, problems: "list[str] | None" = None) -> list[dict]:
    """Turn any accepted envelope into a list of coerced mentions.

    A malformed mention is dropped rather than failing the whole batch —
    one bad row must not lose the good rows beside it. This matters most for
    truncated responses, where the final mention is usually cut in half and
    the mentions before it are perfectly good. When ``problems`` is
    supplied, each dropped mention is described there so the caller can mark
    the response as schema-invalid and retry it.
    """
    if isinstance(payload, dict):
        if "mentions" in payload:
            items = payload.get("mentions")
        elif "results" in payload:
            items = payload.get("results")
        elif "aspect" in payload:
            items = [payload]
        else:
            raise SchemaError("object without a recognisable mention array")
    elif isinstance(payload, list):
        items = payload
    else:
        raise SchemaError(f"unsupported payload type {type(payload).__name__}")

    if items is None:
        return []
    if not isinstance(items, list):
        raise SchemaError("mentions must be a list")

    mentions: list[dict] = []
    for position, item in enumerate(items):
        try:
            mentions.append(coerce_mention(item))
        except SchemaError as exc:
            if problems is not None:
                problems.append(f"mention {position} dropped: {exc}")
    return mentions


def parse_mentions(text: str) -> list[dict]:
    """Parse and coerce a raw model response into mentions.

    Strict: raises :class:`SchemaError` if the response cannot be
    understood, or if any mention in it violates the contract. Use
    :func:`parse_batched` for batched responses, where a partial result is
    more useful than an exception.
    """
    problems: list[str] = []
    mentions = normalise_mentions(parse_json_loose(text), problems)
    if problems:
        raise SchemaError("; ".join(problems))
    return mentions


def parse_batched(text: str, problems: "list[str] | None" = None) -> "dict[int | None, list[dict]]":
    """Parse a batched response into ``{index: mentions}``.

    A response that carries no index at all is mapped to ``None``, which the
    caller treats as "apply to the single review in this batch". Individual
    malformed mentions are dropped; pass ``problems`` to collect the reasons.
    """
    groups = _split_batched(parse_json_loose(text), problems)
    result: dict[int | None, list[dict]] = {}
    for index, mentions in groups:
        if index in result:
            # Duplicate index: keep the group with more mentions.
            if len(mentions) > len(result[index]):
                result[index] = mentions
        else:
            result[index] = mentions
    return result


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------
def validate_mentions(mentions: Iterable[dict], review_text: str = "") -> list[str]:
    """Return a list of problems; an empty list means the output is valid.

    Beyond the JSON Schema we enforce two business rules the schema cannot
    express:

    * ``evidence`` must be a verbatim span of the review, so the dashboard can
      always drill down to the original text;
    * one review may mention the same aspect at most once (highest severity
      wins), matching the warehouse's unique key on ``(review_id, aspect)``.
    """
    problems: list[str] = []
    seen: dict[str, int] = {}
    for index, mention in enumerate(mentions):
        aspect = mention.get("aspect")
        if aspect not in ASPECT_KEYS:
            problems.append(f"[{index}] aspect {aspect!r} outside the taxonomy")
        sentiment = mention.get("sentiment")
        if sentiment not in SENTIMENTS:
            problems.append(f"[{index}] sentiment {sentiment!r} not in vocabulary")
        severity = mention.get("severity")
        if not isinstance(severity, int) or not (
            SEVERITY_MIN <= severity <= SEVERITY_MAX
        ):
            problems.append(f"[{index}] severity {severity!r} out of range")
        if not str(mention.get("evidence", "")).strip():
            problems.append(f"[{index}] empty evidence")
        if aspect not in ACTIONABLE_ASPECTS and mention.get("actionable"):
            problems.append(f"[{index}] aspect {aspect!r} must not be actionable")
        if aspect in seen:
            problems.append(
                f"[{index}] duplicate aspect {aspect!r} (first seen at {seen[aspect]})"
            )
        else:
            seen[aspect] = index
        if review_text:
            evidence = str(mention.get("evidence", "")).rstrip("…")
            if evidence and evidence not in review_text:
                problems.append(
                    f"[{index}] evidence is not a verbatim span of the review"
                )
    return problems


def is_valid(mentions: Iterable[dict], review_text: str = "") -> bool:
    return not validate_mentions(mentions, review_text)
