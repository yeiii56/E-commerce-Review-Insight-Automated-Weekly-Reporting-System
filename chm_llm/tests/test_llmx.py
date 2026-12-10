"""Tests for the LLM extraction layer.

Run with:  python -m pytest tests -q     (from the chm_llm directory)
or:        python tests/test_llmx.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from llmx import evaluate, goldset, schema  # noqa: E402
from llmx.prompts import build_system_prompt, build_user_prompt  # noqa: E402


# --------------------------------------------------------------------------
# schema
# --------------------------------------------------------------------------
def test_parse_single_mention():
    raw = '{"mentions": [{"aspect": "Logistics", "sentiment": "Negative", ' \
          '"severity": 3, "evidence": "物流太慢了", "actionable": true}]}'
    mentions = schema.parse_mentions(raw)
    assert len(mentions) == 1
    assert mentions[0]["aspect"] == "Logistics"
    assert mentions[0]["sentiment"] == "negative"
    assert mentions[0]["severity"] == 3
    assert mentions[0]["actionable"] is True


def test_parse_with_code_fence():
    raw = '```json\n{"mentions": [{"aspect": "Taste", "sentiment": "positive", ' \
          '"severity": 1, "evidence": "味道好", "actionable": false}]}\n```'
    assert len(schema.parse_mentions(raw)) == 1


def test_parse_chinese_quotes():
    raw = "{“mentions”: [{“aspect”: “Taste”, “sentiment”: “positive”, " \
          "“severity”: 1, “evidence”: “味道好”, “actionable”: false}]}"
    mentions = schema.parse_mentions(raw)
    assert mentions[0]["aspect"] == "Taste"


def test_coerce_aliases():
    mention = schema.coerce_mention(
        {
            "aspect": "物流",
            "sentiment": "差评",
            "severity": 3,
            "evidence": "太慢了",
            "actionable": True,
        }
    )
    assert mention["aspect"] == "Logistics"
    assert mention["sentiment"] == "negative"


def test_price_never_actionable():
    mention = schema.coerce_mention(
        {
            "aspect": "Price",
            "sentiment": "negative",
            "severity": 3,
            "evidence": "太贵了",
            "actionable": True,
        }
    )
    assert mention["actionable"] is False


def test_evidence_must_be_verbatim():
    mentions = [
        {"aspect": "Taste", "sentiment": "positive", "severity": 1,
         "evidence": "根本不在原文里", "actionable": False}
    ]
    problems = schema.validate_mentions(mentions, "这个药味道好")
    assert any("verbatim" in problem for problem in problems)


def test_batched_parse():
    raw = '[{"index": 0, "mentions": []}, {"index": 1, "mentions": [' \
          '{"aspect": "Service", "sentiment": "negative", "severity": 3, ' \
          '"evidence": "客服不理人", "actionable": true}]}]'
    parsed = schema.parse_batched(raw)
    assert parsed[0] == []
    assert parsed[1][0]["aspect"] == "Service"


def test_truncated_json_is_recovered():
    raw = '[{"index": 0, "mentions": [{"aspect": "Taste", "sentiment": "posi'
    parsed = schema.parse_batched(raw)
    assert 0 in parsed


# --------------------------------------------------------------------------
# prompts
# --------------------------------------------------------------------------
def test_system_prompt_contains_taxonomy():
    prompt = build_system_prompt("few-shot")
    for aspect in ("Logistics", "SideEffect", "Authenticity"):
        assert aspect in prompt
    assert "severity" in prompt


def test_zero_shot_has_no_examples():
    zero = build_system_prompt("zero-shot")
    few = build_system_prompt("few-shot")
    assert len(few) > len(zero)


def test_user_prompt_carries_index():
    text = build_user_prompt([{"index": 0, "text": "很好", "rating": 5, "sentiment": "positive"}])
    assert "### 评论 0" in text
    assert "很好" in text


# --------------------------------------------------------------------------
# evaluation
# --------------------------------------------------------------------------
GOLD = [
    {"review_id": 1, "mentions": [
        {"aspect": "Logistics", "sentiment": "negative", "severity": 4, "actionable": True},
    ]},
    {"review_id": 2, "mentions": [
        {"aspect": "Taste", "sentiment": "positive", "severity": 1, "actionable": False},
    ]},
]

PREDICTIONS = {
    1: [{"aspect": "Logistics", "sentiment": "negative", "severity": 3, "actionable": True}],
    2: [{"aspect": "Taste", "sentiment": "negative", "severity": 1, "actionable": False}],
}


def test_polarity_error_is_not_a_true_positive():
    result = evaluate.evaluate_mentions(GOLD, PREDICTIONS)
    assert result.micro_f1 < 1.0
    assert result.micro.true_positive == 1
    assert result.micro.false_positive == 1
    assert result.micro.false_negative == 1


def test_perfect_prediction_scores_one():
    perfect = {
        1: [{"aspect": "Logistics", "sentiment": "negative", "severity": 4, "actionable": True}],
        2: [{"aspect": "Taste", "sentiment": "positive", "severity": 1, "actionable": False}],
    }
    result = evaluate.evaluate_mentions(GOLD, perfect)
    assert result.micro_f1 == 1.0


def test_aspect_f1_ignores_polarity():
    result = evaluate.evaluate_mentions(GOLD, PREDICTIONS)
    assert result.aspect_f1 == 1.0
    assert result.micro_f1 < result.aspect_f1


def test_missing_prediction_counts_as_false_negative():
    result = evaluate.evaluate_mentions(GOLD, {})
    assert result.micro.false_negative == 2
    assert result.micro.recall == 0.0


def test_extra_prediction_counts_as_false_positive():
    """A spurious mention on a gold review is a false positive."""
    result = evaluate.evaluate_mentions(
        GOLD,
        {
            1: [
                {"aspect": "Logistics", "sentiment": "negative", "severity": 4, "actionable": True},
                {"aspect": "Service", "sentiment": "negative", "severity": 2, "actionable": True},
            ],
            2: [{"aspect": "Taste", "sentiment": "positive", "severity": 1, "actionable": False}],
        },
    )
    assert result.micro.false_positive == 1
    assert result.micro.true_positive == 2


# --------------------------------------------------------------------------
# gold set
# --------------------------------------------------------------------------
def test_parse_annotation_cell():
    cell = "Logistics|negative|4|true|物流太慢了\nTaste|positive|1|false|味道好"
    mentions = goldset.parse_annotation_cell(cell)
    assert len(mentions) == 2
    assert mentions[0]["aspect"] == "Logistics"
    assert mentions[0]["actionable"] is True
    assert mentions[1]["actionable"] is False


def test_is_human_annotated():
    """Only rows naming a real annotator count as human labels."""
    assert goldset.is_human_annotated({"annotator": "叶晶菁"})
    assert goldset.is_human_annotated({"annotator": "yjj-hand-annotated"})
    # A rule pre-annotation is a machine draft, not a human label.
    assert not goldset.is_human_annotated({"annotator": goldset.RULE_ANNOTATOR})
    # An unlabelled row has no annotator at all.
    assert not goldset.is_human_annotated({"annotator": ""})
    assert not goldset.is_human_annotated({})


def test_coverage_report():
    rows = [
        {"review_id": 1, "annotator": "叶晶菁", "mentions": []},
        {"review_id": 2, "annotator": goldset.RULE_ANNOTATOR, "mentions": []},
    ]
    report = goldset.coverage_report(rows)
    assert report["reviews_total"] == 2
    assert report["human_annotated"] == 1
    assert report["machine_drafted"] == 1
    assert report["human_annotated_rate"] == 0.5
    assert report["annotators"] == {"叶晶菁": 1, goldset.RULE_ANNOTATOR: 1}


# --------------------------------------------------------------------------
# default gold set (official evaluation口径)
# --------------------------------------------------------------------------
def test_default_gold_file_points_to_round1():
    assert goldset.GOLD_FILE.name == "gold_set_round1.jsonl"
    assert goldset.GOLD_FILE.exists()


def test_default_gold_has_120_reviews_and_208_mentions():
    rows = goldset.read_gold()
    assert len(rows) == 120
    assert sum(len(row.get("mentions", [])) for row in rows) == 208


def test_legacy_gold_stays_readable_only_when_explicit():
    assert goldset.LEGACY_GOLD_FILE.name == "gold_set.jsonl"
    rows = goldset.read_gold(goldset.LEGACY_GOLD_FILE)
    assert len(rows) == 120
    assert sum(len(row.get("mentions", [])) for row in rows) == 238


def test_write_gold_default_cannot_overwrite_official_gold():
    import inspect

    default_path = inspect.signature(goldset.write_gold).parameters["path"].default
    assert Path(default_path) == goldset.LEGACY_GOLD_FILE
    assert Path(default_path) != goldset.GOLD_FILE


def test_cli_gold_arg_defaults_and_explicit_override():
    from llmx import cli

    parser = cli.build_parser()
    for command in ("extract", "evaluate", "ab", "report", "gold stats"):
        argv = command.split() if command != "gold stats" else ["gold", "stats"]
        assert parser.parse_args(argv).gold is None, command
    assert parser.parse_args(["evaluate", "--gold", "legacy.jsonl"]).gold == "legacy.jsonl"
    assert parser.parse_args(["extract", "--gold-only"]).gold is None
    assert parser.parse_args(["extract", "--gold-only"]).gold_only is True


# --------------------------------------------------------------------------
# runner
# --------------------------------------------------------------------------
def _run_all() -> int:
    tests = [
        (name, obj)
        for name, obj in sorted(globals().items())
        if name.startswith("test_") and callable(obj)
    ]
    failures = 0
    for name, func in tests:
        try:
            func()
            print(f"  ok   {name}")
        except AssertionError as exc:
            failures += 1
            print(f"  FAIL {name}: {exc}")
        except Exception as exc:  # pragma: no cover
            failures += 1
            print(f"  ERR  {name}: {type(exc).__name__}: {exc}")
    print(f"\n{len(tests) - failures}/{len(tests)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run_all())
