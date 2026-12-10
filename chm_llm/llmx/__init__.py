"""LLM extraction layer for the CHM review insight system.

Owner: LLM Engineering (叶晶菁).

Public surface:

``schema``    the fixed output schema, its validation and its repair path
``prompts``   system prompt, taxonomy briefing and the few-shot bank
``providers`` provider abstraction (OpenAI-compatible + offline simulator)
``extract``   the batch extraction pipeline and its storage
``goldset``   gold set sampling, annotation workflow, annotator agreement
``evaluate``  aspect-level sentiment F1, schema validity, latency and cost
``report``    metrics report rendering
"""

from __future__ import annotations

__version__ = "1.0.0"

__all__ = [
    "config",
    "schema",
    "prompts",
    "providers",
    "extract",
    "goldset",
    "evaluate",
    "report",
]
