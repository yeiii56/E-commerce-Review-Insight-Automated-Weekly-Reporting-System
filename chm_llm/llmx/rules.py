"""Bridge to the rule-based baseline owned by the data-engineering workstream.

Two things need the rule extractor:

* the gold-set pre-annotation (a draft for the human annotators to correct);
* the offline provider simulator (a deterministic stand-in for a real model).

It lives in the sibling workstream and is imported as a package, because
``chm/aspects.py`` uses relative imports and cannot be loaded standalone
via ``importlib.util.spec_from_file_location``.

If the sibling package is absent the extractor degrades to a no-op, so the
LLM module stays importable on its own.
"""

from __future__ import annotations

import importlib
import sys
import threading
from pathlib import Path
from typing import Callable

_rule_fn: Callable[[str, int, str], list[dict]] | None = None
_loaded = False
# The extraction pipeline runs batches on a thread pool, so the lazy import
# must be guarded: without the lock a worker thread can observe
# ``_loaded == True`` while ``_rule_fn`` is still None and silently get an
# empty extractor for its whole batch.
_load_lock = threading.Lock()


def _sibling_package_dir() -> Path | None:
    """Locate the directory that contains the ``chm`` package."""
    root = Path(__file__).resolve().parents[2]        # .../chmproject
    candidate = root / "chm_sentiment" / "chm_sentiment"
    if (candidate / "chm" / "__init__.py").exists():
        return candidate
    # Fall back to a direct sibling, in case the folder is renamed.
    for sibling in root.glob("*/chm/__init__.py"):
        return sibling.parent.parent
    return None


def _load() -> Callable[[str, int, str], list[dict]] | None:
    global _rule_fn, _loaded
    if _loaded:
        return _rule_fn
    with _load_lock:
        # Re-check under the lock: another thread may have won the race.
        if _loaded:
            return _rule_fn
        package_dir = _sibling_package_dir()
        if package_dir is None:
            _loaded = True
            return None
        path = str(package_dir)
        if path not in sys.path:
            sys.path.insert(0, path)
        try:
            module = importlib.import_module("chm.aspects")
        except Exception:
            _loaded = True
            return None

        def extract(text: str, rating: int, sentiment: str) -> list[dict]:
            mentions = module.extract_mentions(text, int(rating), sentiment)
            return [mention.to_dict() for mention in mentions]

        _rule_fn = extract
        _loaded = True
        return _rule_fn


def rule_mentions(text: str, rating: int, sentiment: str) -> list[dict]:
    """Mentions from the rule baseline, in the fixed schema shape.

    The rule extractor's ``to_dict`` capitalises the sentiment
    (``"Negative"``); the LLM schema uses lowercase, so it is normalised
    here. Returns ``[]`` when the sibling package is unavailable.
    """
    extract = _load()
    if extract is None:
        return []
    try:
        mentions = extract(text, rating, sentiment)
    except Exception:
        return []
    normalised: list[dict] = []
    for mention in mentions:
        sentiment_value = str(mention.get("sentiment", "neutral")).lower()
        normalised.append(
            {
                "aspect": mention.get("aspect"),
                "sentiment": sentiment_value,
                "severity": int(mention.get("severity", 1)),
                "evidence": mention.get("evidence", ""),
                "actionable": bool(mention.get("actionable", False)),
            }
        )
    return normalised


def available() -> bool:
    """True when the rule baseline could be loaded."""
    return _load() is not None
