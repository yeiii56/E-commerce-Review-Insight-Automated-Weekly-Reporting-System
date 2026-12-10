"""Generate the round-1 manual annotation worksheet.

Takes the first N records of ``data/gold/sample.jsonl`` and writes a blank
worksheet for a human annotator.

Three deliberate choices, all aimed at making the labels *trustworthy*:

**The original rating and sentiment are not shown.** An annotator who can see
"5 stars / positive" will anchor on it, and the whole point of the gold set
is to measure what a model infers from the text alone. The fields stay in
``sample.jsonl`` and are re-joined at conversion time.

**No pre-filled labels.** The worksheet starts completely empty. A
machine pre-annotation would be tempting, but it would bias the annotator
towards agreeing with the model, and the resulting F1 would measure
self-agreement instead of accuracy.

**One annotator fills it in.** The ``annotator`` column records who did the
labelling, which is the complete provenance of a row. There is no second
annotator and no agreement step.

The review text is copied verbatim, including HTML entities such as
``&ldquo;``, because ``evidence`` must be a verbatim substring of it.

The file is written as UTF-8 with a BOM so that Excel on Windows shows the
Chinese text correctly instead of mojibake.
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from llmx import goldset  # noqa: E402

# The columns an annotator fills in.
ANNOTATION_COLUMNS = (
    "aspects",
    "sentiment",
    "severity",
    "actionable",
    "evidence",
    "annotator",
    "notes",
)

# The columns copied from the sample, unchanged.
CONTEXT_COLUMNS = ("review_id", "product_id", "review_text")

OUTPUT = goldset.GOLD_DIR / "manual_annotation_round1.csv"


def build_rows(sample_path: Path, limit: int) -> list[dict]:
    """Read the first ``limit`` records of the sample, in file order."""
    rows: list[dict] = []
    with open(sample_path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            rows.append(json.loads(line))
            if len(rows) >= limit:
                break
    return rows


def write_sheet(rows: list[dict], path: Path) -> int:
    """Write the blank worksheet."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(list(CONTEXT_COLUMNS) + list(ANNOTATION_COLUMNS))
        for row in rows:
            writer.writerow(
                [
                    row["id"],
                    row["product_id"],
                    row["text"],
                    "",  # aspects
                    "",  # sentiment
                    "",  # severity
                    "",  # actionable
                    "",  # evidence
                    "",  # annotator
                    "",  # notes
                ]
            )
    return len(rows)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    limit = 20
    out = OUTPUT
    force = False
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--limit":
            limit = int(argv[index + 1])
            index += 2
        elif arg == "--out":
            out = Path(argv[index + 1])
            index += 2
        elif arg == "--force":
            force = True
            index += 1
        else:
            print(f"unknown argument: {arg}")
            return 2

    sample_path = goldset.GOLD_DIR / "sample.jsonl"
    if not sample_path.exists():
        print(f"missing {sample_path}; run: python -m llmx.cli gold sample")
        return 1

    if out.exists() and not force:
        print(f"refusing to overwrite {out} (pass --force to replace it)")
        return 1

    rows = build_rows(sample_path, limit)
    count = write_sheet(rows, out)

    # Sanity check: the text must be byte-identical to the sample.
    with open(out, "r", encoding="utf-8-sig", newline="") as fh:
        written = list(csv.DictReader(fh))
    assert len(written) == count, "row count mismatch"
    for original, row in zip(rows, written):
        assert row["review_text"] == original["text"], f"text altered for {original['id']}"
        assert row["review_id"] == str(original["id"]), "review_id mismatch"
        assert row["product_id"] == original["product_id"], "product_id mismatch"
        for column in ANNOTATION_COLUMNS:
            assert row[column] == "", f"{column} must start empty"

    print(f"wrote {count} blank annotation rows -> {out}")
    print()
    print("Columns:")
    print("  review_id, product_id, review_text   (copied from the sample, unchanged)")
    print("  " + ", ".join(ANNOTATION_COLUMNS) + "   (left empty for you)")
    print()
    print("The original rating and sentiment are deliberately NOT in this sheet.")
    print("One annotator fills this in; the 'annotator' column records who.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
