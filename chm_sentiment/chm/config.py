"""Paths, constants and tunable thresholds for the pipeline."""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent          # .../chm_sentiment/chm
SCHEMA_PATH = BASE_DIR / "schema.sql"

DB_PATH = Path(os.environ.get("CHM_DB", BASE_DIR.parent / "data" / "chm.db"))
DATASET_DIR = Path(
    os.environ.get(
        "CHM_DATASET_DIR",
        BASE_DIR.parent / "data" / "Chinese-Herbal-Medicine-Sentiment" / "data",
    )
)

# Privacy: the raw user id is never persisted, only a salted truncated hash.
USER_HASH_SALT = os.environ.get("CHM_USER_SALT", "chm-sentiment-v1")
USER_HASH_LEN = 16

# The dataset ships a 1-5 star rating plus a 好评/中评/差评 bucket. The bucket is
# the ground truth; when it is missing the rating decides the label
# (1 -> negative, 2-3 -> neutral, 4-5 -> positive).
SENTIMENT_BY_RATING = {
    1: "negative",
    2: "neutral",
    3: "neutral",
    4: "positive",
    5: "positive",
}

SENTIMENT_ALIASES = {
    "positive": "positive", "pos": "positive", "好评": "positive",
    "正面": "positive", "good": "positive",
    "neutral": "neutral", "neu": "neutral", "中评": "neutral",
    "中性": "neutral", "mid": "neutral",
    "negative": "negative", "neg": "negative", "差评": "negative",
    "负面": "negative", "bad": "negative",
}

TIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
    "%Y/%m/%d",
    "%Y年%m月%d日",
    "%Y-%m-%dT%H:%M:%S",
)

# Platform generated filler: kept in the warehouse but never aggregated.
PLACEHOLDER_PATTERNS = (
    "未填写评价",
    "没有填写评价",
    "未及时填写评价",
    "未填写评价内容",
    "默认好评",
    "该用户觉得商品不错",
    "用户未评价",
)

MIN_TEXT_LEN = 1        # below this -> rejected as empty_text
SHORT_TEXT_LEN = 2      # below this -> flagged too_short
MAX_EVIDENCE_LEN = 60   # evidence quotes are verbatim but clipped

ALL_PRODUCTS = "__ALL__"      # roll-up key in the daily stats tables
VOLUME_SATURATION = 30        # mentions at which the risk volume weight saturates
DEFAULT_RECENT_DAYS = 30      # window used by compare_windows / alerts

ALERT_MIN_MENTIONS = 5
ALERT_NEG_RATE = 0.25
ALERT_SEVERITY = 3.5
ALERT_SPIKE_DELTA = 0.15
