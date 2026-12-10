"""Import a completed round-1 annotation sheet into the gold set.

The round-1 worksheet (``data/gold/manual_annotation_round1.csv``) is a
*wide* table: one row per review, with the five annotation fields as
separate columns. A review can mention several aspects, so the values
inside a cell are separated by ``|``:

    aspects     Logistics|Taste
    sentiment   negative|positive
    severity    4|1
    actionable  true|false
    evidence    物流太慢了，等了九天|味道好闻

The n-th value of every column belongs to the n-th mention.

This script converts that into the *long* form the rest of the pipeline
already speaks, and validates it strictly. A row that fails validation is
reported and the script refuses to write anything — a gold set with one
bad evidence span silently distorts every F1 number computed against it.

**One annotator labels the sheet.** There is no second annotator and no
inter-annotator agreement step: the ``annotator`` column records who did
the labelling, and that is the full provenance of a row.

Outputs (both are new files; ``gold_set.jsonl`` is never touched):

``data/gold/manual_round1_mentions.csv``
    the same sheet in the ``mentions`` format that
    ``python -m llmx.cli gold import`` already consumes;

``data/gold/gold_set_round1.jsonl``
    a standalone gold set for just these reviews, with the original
    rating and sentiment re-joined from the sample (they are deliberately
    absent from the worksheet so they cannot bias the annotator).

Usage::

    python tools/import_manual_round1.py              # validate + convert
    python tools/import_manual_round1.py --check      # validate only
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from llmx import goldset  # noqa: E402
from llmx.config import (  # noqa: E402
    ACTIONABLE_ASPECTS,
    ASPECT_KEYS,
    GOLD_DIR,
    SENTIMENTS,
)

SHEET = GOLD_DIR / "manual_annotation_round1.csv"
MENTIONS_CSV = GOLD_DIR / "manual_round1_mentions.csv"
ROUND1_JSONL = GOLD_DIR / "gold_set_round1.jsonl"
SAMPLE = GOLD_DIR / "sample.jsonl"

MAX_EVIDENCE_LEN = 60

# The annotation columns of the wide sheet, in the order they describe a
# mention. This is the single place the mapping is defined.
ANNOTATION_FIELDS = ("aspects", "sentiment", "severity", "actionable", "evidence")


def split_cell(value: str) -> list[str]:
    """Split one cell into its mention values.

    ``|`` is the separator. A newline is accepted as well, because
    pasting several lines into an Excel cell is a natural thing to do.
    """
    if not value:
        return []
    parts: list[str] = []
    for chunk in value.replace("\r\n", "\n").split("\n"):
        for piece in chunk.split("|"):
            piece = piece.strip()
            if piece:
                parts.append(piece)
    return parts


def parse_bool(value: str) -> bool | None:
    text = value.strip().lower()
    if text in ("true", "yes", "y", "1", "是"):
        return True
    if text in ("false", "no", "n", "0", "否"):
        return False
    return None


def validate_row(record: dict, review_text: str) -> tuple[list[dict], list[str]]:
    """Turn one sheet row into mentions, collecting every problem found."""
    problems: list[str] = []
    mentions: list[dict] = []

    columns = {name: split_cell(record.get(name, "")) for name in ANNOTATION_FIELDS}
    counts = {name: len(values) for name, values in columns.items()}

    if not any(counts.values()):
        # Nothing filled in: not annotated yet.
        return [], problems

    # The five columns must describe the same number of mentions.
    distinct = set(counts.values())
    if len(distinct) > 1:
        detail = ", ".join(f"{name}={counts[name]}" for name in ANNOTATION_FIELDS)
        problems.append(f"column counts differ ({detail}) - they must line up")
        return [], problems

    seen_aspects: set[str] = set()
    for index in range(next(iter(distinct))):
        aspect = columns["aspects"][index]
        sentiment = columns["sentiment"][index]
        severity_text = columns["severity"][index]
        actionable_text = columns["actionable"][index]
        evidence = columns["evidence"][index]

        if aspect not in ASPECT_KEYS:
            problems.append(f"mention {index + 1}: unknown aspect {aspect!r}")
            continue
        if sentiment not in SENTIMENTS:
            problems.append(
                f"mention {index + 1}: sentiment {sentiment!r} must be one of "
                f"{', '.join(SENTIMENTS)}"
            )
            continue
        if not severity_text.isdigit() or not 1 <= int(severity_text) <= 5:
            problems.append(
                f"mention {index + 1}: severity {severity_text!r} must be 1-5"
            )
            continue
        actionable = parse_bool(actionable_text)
        if actionable is None:
            problems.append(
                f"mention {index + 1}: actionable {actionable_text!r} must be true/false"
            )
            continue
        if not evidence:
            problems.append(f"mention {index + 1}: evidence is empty")
            continue
        if evidence not in review_text:
            problems.append(
                f"mention {index + 1}: evidence is not a verbatim span of the "
                f"review -> {evidence!r}"
            )
            continue
        if len(evidence) > MAX_EVIDENCE_LEN:
            problems.append(
                f"mention {index + 1}: evidence is {len(evidence)} characters, "
                f"the limit is {MAX_EVIDENCE_LEN}"
            )
            continue
        if aspect in seen_aspects:
            problems.append(f"mention {index + 1}: duplicate aspect {aspect!r}")
            continue
        if actionable and aspect not in ACTIONABLE_ASPECTS:
            problems.append(
                f"mention {index + 1}: {aspect} must not be actionable"
            )
            continue
        seen_aspects.add(aspect)
        mentions.append(
            {
                "aspect": aspect,
                "sentiment": sentiment,
                "severity": int(severity_text),
                "evidence": evidence,
                "actionable": actionable,
            }
        )

    return mentions, problems


def load_sample() -> dict[int, dict]:
    """The original sample, keyed by review id."""
    if not SAMPLE.exists():
        return {}
    rows: dict[int, dict] = {}
    with open(SAMPLE, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                record = json.loads(line)
                rows[record["id"]] = record
    return rows


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sheet", default=str(SHEET))
    parser.add_argument("--check", action="store_true", help="validate only, write nothing")
    args = parser.parse_args(argv)

    sheet_path = Path(args.sheet)
    if not sheet_path.exists():
        print(f"missing {sheet_path}")
        print("run: python tools/make_round1_sheet.py")
        return 1

    sample = load_sample()

    with open(sheet_path, "r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))

    all_problems: list[str] = []
    converted: list[dict] = []
    mentions_rows: list[dict] = []
    annotated = 0

    for line_no, record in enumerate(rows, start=2):
        try:
            review_id = int(record.get("review_id", ""))
        except ValueError:
            all_problems.append(f"line {line_no}: bad review_id")
            continue

        review_text = record.get("review_text", "")
        original = sample.get(review_id)
        if original is None:
            all_problems.append(f"line {line_no}: review {review_id} is not in the sample")
            continue
        if original["text"] != review_text:
            all_problems.append(
                f"line {line_no}: the review text was edited - it must stay verbatim"
            )
            continue

        annotator = (record.get("annotator") or "").strip()
        notes = (record.get("notes") or "").strip()
        has_annotation = any(
            split_cell(record.get(name, "")) for name in ANNOTATION_FIELDS
        )

        if not annotator and not has_annotation:
            # Not started yet: no name, no labels. Keep the row in the
            # mentions CSV so the file mirrors the sheet, but do not count
            # it as annotated.
            mentions_rows.append(
                {
                    "review_id": review_id,
                    "rating": original["rating"],
                    "review_text": review_text,
                    "mentions": "",
                    "annotator": "",
                    "notes": notes,
                }
            )
            continue

        if not annotator:
            all_problems.append(
                f"line {line_no} (review {review_id}): annotator is empty - "
                f"fill in your name so the label is attributable"
            )

        mentions, problems = validate_row(record, review_text)
        for problem in problems:
            all_problems.append(f"line {line_no} (review {review_id}): {problem}")

        if problems:
            # A row with a validation problem must not be imported.
            continue

        # An annotator who signed the row but marked no aspect has decided
        # the review mentions nothing actionable (e.g. pure praise). That is
        # a real label, and it must reach the gold set as an empty mention
        # list — otherwise the extractor gets credit for saying nothing.
        annotated += 1
        mentions_rows.append(
            {
                "review_id": review_id,
                "rating": original["rating"],
                "review_text": review_text,
                "mentions": "\n".join(
                    "|".join(
                        [
                            m["aspect"],
                            m["sentiment"],
                            str(m["severity"]),
                            "true" if m["actionable"] else "false",
                            m["evidence"],
                        ]
                    )
                    for m in mentions
                ),
                "annotator": annotator,
                "notes": notes,
            }
        )
        converted.append(
            {
                "review_id": review_id,
                "review_text": review_text,
                "rating": original["rating"],
                "sentiment": original["sentiment"],
                "annotator": annotator,
                "label_source": "human-annotated (round 1, single annotator)",
                "mentions": mentions,
            }
        )

    print(f"rows in sheet        : {len(rows)}")
    print(f"rows with labels     : {annotated}")
    print(f"rows still blank     : {len(rows) - annotated}")
    print(f"mentions collected   : {sum(len(r['mentions']) for r in converted)}")
    print()

    if all_problems:
        print(f"VALIDATION PROBLEMS ({len(all_problems)}):")
        for problem in all_problems[:40]:
            print("  !", problem)
        if len(all_problems) > 40:
            print(f"  ... and {len(all_problems) - 40} more")
        print()
        print("Nothing was written. Fix the sheet and run again.")
        return 1

    if annotated == 0:
        print("No rows are annotated yet - fill in the sheet first.")
        return 0

    if args.check:
        print("--check: everything validates. Nothing was written.")
        return 0

    # Write the mentions-format CSV that `gold import` already understands.
    MENTIONS_CSV.parent.mkdir(parents=True, exist_ok=True)
    with open(MENTIONS_CSV, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(
            ["review_id", "rating", "review_text", "mentions", "annotator", "notes"]
        )
        for row in mentions_rows:
            writer.writerow(
                [
                    row["review_id"],
                    row["rating"],
                    row["review_text"],
                    row["mentions"],
                    row["annotator"],
                    row["notes"],
                ]
            )
    print(f"wrote -> {MENTIONS_CSV}")

    # Write the standalone round-1 gold set.
    with open(ROUND1_JSONL, "w", encoding="utf-8") as fh:
        for row in converted:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"wrote -> {ROUND1_JSONL}")
    print()
    print("Next steps:")
    print("  # evaluate the round-1 set on its own (does not touch gold_set.jsonl)")
    print("  python tools/evaluate_round1.py --run <run_id>")
    print()
    print("  # optionally merge into the main gold set")
    print(f"  # (this DOES rewrite gold_set.jsonl - back it up first)")
    print(f"  # python -m llmx.cli gold import {MENTIONS_CSV} --annotator <your name>")
    return 0


if __name__ == "__main__":
    sys.exit(main())
