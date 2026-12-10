"""Gold set construction and single-annotator annotation workflow.

The project plan requires a manually annotated gold set of 100–150 reviews.
A single annotator labels them, following ``data/gold/ANNOTATION_GUIDE.md``.

This module provides the machinery for that:

* :func:`sample_reviews` draws a stratified sample from the warehouse. The
  stratification matters: the raw dataset is 75% five-star, so a uniform
  random sample would be mostly praise and would make an F1 number on
  negatives meaningless.
* :func:`export_template` writes a CSV the annotator fills in.
* :func:`import_annotations` reads a completed CSV back and validates it.
* :func:`annotate_with_rules` produces a machine pre-annotation, so the
  annotator starts from a draft instead of from an empty screen. It is written
  with ``annotator = "rule-baseline"`` and ``label_source`` marking it as a
  machine draft, so the F1 numbers in the report stay honest about which
  labels are human-authored and which are machine drafts.
"""

from __future__ import annotations

import csv
import json
import random
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Iterable, Sequence

from .config import ACTIONABLE_ASPECTS, GOLD_DIR, GOLD_SET_TARGET, SENTIMENTS

# Official evaluation gold set: 120 reviews / 208 human-authored mentions.
# Every read / evaluation entry point defaults to this file. Do not overwrite
# it from the annotation workflow — see LEGACY_GOLD_FILE below.
GOLD_FILE = GOLD_DIR / "gold_set_round1.jsonl"

# Legacy hand-authored set: 120 reviews / 238 mentions (annotator
# ``yjj-hand-annotated``). Retained for backward compatibility and as the
# target of the ``gold`` write workflow; it is NOT the official benchmark.
LEGACY_GOLD_FILE = GOLD_DIR / "gold_set.jsonl"

TEMPLATE_CSV = GOLD_DIR / "annotation_template.csv"

# The annotator name used for machine pre-annotation. Rows with this
# annotator are drafts, not human labels.
RULE_ANNOTATOR = "rule-baseline"

# Fields of one gold row.
GOLD_FIELDS = (
    "review_id",
    "review_text",
    "rating",
    "sentiment",
    "annotator",
    "label_source",
    "mentions",
)


# --------------------------------------------------------------------------
# Sampling
# --------------------------------------------------------------------------
def sample_reviews(
    conn: sqlite3.Connection,
    total: int = 120,
    seed: int = 20240,
    min_length: int = 12,
    max_length: int = 220,
) -> list[dict]:
    """Draw a stratified sample of reviews for annotation.

    Strata: negative (1–2 star) and neutral (3 star) reviews are
    over-sampled relative to their natural frequency, because those are
    where aspect-level errors actually cost the operations team money. A
    uniform sample would be ~90% five-star praise and would flatter any
    extractor.
    """
    random.seed(seed)
    buckets: dict[str, list[dict]] = {"negative": [], "neutral": [], "positive": []}
    rows = conn.execute(
        "SELECT id, product_id, review_date, rating, sentiment, review_text "
        "FROM reviews WHERE is_informative = 1 AND length(review_text) BETWEEN ? AND ?",
        (min_length, max_length),
    ).fetchall()

    for row in rows:
        sentiment = row["sentiment"]
        if sentiment not in buckets:
            continue
        buckets[sentiment].append(
            {
                "id": row["id"],
                "product_id": row["product_id"],
                "review_date": row["review_date"],
                "rating": row["rating"],
                "sentiment": sentiment,
                "text": row["review_text"],
            }
        )

    # Target mix: half negative/neutral (the interesting half), half positive.
    quotas = {
        "negative": int(total * 0.35),
        "neutral": int(total * 0.25),
        "positive": total - int(total * 0.35) - int(total * 0.25),
    }
    sampled: list[dict] = []
    for bucket, quota in quotas.items():
        pool = buckets[bucket]
        if not pool:
            continue
        take = min(quota, len(pool))
        sampled.extend(random.sample(pool, take))

    # Top up from anywhere if a bucket was too small.
    if len(sampled) < total:
        chosen = {row["id"] for row in sampled}
        remainder = [row for row in rows if row["id"] not in chosen]
        random.shuffle(remainder)
        sampled.extend(remainder[: total - len(sampled)])

    sampled.sort(key=lambda row: row["id"])
    return sampled


# --------------------------------------------------------------------------
# Rule pre-annotation
# --------------------------------------------------------------------------
def _rule_mentions(text: str, rating: int, sentiment: str) -> list[dict]:
    """Run the rule baseline via the shared bridge."""
    from . import rules

    return rules.rule_mentions(text, rating, sentiment)


def annotate_with_rules(rows: Sequence[dict]) -> list[dict]:
    """Produce a machine pre-annotation for each sampled review."""
    annotated: list[dict] = []
    for row in rows:
        mentions = _rule_mentions(row["text"], row["rating"], row["sentiment"])
        annotated.append(
            {
                "review_id": row["id"],
                "review_text": row["text"],
                "rating": row["rating"],
                "sentiment": row["sentiment"],
                "annotator": RULE_ANNOTATOR,
                "label_source": "rule pre-annotation (machine draft)",
                "mentions": mentions,
            }
        )
    return annotated


# --------------------------------------------------------------------------
# Persistence
# --------------------------------------------------------------------------
def write_gold(rows: Iterable[dict], path: Path = LEGACY_GOLD_FILE) -> int:
    """Write a gold JSONL file.

    Defaults to ``LEGACY_GOLD_FILE``, never ``GOLD_FILE``: the annotation
    workflow must not be able to overwrite the official Round-1 evaluation
    gold set by accident. Pass ``path=GOLD_FILE`` explicitly only when you
    intentionally rebuild the official set.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with open(path, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            count += 1
    return count


def read_gold(path: Path = GOLD_FILE) -> list[dict]:
    """Read a gold JSONL file; defaults to the official Round-1 set."""
    if not path.exists():
        return []
    rows: list[dict] = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            rows.append(json.loads(line))
    return rows


def export_template(rows: Sequence[dict], path: Path = TEMPLATE_CSV) -> int:
    """Write the annotation worksheet (CSV, one row per review).

    A single annotator fills it in; the ``annotator`` column records who.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(
            [
                "review_id",
                "rating",
                "review_text",
                "mentions",
                "annotator",
                "notes",
            ]
        )
        for row in rows:
            writer.writerow(
                [
                    row["review_id"],
                    row["rating"],
                    row["review_text"],
                    "",  # annotator fills this: aspect|sentiment|severity|actionable|evidence
                    "",
                    "",
                ]
            )
    return len(rows)


def parse_annotation_cell(cell: str) -> list[dict]:
    """Parse the annotator's ``mentions`` cell.

    Format: one mention per line, fields separated by ``|``::

        Logistics|negative|4|true|物流太慢了，等了九天
    """
    mentions: list[dict] = []
    for line in (cell or "").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = [part.strip() for part in line.split("|")]
        if len(parts) < 4:
            continue
        aspect, sentiment, severity, actionable = parts[:4]
        evidence = parts[4] if len(parts) > 4 else ""
        mentions.append(
            {
                "aspect": aspect,
                "sentiment": sentiment,
                "severity": int(severity) if severity.isdigit() else 1,
                "evidence": evidence,
                "actionable": str(actionable).strip().lower() in ("true", "1", "yes", "是"),
            }
        )
    return mentions


def import_annotations(
    rows: Sequence[dict],
    csv_path: Path,
    annotator: str,
) -> tuple[list[dict], list[str]]:
    """Merge a completed worksheet into the gold rows.

    Returns ``(gold_rows, problems)``.
    """
    problems: list[str] = []
    by_id = {row["review_id"]: dict(row) for row in rows}
    if not csv_path.exists():
        return [], [f"annotation file not found: {csv_path}"]

    with open(csv_path, "r", encoding="utf-8", newline="") as fh:
        for line_no, record in enumerate(csv.DictReader(fh), start=2):
            try:
                review_id = int(record.get("review_id", ""))
            except ValueError:
                problems.append(f"line {line_no}: bad review_id")
                continue
            target = by_id.get(review_id)
            if target is None:
                problems.append(f"line {line_no}: review {review_id} not in the sample")
                continue
            mentions = parse_annotation_cell(record.get("mentions", ""))
            for mention in mentions:
                if mention["aspect"] not in {
                    "Efficacy", "Quality", "Taste", "Packaging", "Logistics",
                    "Freshness", "Price", "Authenticity", "Service",
                    "SideEffect", "Description", "Usage",
                }:
                    problems.append(
                        f"line {line_no}: unknown aspect {mention['aspect']!r}"
                    )
                if mention["sentiment"] not in SENTIMENTS:
                    problems.append(
                        f"line {line_no}: bad sentiment {mention['sentiment']!r}"
                    )
                if mention["aspect"] not in ACTIONABLE_ASPECTS and mention["actionable"]:
                    problems.append(
                        f"line {line_no}: {mention['aspect']} must not be actionable"
                    )
            target["mentions"] = mentions
            target["annotator"] = record.get("annotator") or annotator
            # A human filled this row in, so it is now a human label rather
            # than a machine draft.
            target["label_source"] = "human-annotated"
            # Drop the retired second-annotator flag if the row still has it.
            target.pop("verified", None)
            note = (record.get("notes") or "").strip()
            if note:
                target["notes"] = note

    return list(by_id.values()), problems


# --------------------------------------------------------------------------
# Coverage
# --------------------------------------------------------------------------
def coverage_report(rows: Sequence[dict]) -> dict:
    """Summarise how much of the gold set is human-annotated.

    ``human_annotated`` counts rows whose labels were written by a person.
    Machine drafts (the rule pre-annotation) are counted separately so the
    report never presents a machine label as if a human had confirmed it.
    """
    human = [row for row in rows if is_human_annotated(row)]
    annotators = Counter(row.get("annotator", "unknown") for row in rows)
    mentions_total = sum(len(row.get("mentions", [])) for row in rows)
    return {
        "reviews_total": len(rows),
        "human_annotated": len(human),
        "machine_drafted": len(rows) - len(human),
        "human_annotated_rate": round(len(human) / len(rows), 3) if rows else 0.0,
        "mentions_total": mentions_total,
        "annotators": dict(annotators),
        "target_range": list(GOLD_SET_TARGET),
    }


def is_human_annotated(row: dict) -> bool:
    """Whether one gold row carries a human-written label.

    A row is human-annotated when it names a real annotator. The rule
    pre-annotation writes the reserved name ``rule-baseline``, and a row with
    no annotator at all has not been labelled by anyone.
    """
    annotator = (row.get("annotator") or "").strip()
    if not annotator:
        return False
    return annotator != RULE_ANNOTATOR
