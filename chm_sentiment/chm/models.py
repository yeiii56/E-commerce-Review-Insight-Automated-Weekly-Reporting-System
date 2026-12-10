"""Canonical data structures shared by adapters, cleaning and storage."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ReviewRecord:
    """Normalised review produced by any adapter (dataset or scraper)."""

    product_id: str = ""
    user_key: str = ""
    review_text: str = ""
    rating: Any = None
    sentiment_label: Any = None
    review_time: Any = None
    source: str = "scraper"
    source_ref: str = ""
    raw: dict = field(default_factory=dict)


@dataclass
class CleanedReview:
    """A review that passed validation and is ready to be stored."""

    dedupe_hash: str
    product_id: str
    user_hash: str
    review_text: str
    review_text_raw: str
    rating: int
    sentiment: str
    sentiment_raw: str | None
    review_time: str
    review_date: str
    source: str
    source_ref: str
    is_informative: int
    flags: list[str]


@dataclass
class RejectedReview:
    """A review that failed validation (kept for audit only)."""

    reason: str
    payload: dict


@dataclass
class AspectMention:
    """Extraction output with the FIXED schema.

    JSON representation::

        {"aspect": "Logistics", "sentiment": "Negative", "severity": 3,
         "evidence": "It took nine days from order to delivery",
         "actionable": true}
    """

    aspect: str
    sentiment: str
    severity: int
    evidence: str
    actionable: bool

    def to_dict(self, title_case: bool = True) -> dict:
        return {
            "aspect": self.aspect,
            "sentiment": self.sentiment.capitalize() if title_case else self.sentiment,
            "severity": self.severity,
            "evidence": self.evidence,
            "actionable": bool(self.actionable),
        }
