"""Evaluate a stored extraction run against the round-1 manual gold set.

This scores a run against ``data/gold/gold_set_round1.jsonl`` — the
human-annotated subset — without touching the main ``gold_set.jsonl``.

Two guards protect the meaning of the number:

1. **The gold rows must be human-annotated.** A score computed against
   machine drafts measures the extractor agreeing with itself, so the
   script refuses to produce one.
2. **The run must have real predictions for those reviews.** Scoring a run
   that never covered the gold reviews produces a confident-looking zero,
   which is worse than no score at all. Coverage is read from the run log
   in ``llm_raw_responses`` (the batched ``review_ids`` of every request),
   not from ``llm_mentions``: a review whose prediction contains no aspect
   produces no mention row, yet the run did process it.

Only runs produced by a real model are meaningful here. The offline
simulator scores against its own rule baseline, so its output is a
pipeline self-check — it is labelled as such and must not be quoted as
model performance.

Usage::

    python tools/evaluate_round1.py --run 12
    python tools/evaluate_round1.py --run 12 --gold data/gold/gold_set_round1.jsonl
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from llmx import evaluate as evaluation  # noqa: E402
from llmx import extract, goldset  # noqa: E402

# Single source of truth: llmx.goldset.GOLD_FILE is the official Round-1 set.
DEFAULT_GOLD = goldset.GOLD_FILE

# The model name of the offline simulator. Its predictions come from the
# rule baseline, so a score against it proves the harness works and
# nothing more.
SIMULATOR_MODEL = "local-sim"


def load_gold(path: Path) -> list[dict]:
    """Read a gold file, accepting either JSONL or the gold_set.jsonl shape."""
    if not path.exists():
        print(f"missing {path}")
        print("fill in the worksheet first, then run:")
        print("  python tools/import_manual_round1.py")
        return []
    rows: list[dict] = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def human_annotated_count(rows: list[dict]) -> int:
    """How many gold rows carry a human-written label."""
    return sum(1 for row in rows if goldset.is_human_annotated(row))


def covered_review_ids(conn, run_id: int) -> set[int]:
    """The reviews a run actually processed.

    ``llm_mentions`` is the wrong source for this question: a review whose
    prediction contains no aspect at all produces no mention row, so a
    perfectly complete run looks like it skipped those reviews. The run
    log in ``llm_raw_responses`` records the batched ``review_ids`` of
    every request, so it is the ledger of what was actually processed.

    A request that failed carries an empty ``response_text``: the model
    answered nothing for that batch, so those reviews are *not* counted
    as covered. They still count as missed labels in the score.
    """
    covered: set[int] = set()
    for row in conn.execute(
        "SELECT review_ids, response_text FROM llm_raw_responses WHERE run_id = ?",
        (run_id,),
    ):
        if not (row["response_text"] or "").strip():
            # The request failed outright: nothing was predicted for these
            # reviews, so they must not be reported as covered.
            continue
        for chunk in (row["review_ids"] or "").split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            try:
                covered.add(int(chunk))
            except ValueError:
                continue
    return covered


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=int, required=True, help="llm_runs.id to score")
    parser.add_argument("--gold", default=str(DEFAULT_GOLD))
    parser.add_argument("--db", default=None)
    args = parser.parse_args(argv)

    gold_rows = load_gold(Path(args.gold))
    if not gold_rows:
        return 1

    # -- guard 1: the gold labels must be human-written ------------------
    humans = human_annotated_count(gold_rows)
    if humans == 0:
        print(
            "REFUSING TO SCORE: none of the gold rows are human-annotated.\n"
            "A score against machine drafts only measures the extractor\n"
            "agreeing with itself. Label the sheet and re-import it first:\n"
            "  python tools/import_manual_round1.py"
        )
        return 1
    if humans < len(gold_rows):
        print(
            f"note: {len(gold_rows) - humans} of {len(gold_rows)} gold rows "
            f"are not human-annotated and are excluded from the score."
        )

    conn = extract.connect(args.db)

    run = conn.execute(
        "SELECT model, prompt_style, reviews_total FROM llm_runs WHERE id = ?",
        (args.run,),
    ).fetchone()
    if run is None:
        print(f"no run with id {args.run}")
        return 1

    # -- guard 2: the run must actually cover the gold reviews ----------
    gold_ids = {row["review_id"] for row in gold_rows}
    covered = covered_review_ids(conn, args.run)
    overlap = gold_ids & covered
    if not overlap:
        print(
            f"REFUSING TO SCORE: run {args.run} has no predictions for the "
            f"gold reviews.\n"
            f"It processed {len(covered)} review(s), none of which "
            f"are in {Path(args.gold).name}.\n"
            "Run the extraction over the same reviews first:\n"
            "  python -m llmx.cli extract --model <model> --gold-only"
        )
        return 1
    if len(overlap) < len(gold_ids):
        print(
            f"note: the run covers {len(overlap)} of {len(gold_ids)} gold "
            f"reviews; {len(gold_ids) - len(overlap)} are missing from it and "
            f"count as missed labels."
        )

    result = evaluation.evaluate_run(conn, gold_rows, args.run)

    payload = result.to_dict()
    print(f"run {args.run}  model={run['model']}  prompt={run['prompt_style']}")
    print(f"gold set: {Path(args.gold).name}  ({len(gold_rows)} reviews)")
    print()
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    print()

    if run["model"] == SIMULATOR_MODEL:
        print("=" * 70)
        print("SIMULATION TEST — NOT A MODEL PERFORMANCE RESULT")
        print("=" * 70)
        print(
            "This run came from the offline simulator, so the score above is a\n"
            "sanity check of the harness, NOT a measure of model quality.\n"
            "The simulator predicts with the rule baseline, so a high F1 here\n"
            "only means the rule baseline agrees with the human labels.\n"
            "To measure a real model, run:\n"
            "  python -m llmx.cli extract --model <real-model> --gold-only\n"
            "  python tools/evaluate_round1.py --run <new run id>"
        )
    else:
        print(
            f"This score is measured against {humans} human-annotated "
            f"review(s) from a single annotator and can be quoted as a\n"
            f"result. It carries no inter-annotator agreement estimate,\n"
            f"because only one annotator labelled this set."
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
