"""Paths, model registry, pricing and thresholds for the LLM extraction layer.

Owner: LLM Engineering (叶晶菁).

The module deliberately knows nothing about the data-engineering pipeline
except the location of the SQLite warehouse it reads from and writes to, so
that the two workstreams can evolve independently.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

# --------------------------------------------------------------------------
# Paths
# --------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent      # .../chm_llm
DATA_DIR = BASE_DIR / "data"
GOLD_DIR = DATA_DIR / "gold"
REPORT_DIR = DATA_DIR / "reports"
CACHE_DIR = DATA_DIR / "cache"

# The warehouse lives with the data-engineering workstream. CHM_DB overrides it.
_DEFAULT_DB = (
    BASE_DIR.parent / "chm_sentiment" / "data" / "chm.db"
)
DB_PATH = Path(os.environ.get("CHM_DB", _DEFAULT_DB))

PRICING_PATH = Path(
    os.environ.get("LLMX_PRICING", BASE_DIR / "data" / "pricing.json")
)

# --------------------------------------------------------------------------
# Extraction contract
# --------------------------------------------------------------------------
# The fixed output schema, shared with the rule-based baseline of the data
# engineering workstream: aspect / sentiment / severity / evidence / actionable.
EXTRACTOR_VERSION = "llm-v1"
PROMPT_VERSION = "p1"

# Sentiment vocabulary and severity bounds (mirrors chm/aspects.py).
SENTIMENTS = ("positive", "neutral", "negative")
SEVERITY_MIN = 1
SEVERITY_MAX = 5

# Acceptance criteria from the project plan.
TARGET_F1 = 0.75               # aspect-level sentiment F1 on the gold set
TARGET_SCHEMA_VALIDITY = 0.98  # share of raw model outputs that parse & validate
TARGET_COST_PER_REVIEW = 0.01  # CNY
TARGET_5K_MINUTES = 30          # end-to-end processing time for 5,000 reviews
GOLD_SET_TARGET = (100, 150)    # plan asks for 100–150 annotated reviews

# --------------------------------------------------------------------------
# Aspect taxonomy
# --------------------------------------------------------------------------
# Single source of truth: the taxonomy is owned by the data-engineering
# workstream and seeded into the `aspects` table. We mirror the keys here so
# the prompt and the schema can be validated offline, and `llmx.sync` asserts
# the two never drift apart.
ASPECT_TAXONOMY: list[dict] = [
    {"key": "Efficacy", "label_zh": "疗效", "category": "product", "actionable": True},
    {"key": "Quality", "label_zh": "品质", "category": "product", "actionable": True},
    {"key": "Taste", "label_zh": "口感气味", "category": "product", "actionable": True},
    {"key": "Packaging", "label_zh": "包装", "category": "fulfillment", "actionable": True},
    {"key": "Logistics", "label_zh": "物流", "category": "fulfillment", "actionable": True},
    {"key": "Freshness", "label_zh": "日期新鲜", "category": "product", "actionable": True},
    {"key": "Price", "label_zh": "价格", "category": "product", "actionable": False},
    {"key": "Authenticity", "label_zh": "正品真伪", "category": "product", "actionable": True},
    {"key": "Service", "label_zh": "服务", "category": "service", "actionable": True},
    {"key": "SideEffect", "label_zh": "副作用", "category": "product", "actionable": True},
    {"key": "Description", "label_zh": "描述相符", "category": "product", "actionable": True},
    {"key": "Usage", "label_zh": "用法用量", "category": "service", "actionable": True},
]

ASPECT_KEYS = tuple(a["key"] for a in ASPECT_TAXONOMY)
ACTIONABLE_ASPECTS = frozenset(
    a["key"] for a in ASPECT_TAXONOMY if a["actionable"]
)

# --------------------------------------------------------------------------
# Model registry
# --------------------------------------------------------------------------
# `base_url` + `model` are what actually get sent to the provider. Every
# entry is an OpenAI-compatible chat-completions endpoint, which covers the
# Chinese providers the group is most likely to use plus the reference models
# for the A/B comparison.
#
# `pricing` is CNY per 1,000 tokens and is only an estimate for the metrics
# panel — refresh it from the provider's billing page before the final report.
MODEL_REGISTRY: dict[str, dict] = {
    "deepseek-chat": {
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "supports_json_schema": False,
        "context_window": 64000,
        "pricing": {"prompt": 0.002, "completion": 0.008},
    },
    # DeepSeek's current flagship model (DeepSeek-V4.1-Flash-1017). The
    # registry key doubles as the wire model name, because `complete()` sends
    # `self.model` verbatim unless a `wire_model` override is supplied.
    #
    # Two provider quirks are encoded here rather than in the prompt code:
    #
    # * `supports_json_schema` must stay False. DeepSeek offers JSON Output
    #   (`response_format={"type": "json_object"}`) but not strict
    #   `json_schema`; claiming otherwise makes the extractor send a
    #   parameter the API rejects with a non-retryable 400.
    # * Thinking mode is on by default with effort "high". It burns output
    #   tokens that the JSON body then needs, and it makes `temperature` a
    #   no-op. `disable_thinking` asks the provider to send the documented
    #   `"thinking": {"type": "disabled"}` toggle.
    "deepseek-flash": {
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-flash",
        "supports_json_schema": False,
        "disable_thinking": True,
        "context_window": 1000000,
        # DeepSeek Flash, CNY per 1,000 tokens, converted from the USD list
        # published at api-docs.deepseek.com/quick_start/pricing (USD/CNY
        # ~6.67). Peak hours are UTC 01:00-04:00 and 06:00-10:00; the peak
        # rate is used here so a cost estimate never understates the bill.
        "pricing": {"prompt": 0.002, "completion": 0.008},
    },
    "qwen-plus": {
        "provider": "dashscope",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
        "supports_json_schema": False,
        "context_window": 131072,
        "pricing": {"prompt": 0.0008, "completion": 0.002},
    },
    "hunyuan-standard": {
        "provider": "hunyuan",
        "base_url": "https://api.hunyuan.cloud.tencent.com/v1",
        "model": "hunyuan-standard",
        "supports_json_schema": False,
        "context_window": 32000,
        "pricing": {"prompt": 0.0003, "completion": 0.001},
    },
    "gpt-4o-mini": {
        "provider": "openai",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "supports_json_schema": True,
        "context_window": 128000,
        "pricing": {"prompt": 0.0011, "completion": 0.0043},
    },
    "local-sim": {
        "provider": "local",
        "base_url": "",
        "model": "local-sim",
        "supports_json_schema": True,
        "context_window": 32000,
        # No billable tokens; the simulator reports synthetic usage so the
        # accounting path is exercised end to end.
        "pricing": {"prompt": 0.0, "completion": 0.0},
    },
}

DEFAULT_MODEL = os.environ.get("LLMX_MODEL", "local-sim")
PROMPT_STYLES = ("zero-shot", "few-shot")

# Environment variable holding the API key for the selected provider.
API_KEY_ENV = {
    "deepseek": "DEEPSEEK_API_KEY",
    "dashscope": "DASHSCOPE_API_KEY",
    "hunyuan": "HUNYUAN_API_KEY",
    "openai": "OPENAI_API_KEY",
    "local": "",
}

# --------------------------------------------------------------------------
# Runtime tuning
# --------------------------------------------------------------------------
# Reviews per LLM request. The prompt is large (system + few-shot), so
# amortising it over several reviews is what keeps cost per review under the
# ¥0.01 target.
DEFAULT_BATCH_SIZE = int(os.environ.get("LLMX_BATCH_SIZE", 10))
DEFAULT_CONCURRENCY = int(os.environ.get("LLMX_CONCURRENCY", 8))
DEFAULT_MAX_RETRIES = int(os.environ.get("LLMX_MAX_RETRIES", 3))
DEFAULT_TIMEOUT = float(os.environ.get("LLMX_TIMEOUT", 60))
DEFAULT_TEMPERATURE = float(os.environ.get("LLMX_TEMPERATURE", 0.0))
DEFAULT_MAX_TOKENS = int(os.environ.get("LLMX_MAX_TOKENS", 2048))

# Fraction of simulated malformed outputs, so the repair / retry path and the
# schema-validity metric are exercised rather than assumed.
SIM_MALFORMED_RATE = float(os.environ.get("LLMX_SIM_MALFORMED_RATE", 0.02))


def load_pricing() -> dict:
    """Read the on-disk pricing override table, if present."""
    if not PRICING_PATH.exists():
        return {}
    try:
        with open(PRICING_PATH, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (json.JSONDecodeError, OSError):
        return {}


def resolve_model(name: str) -> dict:
    """Return the registry entry for ``name`` merged with pricing overrides."""
    key = (name or DEFAULT_MODEL).strip()
    if key not in MODEL_REGISTRY:
        raise KeyError(
            f"unknown model {key!r}; known: {', '.join(sorted(MODEL_REGISTRY))}"
        )
    entry = dict(MODEL_REGISTRY[key])
    entry["name"] = key
    overrides = load_pricing().get(key)
    if overrides:
        merged = dict(entry.get("pricing", {}))
        merged.update(overrides)
        entry["pricing"] = merged
    return entry


def api_key_for(entry: dict) -> str:
    """Look up the API key for a model entry from the environment."""
    var = API_KEY_ENV.get(entry.get("provider", ""), "")
    if not var:
        return ""
    return os.environ.get(var, "").strip()


def ensure_dirs() -> None:
    for path in (DATA_DIR, GOLD_DIR, REPORT_DIR, CACHE_DIR):
        path.mkdir(parents=True, exist_ok=True)
