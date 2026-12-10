"""Cleaning rules: normalisation, validation, de-duplication.

Every adapter emits :class:`~chm.models.ReviewRecord`; this module turns it
into either a :class:`~chm.models.CleanedReview` or a
:class:`~chm.models.RejectedReview` with an explicit reason.

Rejection reasons
-----------------
``empty_text``    no usable characters after normalisation
``bad_rating``    rating missing and not derivable, or outside 1..5
``bad_time``      timestamp missing or unparseable
``bad_product``   product id missing
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import datetime

from .config import MIN_TEXT_LEN, PLACEHOLDER_PATTERNS, SENTIMENT_ALIASES
from .config import SENTIMENT_BY_RATING, SHORT_TEXT_LEN, TIME_FORMATS
from .config import USER_HASH_LEN, USER_HASH_SALT
from .models import CleanedReview, RejectedReview, ReviewRecord

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ZERO_WIDTH_RE = re.compile("[\u200b-\u200f\ufeff]")
_SPACE_RE = re.compile("[ \t\u3000]+")
_RUN_RE = re.compile(r"(.)\1{3,}")

# NFKC folds full-width punctuation into ASCII, which would destroy the clause
# boundaries the aspect extractor relies on - so hide them while folding.
_PROTECTED_PUNCT = "，。！？；：、（）《》【】“”‘’—…～"
_PUNCT_MAP = {ch: chr(0xE000 + i) for i, ch in enumerate(_PROTECTED_PUNCT)}
_PUNCT_UNMAP = {v: k for k, v in _PUNCT_MAP.items()}

_PLACEHOLDER_RE = re.compile("|".join(PLACEHOLDER_PATTERNS))


def _protect(text: str) -> str:
    return "".join(_PUNCT_MAP.get(ch, ch) for ch in text)


def _restore(text: str) -> str:
    return "".join(_PUNCT_UNMAP.get(ch, ch) for ch in text)


def normalize_text(text: str) -> str:
    """NFKC fold, drop control/zero-width chars, collapse noise."""
    text = _restore(unicodedata.normalize("NFKC", _protect(str(text or ""))))
    text = _ZERO_WIDTH_RE.sub("", text)
    text = _CONTROL_RE.sub("", text)
    text = text.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    text = _SPACE_RE.sub(" ", text)
    text = _RUN_RE.sub(r"\1\1", text)
    return text.strip()


def is_placeholder(text: str) -> bool:
    """True for platform generated texts such as '此用户未填写评价内容'."""
    return bool(text) and bool(_PLACEHOLDER_RE.search(text))


def coerce_rating(value) -> int | None:
    """Accept 5, '5', '5星', 4.0 ... return an int in 1..5 or None."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            rating = int(round(float(value)))
        except (TypeError, ValueError):
            return None
    else:
        text = unicodedata.normalize("NFKC", str(value)).strip()
        match = re.search(r"(\d+(?:\.\d+)?)", text)
        if not match:
            return None
        try:
            rating = int(round(float(match.group(1))))
        except ValueError:
            return None
    return rating if 1 <= rating <= 5 else None


def coerce_sentiment(value) -> str | None:
    """Map 好评/中评/差评 and English aliases onto the canonical labels."""
    if value is None:
        return None
    return SENTIMENT_ALIASES.get(str(value).strip().lower())


def parse_time(value) -> datetime | None:
    """Parse the timestamps seen in the dataset and in scraper exports."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(microsecond=0)
    text = unicodedata.normalize("NFKC", str(value)).strip()
    if not text:
        return None
    if re.fullmatch(r"\d{10,13}", text):
        epoch = int(text)
        if epoch >= 10_000_000_000:          # milliseconds
            epoch //= 1000
        try:
            return datetime.fromtimestamp(epoch).replace(microsecond=0)
        except (OSError, OverflowError, ValueError):
            return None
    for fmt in TIME_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def hash_user(user_key: str) -> str:
    """Salted, truncated hash - the only user identifier we persist."""
    payload = f"{USER_HASH_SALT}|{user_key or ''}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:USER_HASH_LEN]


def dedupe_hash(user_hash: str, product_id: str, text: str, review_time: str) -> str:
    """Stable identity of a review: same user + product + text + time."""
    payload = "|".join([user_hash, product_id, text, review_time])
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def clean_record(rec: ReviewRecord) -> "CleanedReview | RejectedReview":
    """Validate + normalise one record. Never raises on dirty input."""
    raw = rec.raw or {}
    text = normalize_text(rec.review_text)
    product_id = re.sub(r"\.0$", "", str(rec.product_id or "").strip())
    if not product_id:
        return RejectedReview("bad_product", raw)

    rating = coerce_rating(rec.rating)
    sentiment = coerce_sentiment(rec.sentiment_label)
    flags: list[str] = []

    if rating is None:
        if sentiment is None:
            return RejectedReview("bad_rating", raw)
        rating = {"positive": 5, "negative": 1, "neutral": 3}[sentiment]
        flags.append("rating_imputed")
    if sentiment is None:
        sentiment = SENTIMENT_BY_RATING[rating]
        flags.append("sentiment_imputed")
    elif SENTIMENT_BY_RATING[rating] != sentiment:
        flags.append("label_rating_mismatch")

    stamp = parse_time(rec.review_time)
    if stamp is None:
        return RejectedReview("bad_time", raw)

    if not text or len(text) < MIN_TEXT_LEN:
        return RejectedReview("empty_text", raw)
    if len(text) < SHORT_TEXT_LEN:
        flags.append("too_short")

    informative = 1
    if is_placeholder(text):
        flags.append("placeholder_text")
        informative = 0

    review_time = stamp.strftime("%Y-%m-%d %H:%M:%S")
    review_date = stamp.strftime("%Y-%m-%d")
    user_hash = hash_user(rec.user_key)

    return CleanedReview(
        dedupe_hash=dedupe_hash(user_hash, product_id, text, review_time),
        product_id=product_id,
        user_hash=user_hash,
        review_text=text,
        review_text_raw=str(rec.review_text or ""),
        rating=rating,
        sentiment=sentiment,
        sentiment_raw=str(rec.sentiment_label) if rec.sentiment_label is not None else None,
        review_time=review_time,
        review_date=review_date,
        source=rec.source or "scraper",
        source_ref=rec.source_ref or "",
        is_informative=informative,
        flags=flags,
    )
