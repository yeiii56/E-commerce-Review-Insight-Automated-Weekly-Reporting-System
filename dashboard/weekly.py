"""Automatic weekly operations report (Layer ④ content generator).

Turns the materialised aggregations in :mod:`chm.aggregate` into a narrative
weekly report: three priority issues, supporting verbatim evidence, week-over-
week movement, a product watch-list and a concrete action for every issue.

Everything is derived from the warehouse, so the report can be regenerated
deterministically at any time — this is what makes the "3 hours -> 5 minutes"
claim in the project plan testable.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _candidate in (
    os.environ.get("CHM_PYTHON_PATH"),
    _HERE.parent / "chm_sentiment",
    _HERE.parent,
    _HERE.parent.parent / "chm_sentiment",
):
    if _candidate and Path(_candidate, "chm", "aggregate.py").is_file():
        sys.path.insert(0, str(_candidate))
        break

from chm import aggregate, config

ALL = config.ALL_PRODUCTS

# aspect_key -> remediation playbook. Written for the TCM / herbal-medicine
# domain: each action is something an operations team can actually execute.
ACTION_PLAYBOOK = {
    "SideEffect": {
        "action": "按批次汇总不良反应反馈，核对详情页『禁忌 / 适用人群 / 用量』提示；"
                  "对集中反馈批次暂停推广并向供应商索取检测报告。",
        "owner": "质控 + 运营",
        "priority": "P0",
    },
    "Authenticity": {
        "action": "复核授权链路与溯源码，在详情页补充正品验证说明与防伪查询入口；"
                  "对高质疑 SKU 做批次抽检并公示结果。",
        "owner": "供应链 + 客服",
        "priority": "P0",
    },
    "Quality": {
        "action": "按批次统计瑕疵类型（杂质 / 发霉 / 受潮 / 碎裂），推动仓库复检并更新"
                  "干燥与装箱标准；对高发 SKU 暂停发货待检。",
        "owner": "仓储 + 质控",
        "priority": "P0",
    },
    "Taste": {
        "action": "比对不同批次的气味与口感差异，完善详情页『气味 / 口感』描述，"
                  "设置到货预期提示以降低落差型差评。",
        "owner": "选品 + 详情页",
        "priority": "P1",
    },
    "Efficacy": {
        "action": "核实宣传话术与适用症状表述是否越界，删去过度承诺文案，"
                  "补充服用周期与见效预期说明。",
        "owner": "详情页 + 合规",
        "priority": "P1",
    },
    "Packaging": {
        "action": "检查封口 / 瓶盖 / 填充与外观破损情况，升级易碎品缓冲方案，"
                  "抽样做跌落测试后再批量换箱。",
        "owner": "仓储包装",
        "priority": "P1",
    },
    "Logistics": {
        "action": "定位超时区域与承运商，切换或增设备选仓与快递线路，"
                  "同步更新发货时效承诺。",
        "owner": "物流",
        "priority": "P1",
    },
    "Freshness": {
        "action": "缩短备货周期并对临期品提前促销或下架，"
                  "在详情页与包装显著位置标注生产日期与保质期。",
        "owner": "库存计划",
        "priority": "P1",
    },
    "Price": {
        "action": "复核竞品价格带与促销节奏，评估优惠券 / 组合装策略；"
                  "定价属经营决策，不作为可修复项跟踪。",
        "owner": "定价决策",
        "priority": "P2",
    },
    "Service": {
        "action": "复盘客服响应时长与退换货话术，明确 SLA 并与物流链路联动，"
                  "对高频问题配置自动回复草稿。",
        "owner": "客服",
        "priority": "P1",
    },
    "Description": {
        "action": "修正详情页与实物不符的描述（规格 / 产地 / 图片），"
                  "补充实拍图与对照尺，减少预期偏差。",
        "owner": "详情页",
        "priority": "P1",
    },
    "Usage": {
        "action": "补充用法用量、冲泡 / 煎煮步骤与注意事项，"
                  "随单放置说明卡片并在详情页置顶。",
        "owner": "详情页 + 客服",
        "priority": "P2",
    },
}

DEFAULT_PLAYBOOK = {
    "action": "拉取该方面的原始评论逐条复核，定位共性问题后进入常规改进行程。",
    "owner": "运营",
    "priority": "P2",
}

# Safety net for the weekly report: the rule-based extractor occasionally tags
# a positive clause as "negative" (e.g. "送货特别快"). Use explicit polarity
# cues to keep such lines out of the "issue evidence" section. This is a
# presentation-layer guard only — the warehouse labels are left untouched.
_POSITIVE_CUES = (
    "特别快", "很快", "速度快", "送货快", "物流快", "划算", "便宜", "实惠", "超值",
    "新鲜", "很新鲜", "特别新鲜", "很好", "不错", "满意", "喜欢", "正品", "放心",
    "给力", "很棒", "点赞", "推荐", "效果好", "质量好", "包装好", "物美价廉",
    "不用担心", "囤起来", "慢慢用", "性价比", "细腻", "不粘腻", "划算",
)
_NEGATIVE_CUES = (
    "很慢", "太慢", "好慢", "速度慢", "送货慢", "物流慢", "贵", "过敏", "假货", "假",
    "发霉", "坏了", "破损", "差评", "失望", "难用", "没用", "过期", "副作用", "不好",
    "太甜", "退货", "投诉", "问题", "漏", "臭", "变质", "不新鲜", "急需改善", "建议改进",
)


def _looks_positive(text: str) -> bool:
    """True when a quote reads clearly positive and has no complaint cue.

    Note: the bare character "慢" is intentionally excluded from the negative
    cues, because "慢慢用" (use it slowly / stock up) is a positive phrase.
    """
    t = text or ""
    return any(cue in t for cue in _POSITIVE_CUES) and not any(cue in t for cue in _NEGATIVE_CUES)


def _shift(date: str, days: int) -> str:
    return (datetime.strptime(date, "%Y-%m-%d") + timedelta(days=days)).strftime("%Y-%m-%d")


def aspect_labels(conn) -> dict:
    """aspect_key -> Chinese label."""
    return {
        r["aspect_key"]: r["label_zh"]
        for r in conn.execute("SELECT aspect_key, label_zh FROM aspects").fetchall()
    }


def _max_date(conn, end: "str | None") -> "str | None":
    if end:
        return end
    row = conn.execute("SELECT MAX(review_date) FROM reviews").fetchone()
    return row[0] if row else None


def _priority(risk: float, delta: float) -> str:
    """P0 / P1 / P2 triage used by the weekly report."""
    if risk >= 10 or (risk >= 5 and delta > 0.05):
        return "P0"
    if risk >= 3 or delta > 0.02:
        return "P1"
    return "P2"


def build_weekly_report(
    conn,
    product_id: str = ALL,
    start: "str | None" = None,
    end: "str | None" = None,
    days: int = 7,
    top_n: int = 3,
    kpis: "dict | None" = None,
) -> dict:
    """Build the weekly report payload for one window.

    ``start``/``end`` win over ``days``: the dashboard sends an explicit window
    so that the report always matches what is on screen.
    """
    end = _max_date(conn, end)
    if not end:
        return {"period": {}, "top_issues": [], "improved": [], "watchlist": [], "kpis": {}}
    if not start:
        start = _shift(end, -(days - 1))

    span = (datetime.strptime(end, "%Y-%m-%d") - datetime.strptime(start, "%Y-%m-%d")).days + 1
    prev_end = _shift(start, -1)
    prev_start = _shift(prev_end, -(span - 1))

    labels = aspect_labels(conn)
    current = {
        r["aspect"]: r
        for r in aggregate.aspect_summary(conn, product_id=product_id, start=start, end=end,
                                          with_evidence=False)
    }
    previous = {
        r["aspect"]: r
        for r in aggregate.aspect_summary(conn, product_id=product_id, start=prev_start,
                                          end=prev_end, with_evidence=False)
    }

    def _rate(aspect: str) -> float:
        return float(previous.get(aspect, {}).get("neg_rate", 0.0) or 0.0)

    def negative_evidence(aspect: str, limit: int = 3) -> list:
        """Verbatim quotes that are actually negative.

        ``aggregate.sample_evidence`` sorts by severity without filtering
        sentiment, which can surface positive lines such as "日期很新鲜".
        A weekly *issue* must be backed by complaints, so keep only negative
        mentions (fall back to neutral only if no negative quote exists).
        """
        rows = aggregate.sample_evidence(conn, aspect, product_id, start, end, limit=50)
        neg = [r for r in rows if r.get("sentiment") == "negative" and not _looks_positive(r.get("evidence"))]
        picked = neg[:limit]
        if len(picked) < limit:
            extra = [
                r for r in rows
                if r.get("sentiment") == "neutral" and not _looks_positive(r.get("evidence")) and r not in picked
            ]
            picked += extra[: limit - len(picked)]
        return picked

    # A "problem" must be driven by complaints, not by a huge volume of mostly
    # positive mentions. Rank by negative volume x negative rate; risk_score is
    # shown as context but no longer decides the Top-3.
    for row in current.values():
        row["neg_mentions"] = int(row.get("neg_count") or 0)
    ranked = sorted(
        current.values(),
        key=lambda r: (
            -(r["neg_mentions"] * r["neg_rate"]),
            -r["neg_rate"],
            -r["neg_mentions"],
        ),
    )
    ranked = [r for r in ranked if r["neg_mentions"] > 0]

    top_issues = []
    for rank, row in enumerate(ranked[:top_n], start=1):
        aspect = row["aspect"]
        label_zh = labels.get(aspect, aspect)
        prev_rate = _rate(aspect)
        delta = round(row["neg_rate"] - prev_rate, 4)
        play = ACTION_PLAYBOOK.get(aspect, DEFAULT_PLAYBOOK)
        evidence = negative_evidence(aspect, limit=3)
        for item in evidence:
            item["label_zh"] = label_zh
        top_issues.append(
            {
                "rank": rank,
                "aspect": aspect,
                "label_zh": label_zh,
                "mentions": row["mention_count"],
                "neg_count": row["neg_count"],
                "neg_rate": row["neg_rate"],
                "prev_neg_rate": prev_rate,
                "delta_neg_rate": delta,
                "avg_severity": row["avg_severity"],
                "max_severity": row["max_severity"],
                "risk_score": row["risk_score"],
                "actionable_count": row["actionable_count"],
                "priority": _priority(row["risk_score"], delta),
                "headline": (
                    f"{label_zh}：本期 {row['mention_count']} 条提及，"
                    f"差评率 {row['neg_rate']:.1%}（环比 {delta:+.1%}），"
                    f"平均严重度 {row['avg_severity']:.2f}，风险分 {row['risk_score']:.1f}"
                ),
                "evidence": evidence,
                "action": play["action"],
                "owner": play["owner"],
                "action_priority": play["priority"],
            }
        )

    improved = []
    for aspect, row in current.items():
        prev_rate = _rate(aspect)
        improved.append(
            {
                "aspect": aspect,
                "label_zh": labels.get(aspect, aspect),
                "mentions": row["mention_count"],
                "neg_rate": row["neg_rate"],
                "prev_neg_rate": prev_rate,
                "delta_neg_rate": round(row["neg_rate"] - prev_rate, 4),
            }
        )
    improved = [i for i in improved if i["delta_neg_rate"] < 0]
    improved.sort(key=lambda i: i["delta_neg_rate"])

    min_reviews = 5 if product_id != ALL else 20
    watchlist = [
        p for p in aggregate.product_scorecard(conn, start=start, end=end, limit=500)
        if (p["review_count"] or 0) >= min_reviews
    ]
    if product_id != ALL:
        watchlist = [p for p in watchlist if p["product_id"] == product_id]
    watchlist = sorted(watchlist, key=lambda p: -p["risk_score"])[:5]
    for p in watchlist:
        p["top_negative_aspects"] = [
            dict(a, label_zh=labels.get(a["aspect"], a["aspect"]))
            for a in p.get("top_negative_aspects", [])
        ]

    return {
        "period": {
            "start": start,
            "end": end,
            "days": span,
            "prev_start": prev_start,
            "prev_end": prev_end,
            "product_id": product_id or ALL,
        },
        "kpis": kpis or {},
        "top_issues": top_issues,
        "improved": improved[:3],
        "watchlist": watchlist,
        "alerts": aggregate.alerts(conn, product_id=product_id),
        "generated_by": "rule-v1 + deterministic aggregation (no LLM call)",
    }


def render_markdown(report: dict) -> str:
    """Plain-text weekly report — mirrors what the dashboard renders."""
    period = report.get("period", {})
    lines = [
        "# 中药电商评论 · 运营周报",
        "",
        f"- 统计区间：{period.get('start')} ~ {period.get('end')}（{period.get('days')} 天）",
        f"- 环比基准：{period.get('prev_start')} ~ {period.get('prev_end')}",
        f"- 商品范围：{'全部商品' if period.get('product_id') == ALL else period.get('product_id')}",
        "",
        "## 本期三大问题",
        "",
    ]
    for issue in report.get("top_issues", []):
        lines.append(
            f"{issue['rank']}. [{issue['priority']}] {issue['label_zh']} — {issue['headline']}"
        )
        lines.append(f"   - 建议动作：{issue['action']}（责任：{issue['owner']}）")
        for item in issue.get("evidence", []):
            lines.append(f"   - 原文佐证：『{item['evidence']}』（严重度 {item['severity']}）")
        lines.append("")
    if report.get("improved"):
        lines += ["## 环比改善", ""]
        for item in report["improved"]:
            lines.append(
                f"- {item['label_zh']}：差评率 {item['neg_rate']:.1%} "
                f"（较上期 {item['delta_neg_rate']:+.1%}）"
            )
        lines.append("")
    if report.get("watchlist"):
        lines += ["## 重点观察商品", "", "| 商品 ID | 评论数 | 平均评分 | 差评率 | 风险分 |",
                  "|---|---:|---:|---:|---:|"]
        for p in report["watchlist"]:
            lines.append(
                f"| {p['product_id']} | {p['review_count']} | {p['avg_rating']:.2f} | "
                f"{p['neg_rate']:.1%} | {p['risk_score']:.1f} |"
            )
    return "\n".join(lines)
