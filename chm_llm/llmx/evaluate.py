"""Evaluation: aspect-level sentiment F1, schema validity, latency and cost.

The headline metric is *aspect-based sentiment classification F1* against the
gold set, matching the plan's acceptance criterion (F1 >= 0.75).

Matching rules
--------------
A predicted mention is **correct** when the aspect matches *and* the polarity
matches. Because a review can mention the same aspect more than once, the
comparison is done as a bipartite matching per review so a single prediction
cannot be credited twice, and a review with two gold mentions of the same
aspect with different polarities is matched greedily by polarity agreement.

Two F1 numbers are reported:

``micro_f1``
    over all (review, aspect, sentiment) triples pooled — the headline
    number, stable across the gold set.
``macro_f1``
    the mean of per-aspect F1 scores, so a rarely-mentioned aspect such as
    ``SideEffect`` cannot be hidden by ``Taste``.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from .config import ASPECT_KEYS, TARGET_COST_PER_REVIEW, TARGET_F1, TARGET_SCHEMA_VALIDITY


# --------------------------------------------------------------------------
# Metric primitives
# --------------------------------------------------------------------------
@dataclass
class Counts:
    """Confusion counters for a mention-matching problem."""

    true_positive: int = 0
    false_positive: int = 0
    false_negative: int = 0

    @property
    def precision(self) -> float:
        denominator = self.true_positive + self.false_positive
        return self.true_positive / denominator if denominator else 0.0

    @property
    def recall(self) -> float:
        denominator = self.true_positive + self.false_negative
        return self.true_positive / denominator if denominator else 0.0

    @property
    def f1(self) -> float:
        precision, recall = self.precision, self.recall
        if precision + recall == 0:
            return 0.0
        return 2 * precision * recall / (precision + recall)

    def add(self, other: "Counts") -> None:
        self.true_positive += other.true_positive
        self.false_positive += other.false_positive
        self.false_negative += other.false_negative

    def to_dict(self) -> dict:
        return {
            "tp": self.true_positive,
            "fp": self.false_positive,
            "fn": self.false_negative,
            "precision": round(self.precision, 4),
            "recall": round(self.recall, 4),
            "f1": round(self.f1, 4),
        }


def _match_review(
    gold: Sequence[dict],
    predicted: Sequence[dict],
    with_polarity: bool,
) -> tuple[int, int, int]:
    """Bipartite match of gold to predicted mentions for one review.

    Returns ``(tp, fp, fn)``. Gold mentions that share an aspect are matched
    against predictions of the same aspect; a prediction is consumed at most
    once, which keeps the counts honest when a model emits duplicates.

    With ``with_polarity`` a pair only matches when aspect *and* polarity
    agree, so a polarity error is charged as one false positive and one
    false negative rather than being silently forgiven.
    """
    if not gold and not predicted:
        return 0, 0, 0
    if not gold:
        return 0, len(predicted), 0
    if not predicted:
        return 0, 0, len(gold)

    def key(mention: dict) -> tuple:
        if with_polarity:
            return (mention["aspect"], mention["sentiment"])
        return (mention["aspect"],)

    unmatched = list(range(len(predicted)))
    used_gold: set[int] = set()
    tp = 0

    for gold_index, gold_mention in enumerate(gold):
        for position in list(unmatched):
            if key(predicted[position]) == key(gold_mention):
                used_gold.add(gold_index)
                unmatched.remove(position)
                tp += 1
                break

    return tp, len(unmatched), len(gold) - len(used_gold)


# --------------------------------------------------------------------------
# Evaluation result
# --------------------------------------------------------------------------
@dataclass
class EvalResult:
    model: str = ""
    prompt_style: str = ""
    reviews_evaluated: int = 0
    gold_mentions: int = 0
    predicted_mentions: int = 0
    micro: Counts = field(default_factory=Counts)
    aspect_only: Counts = field(default_factory=Counts)
    per_aspect: dict[str, Counts] = field(default_factory=dict)
    severity_errors: list[dict] = field(default_factory=list)
    actionable_confusion: dict[str, int] = field(default_factory=dict)
    schema_validity: float = 0.0
    schema_valid: int = 0
    schema_invalid: int = 0
    latency_p50_ms: float = 0.0
    latency_p95_ms: float = 0.0
    cost_cny: float = 0.0
    cost_per_review_cny: float = 0.0
    errors: list[dict] = field(default_factory=list)

    @property
    def micro_f1(self) -> float:
        return self.micro.f1

    @property
    def macro_f1(self) -> float:
        if not self.per_aspect:
            return 0.0
        scores = [counts.f1 for counts in self.per_aspect.values() if counts.true_positive + counts.false_positive + counts.false_negative]
        return sum(scores) / len(scores) if scores else 0.0

    @property
    def aspect_f1(self) -> float:
        """F1 on aspect detection alone (polarity ignored)."""
        return self.aspect_only.f1

    def to_dict(self) -> dict:
        return {
            "model": self.model,
            "prompt_style": self.prompt_style,
            "reviews_evaluated": self.reviews_evaluated,
            "gold_mentions": self.gold_mentions,
            "predicted_mentions": self.predicted_mentions,
            "micro_f1": round(self.micro_f1, 4),
            "micro_precision": round(self.micro.precision, 4),
            "micro_recall": round(self.micro.recall, 4),
            "macro_f1": round(self.macro_f1, 4),
            "aspect_f1": round(self.aspect_f1, 4),
            "per_aspect": {
                aspect: counts.to_dict() for aspect, counts in sorted(self.per_aspect.items())
            },
            "severity_mae": round(
                sum(e["abs_error"] for e in self.severity_errors)
                / len(self.severity_errors), 3)
            if self.severity_errors
            else 0.0,
            "actionable": self.actionable_confusion,
            "schema_validity": round(self.schema_validity, 4),
            "schema_valid": self.schema_valid,
            "schema_invalid": self.schema_invalid,
            "latency_p50_ms": round(self.latency_p50_ms, 1),
            "latency_p95_ms": round(self.latency_p95_ms, 1),
            "cost_cny": round(self.cost_cny, 4),
            "cost_per_review_cny": round(self.cost_per_review_cny, 6),
            "meets_f1_target": self.micro_f1 >= TARGET_F1,
            "meets_schema_target": self.schema_validity >= TARGET_SCHEMA_VALIDITY,
            "meets_cost_target": self.cost_per_review_cny <= TARGET_COST_PER_REVIEW,
            "errors": self.errors[:20],
        }


def _percentile(values: Sequence[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * percentile
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------
def evaluate_mentions(
    gold_rows: Sequence[dict],
    predictions: dict[int, list[dict]],
    model: str = "",
    prompt_style: str = "",
) -> EvalResult:
    """Compare predictions against the gold set."""
    result = EvalResult(model=model, prompt_style=prompt_style)
    per_aspect: dict[str, Counts] = defaultdict(Counts)
    actionable = {"tp": 0, "fp": 0, "fn": 0, "tn": 0}

    for row in gold_rows:
        review_id = row["review_id"]
        gold = row.get("mentions", [])
        predicted = predictions.get(review_id, [])
        result.reviews_evaluated += 1
        result.gold_mentions += len(gold)
        result.predicted_mentions += len(predicted)
        tp, fp, fn = _match_review(gold, predicted, with_polarity=True)
        result.micro.true_positive += tp
        result.micro.false_positive += fp
        result.micro.false_negative += fn

        a_tp, a_fp, a_fn = _match_review(gold, predicted, with_polarity=False)
        result.aspect_only.true_positive += a_tp
        result.aspect_only.false_positive += a_fp
        result.aspect_only.false_negative += a_fn

        # Per-aspect counts use the polarity-aware match, attributed to the
        # aspect of the gold mention when there is one.
        for gold_mention in gold:
            per_aspect[gold_mention["aspect"]].false_negative += 1
        for predicted_mention in predicted:
            per_aspect[predicted_mention["aspect"]].false_positive += 1
        matched_pairs = _matched_pairs(gold, predicted)
        for gold_mention, predicted_mention in matched_pairs:
            counts = per_aspect[gold_mention["aspect"]]
            counts.false_negative -= 1
            counts.false_positive -= 1
            counts.true_positive += 1

        # Severity accuracy on polarity+aspect matched pairs.
        for gold_mention, predicted_mention in matched_pairs:
            error = abs(int(gold_mention["severity"]) - int(predicted_mention["severity"]))
            result.severity_errors.append(
                {
                    "review_id": review_id,
                    "aspect": gold_mention["aspect"],
                    "gold_severity": gold_mention["severity"],
                    "predicted_severity": predicted_mention["severity"],
                    "abs_error": error,
                }
            )
            gold_actionable = bool(gold_mention.get("actionable"))
            predicted_actionable = bool(predicted_mention.get("actionable"))
            if gold_actionable and predicted_actionable:
                actionable["tp"] += 1
            elif not gold_actionable and not predicted_actionable:
                actionable["tn"] += 1
            elif predicted_actionable:
                actionable["fp"] += 1
            else:
                actionable["fn"] += 1

    result.per_aspect = dict(per_aspect)
    result.actionable_confusion = actionable
    return result


def _matched_pairs(
    gold: Sequence[dict], predicted: Sequence[dict]
) -> list[tuple[dict, dict]]:
    """Pair gold and predicted mentions that agree on aspect and polarity."""
    pairs: list[tuple[dict, dict]] = []
    used: set[int] = set()
    for gold_mention in gold:
        for index, predicted_mention in enumerate(predicted):
            if index in used:
                continue
            if (
                predicted_mention["aspect"] == gold_mention["aspect"]
                and predicted_mention["sentiment"] == gold_mention["sentiment"]
            ):
                pairs.append((gold_mention, predicted_mention))
                used.add(index)
                break
    return pairs


def evaluate_run(
    conn: sqlite3.Connection,
    gold_rows: Sequence[dict],
    run_id: int,
) -> EvalResult:
    """Evaluate a stored run against the gold set."""
    run = conn.execute(
        "SELECT model, prompt_style FROM llm_runs WHERE id = ?", (run_id,)
    ).fetchone()
    model = run["model"] if run else ""
    prompt_style = run["prompt_style"] if run else ""

    predictions: dict[int, list[dict]] = defaultdict(list)
    for row in conn.execute(
        "SELECT review_id, aspect, sentiment, severity, evidence, actionable "
        "FROM llm_mentions WHERE run_id = ?",
        (run_id,),
    ):
        predictions[row["review_id"]].append(
            {
                "aspect": row["aspect"],
                "sentiment": row["sentiment"],
                "severity": row["severity"],
                "evidence": row["evidence"],
                "actionable": bool(row["actionable"]),
            }
        )

    result = evaluate_mentions(gold_rows, predictions, model=model, prompt_style=prompt_style)

    # Schema validity and latency come from the raw response log.
    latencies: list[float] = []
    valid = invalid = 0
    for row in conn.execute(
        "SELECT valid, latency_ms FROM llm_raw_responses WHERE run_id = ?", (run_id,)
    ):
        if row["valid"]:
            valid += 1
        else:
            invalid += 1
        latencies.append(row["latency_ms"])
    result.schema_valid = valid
    result.schema_invalid = invalid
    result.schema_validity = valid / (valid + invalid) if (valid + invalid) else 0.0
    result.latency_p50_ms = _percentile(latencies, 0.5)
    result.latency_p95_ms = _percentile(latencies, 0.95)

    run_row = conn.execute(
        "SELECT cost_cny, reviews_total, prompt_tokens, completion_tokens FROM llm_runs"
        " WHERE id = ?",
        (run_id,),
    ).fetchone()
    if run_row:
        result.cost_cny = run_row["cost_cny"] or 0.0
        result.cost_per_review_cny = (
            result.cost_cny / run_row["reviews_total"] if run_row["reviews_total"] else 0.0
        )
    return result


def compare_runs(
    conn: sqlite3.Connection,
    gold_rows: Sequence[dict],
    run_ids: Sequence[int],
) -> list[dict]:
    """Evaluate several runs and return them as comparable rows."""
    return [evaluate_run(conn, gold_rows, run_id).to_dict() for run_id in run_ids]


def ab_table(results: Sequence[dict]) -> str:
    """Render the A/B comparison as a markdown table."""
    header = (
        "| model | prompt | micro-F1 | macro-F1 | aspect-F1 | schema valid | "
        "p50 ms | cost/review (¥) |\n"
        "|---|---|---|---|---|---|---|---|\n"
    )
    lines = []
    for row in results:
        lines.append(
            "| {model} | {prompt_style} | {micro_f1:.3f} | {macro_f1:.3f} | "
            "{aspect_f1:.3f} | {schema_validity:.1%} | {latency_p50_ms:.0f} | "
            "{cost_per_review_cny:.5f} |".format(**row)
        )
    return header + "\n".join(lines)
