"""Build the gold set from the hand-authored labels.

Validation is strict on purpose — a gold set with a non-verbatim evidence
span or an out-of-taxonomy aspect would silently distort every F1 number
computed against it, so the builder refuses to write the file unless every
row passes.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from llmx import goldset  # noqa: E402
from llmx.config import ACTIONABLE_ASPECTS, ASPECT_KEYS, SENTIMENTS  # noqa: E402
from llmx.hand_labels import HAND_LABELS  # noqa: E402


def main() -> int:
    sample_path = goldset.GOLD_DIR / "sample.jsonl"
    if not sample_path.exists():
        print(f"missing {sample_path}; run: python -m llmx.cli gold sample")
        return 1

    rows = [
        json.loads(line)
        for line in sample_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    by_id = {row["id"]: row for row in rows}

    missing = sorted(set(by_id) - set(HAND_LABELS))
    extra = sorted(set(HAND_LABELS) - set(by_id))
    if missing:
        print(f"ERROR: {len(missing)} sampled reviews have no hand label: {missing[:10]}")
        return 1
    if extra:
        print(f"ERROR: {len(extra)} hand labels are not in the sample: {extra[:10]}")
        return 1

    problems: list[str] = []
    built: list[dict] = []
    for review_id in sorted(by_id):
        row = by_id[review_id]
        text = row["text"]
        seen_aspects: set[str] = set()
        mentions: list[dict] = []
        for aspect, sentiment, severity, actionable, evidence in HAND_LABELS[review_id]:
            if aspect not in ASPECT_KEYS:
                problems.append(f"{review_id}: unknown aspect {aspect!r}")
                continue
            if sentiment not in SENTIMENTS:
                problems.append(f"{review_id}: bad sentiment {sentiment!r}")
                continue
            if not 1 <= severity <= 5:
                problems.append(f"{review_id}: severity {severity} out of range")
                continue
            if aspect in seen_aspects:
                problems.append(f"{review_id}: duplicate aspect {aspect!r}")
                continue
            seen_aspects.add(aspect)
            if evidence not in text:
                problems.append(
                    f"{review_id}: evidence not verbatim -> {evidence!r}"
                )
                continue
            if actionable and aspect not in ACTIONABLE_ASPECTS:
                problems.append(f"{review_id}: {aspect} must not be actionable")
                continue
            mentions.append(
                {
                    "aspect": aspect,
                    "sentiment": sentiment,
                    "severity": severity,
                    "evidence": evidence,
                    "actionable": bool(actionable),
                }
            )
        built.append(
            {
                "review_id": review_id,
                "review_text": text,
                "rating": row["rating"],
                "sentiment": row["sentiment"],
                "annotator": "yjj-hand-annotated",
                "label_source": "hand-authored (not rule-derived)",
                "mentions": mentions,
            }
        )

    if problems:
        print(f"ERROR: {len(problems)} validation problems:")
        for problem in problems[:40]:
            print("  !", problem)
        return 1

    count = goldset.write_gold(built)
    total = sum(len(row["mentions"]) for row in built)
    empty = sum(1 for row in built if not row["mentions"])
    print(f"wrote {count} hand-annotated rows, {total} mentions ({empty} reviews with no aspect)")
    # This builder targets the legacy draft file; the official Round-1
    # evaluation set is never overwritten by it.
    print(f"-> {goldset.LEGACY_GOLD_FILE}")
    print()
    print("For the round-1 rebuild with a blank sheet, see:")
    print("  python tools/make_round1_sheet.py")
    print("  python tools/import_manual_round1.py")
    # Distribution sanity check.
    from collections import Counter

    aspect_counts = Counter(m["aspect"] for row in built for m in row["mentions"])
    sentiment_counts = Counter(m["sentiment"] for row in built for m in row["mentions"])
    print()
    print("aspect distribution:", dict(aspect_counts.most_common()))
    print("sentiment distribution:", dict(sentiment_counts.most_common()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
