"""Metrics report generation.

Renders the evaluation output as a Markdown report the group can paste into
the weekly write-up, plus a JSON payload for the dashboard's metrics panel.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Sequence

from .config import (
    REPORT_DIR,
    TARGET_5K_MINUTES,
    TARGET_COST_PER_REVIEW,
    TARGET_F1,
    TARGET_SCHEMA_VALIDITY,
)


def _verdict(passed: bool) -> str:
    return "✅ 达标" if passed else "❌ 未达标"


def render_markdown(
    results: Sequence[dict],
    coverage: dict,
    throughput: dict | None = None,
) -> str:
    """Build the metrics report."""
    lines: list[str] = []
    lines.append("# LLM 抽取层 · 指标报告")
    lines.append("")
    lines.append(
        "本报告由 `llmx report` 自动生成，所有数字来自 `llm_runs` / "
        "`llm_raw_responses` 的运行日志，可复算。"
    )
    lines.append("")

    # -- acceptance criteria ----------------------------------------------
    best = max(results, key=lambda row: row["micro_f1"]) if results else None
    lines.append("## 一、验收标准对照")
    lines.append("")

    # A caveat that must not be buried: the offline simulator is a pipeline
    # self-check, not a model score.
    simulator_runs = [row for row in results if row["model"] == "local-sim"]
    if simulator_runs and len(simulator_runs) == len(results):
        lines.append(
            "> ⚠️ **本次全部结果来自离线模拟器 `local-sim`，不是任何真实模型的成绩。**"
            "模拟器用于验证管线的解析、重试、落库与评测闭环，"
            "其 F1 只能说明「评测框架能跑」，不能作为验收结论。"
            "拿到 API Key 后用 `python -m llmx.cli extract --model <真实模型>` "
            "重跑本报告即可得到有效结论。"
        )
        lines.append("")

    lines.append("| 验收指标 | 目标 | 实测 | 结论 |")
    lines.append("|---|---|---|---|")

    if best:
        lines.append(
            f"| Aspect 级别情感分类 F1 | ≥ {TARGET_F1} | {best['micro_f1']:.3f}"
            f"（{best['model']} / {best['prompt_style']}） | "
            f"{_verdict(best['meets_f1_target'])} |"
        )
        lines.append(
            f"| LLM 输出 schema 有效率 | ≥ {TARGET_SCHEMA_VALIDITY:.0%} | "
            f"{best['schema_validity']:.1%} | {_verdict(best['meets_schema_target'])} |"
        )
        # The cost row quotes the benchmark's real-model estimate when there
        # is one: a simulator run costs nothing, which says nothing about
        # the ¥0.01 criterion.
        cost_value = best["cost_per_review_cny"]
        cost_source = ""
        if throughput and throughput.get("cost_per_review"):
            cost_value = throughput["cost_per_review"]
            cost_source = f"（{throughput.get('model', '真实模型')} 计价外推）"
        lines.append(
            f"| 平均单条抽取成本 | ≤ ¥{TARGET_COST_PER_REVIEW} | "
            f"¥{cost_value:.5f}{cost_source} | "
            f"{_verdict(cost_value <= TARGET_COST_PER_REVIEW)} |"
        )
    else:
        lines.append("| Aspect 级别情感分类 F1 | ≥ 0.75 | 无数据 | ❌ 未运行 |")
        lines.append("| LLM 输出 schema 有效率 | ≥ 98% | 无数据 | ❌ 未运行 |")
        lines.append("| 平均单条抽取成本 | ≤ ¥0.01 | 无数据 | ❌ 未运行 |")

    if throughput:
        lines.append(
            f"| 5,000 条处理时长 | ≤ {TARGET_5K_MINUTES} 分钟 | "
            f"{throughput.get('projected_5k_minutes', 0):.1f} 分钟（按实测吞吐外推） | "
            f"{_verdict(throughput.get('meets_5k_target', False))} |"
        )
    else:
        lines.append(
            f"| 5,000 条处理时长 | ≤ {TARGET_5K_MINUTES} 分钟 | 未测量 | ❌ 未测量 |"
        )
    lines.append("")

    # -- A/B comparison ----------------------------------------------------
    lines.append("## 二、Prompt / 模型 A/B 对比")
    lines.append("")
    lines.append(
        "| model | prompt | micro-F1 | macro-F1 | aspect-F1 | schema 有效率 "
        "| p50 延迟 | 单条成本 (¥) |"
    )
    lines.append("|---|---|---|---|---|---|---|---|")
    for row in results:
        lines.append(
            f"| {row['model']} | {row['prompt_style']} | {row['micro_f1']:.3f} | "
            f"{row['macro_f1']:.3f} | {row['aspect_f1']:.3f} | "
            f"{row['schema_validity']:.1%} | {row['latency_p50_ms']:.0f} ms | "
            f"{row['cost_per_review_cny']:.5f} |"
        )
    lines.append("")
    lines.append(
        "> micro-F1 = aspect+极性同时命中；aspect-F1 = 忽略极性、只统计 aspect 是否找对。"
    )
    lines.append("")

    # -- per aspect --------------------------------------------------------
    if best:
        lines.append("## 三、各 aspect 的表现")
        lines.append("")
        lines.append("| aspect | TP | FP | FN | Precision | Recall | F1 |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|")
        for aspect, counts in best["per_aspect"].items():
            lines.append(
                f"| {aspect} | {counts['tp']} | {counts['fp']} | {counts['fn']} | "
                f"{counts['precision']:.3f} | {counts['recall']:.3f} | {counts['f1']:.3f} |"
            )
        lines.append("")
        lines.append(
            f"- severity 平均绝对误差：**{best.get('severity_mae', 0):.2f}** "
            f"（1–5 量表）"
        )
        actionable = best.get("actionable", {})
        if actionable:
            lines.append(
                f"- actionable 判定：TP {actionable.get('tp', 0)} / FP "
                f"{actionable.get('fp', 0)} / FN {actionable.get('fn', 0)} / TN "
                f"{actionable.get('tn', 0)}"
            )
        lines.append("")

    # -- gold set ----------------------------------------------------------
    lines.append("## 四、金标准集")
    lines.append("")
    lines.append(f"- 样本量：**{coverage.get('reviews_total', 0)}** 条"
                 f"（计划要求 {coverage.get('target_range', [100, 150])[0]}–"
                 f"{coverage.get('target_range', [100, 150])[1]} 条）")
    lines.append(f"- 人工标注：**{coverage.get('human_annotated', 0)}** 条"
                 f"（{coverage.get('human_annotated_rate', 0):.0%}）")
    lines.append(f"- 机器草稿：**{coverage.get('machine_drafted', 0)}** 条")
    lines.append(f"- 标注 mention 总数：**{coverage.get('mentions_total', 0)}** 条")
    if coverage.get("annotators"):
        annotators = "、".join(
            f"{name} × {count}" for name, count in coverage["annotators"].items()
        )
        lines.append(f"- 标注来源：{annotators}")
    lines.append("")

    # -- throughput --------------------------------------------------------
    if throughput:
        lines.append("## 五、吞吐与成本")
        lines.append("")
        lines.append(
            f"- 实测：{throughput.get('reviews', 0)} 条 / "
            f"{throughput.get('seconds', 0):.1f} 秒 = "
            f"**{throughput.get('reviews_per_minute', 0):.0f} 条/分钟**"
        )
        lines.append(
            f"- 5,000 条外推耗时：**{throughput.get('projected_5k_minutes', 0):.1f} 分钟**"
            f"（目标 ≤ {TARGET_5K_MINUTES} 分钟）"
        )
        lines.append(
            f"- 平均单条成本：**¥{throughput.get('cost_per_review', 0):.5f}**"
            f"（目标 ≤ ¥{TARGET_COST_PER_REVIEW}）"
        )
        if throughput.get("latency_ms"):
            lines.append(
                f"- 计时口径：按单请求 {throughput['latency_ms']} ms 的托管模型延迟建模，"
                f"批量 {throughput.get('batch_size', '-')} 条 / 请求，"
                f"并发 {throughput.get('concurrency', '-')} 路"
            )
        lines.append("")

    lines.append("---")
    lines.append("")
    lines.append(
        "复现方式：`python -m llmx.cli gold sample` → `python -m llmx.cli extract` → "
        "`python -m llmx.cli evaluate` → `python -m llmx.cli report`"
    )
    return "\n".join(lines)


def write_report(
    results: Sequence[dict],
    coverage: dict,
    throughput: dict | None = None,
    path: Path | None = None,
) -> Path:
    """Write the Markdown report and the JSON metrics payload."""
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    markdown = render_markdown(results, coverage, throughput)
    out = path or (REPORT_DIR / "llm_metrics_report.md")
    out.write_text(markdown, encoding="utf-8")

    payload = {
        "results": list(results),
        "gold_set": coverage,
        "throughput": throughput,
        "targets": {
            "micro_f1": TARGET_F1,
            "schema_validity": TARGET_SCHEMA_VALIDITY,
            "cost_per_review_cny": TARGET_COST_PER_REVIEW,
            "processing_5k_minutes": TARGET_5K_MINUTES,
        },
    }
    (REPORT_DIR / "llm_metrics.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return out
