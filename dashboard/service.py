"""Read-only data service for the dashboard.

The dashboard never writes to the warehouse: it reuses the aggregation layer
already built in :mod:`chm.aggregate` (product x aspect x day roll-ups, risk
scores, alerts) and adds the few queries a UI needs on top of it:

* KPI header with a same-length previous-window delta,
* aspect x sentiment matrix (heat-map) with severity histogram,
* arbitrary-granularity trend series (day / week / month),
* evidence drill-down that joins a mention back to the full review text,
* automatic weekly report (:mod:`weekly`).

Every function takes an open ``sqlite3.Connection`` (``row_factory = Row``).
"""

from __future__ import annotations

import os
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable

# Locate the data-engineering package regardless of where this folder is
# checked out (repo root, chm_sentiment/ sibling, or a custom CHM_PYTHON_PATH).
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

try:                                  # works both as package and as script
    from .weekly import build_weekly_report
except ImportError:                   # pragma: no cover - script mode
    from weekly import build_weekly_report

ALL = config.ALL_PRODUCTS

# --------------------------------------------------------------------------
# Static identity block — rendered in the UI header/footer so every screenshot
# taken from the dashboard already carries the course/team attribution.
# --------------------------------------------------------------------------
ABOUT = {
    "project": "E-commerce Review Insight and Automated Weekly Operations Reporting System",
    "project_zh": "电商评论洞察与周报自动化系统",
    "subtitle": "A Case Study on Chinese Herbal Medicine E-commerce Reviews",
    "report": "MIS2001 Intermediate Report — Prototype",
    "course": "MIS2001 26Fall · Management Information Systems",
    "instructor": "Prof. J. Leon Zhao — Chair Professor of Information Systems, "
                  "Director of Center on Blockchain and Intelligent Technology, "
                  "School of Management and Economics, CUHK (Shenzhen)",
    "team": [
        {"name": "卢怡冰", "sid": "124020298", "role": "Project Management"},
        {"name": "项翌轩", "sid": "123090659", "role": "Data Engineering"},
        {"name": "叶晶菁", "sid": "326010004", "role": "LLM Engineering"},
        {"name": "羊翊宁", "sid": "123020304", "role": "Front End & Visualisation"},
    ],
    "dataset": {
        "name": "Chinese-Herbal-Medicine-Sentiment",
        "publisher": "OpenModels",
        "url": "https://huggingface.co/datasets/OpenModels/Chinese-Herbal-Medicine-Sentiment",
        "license": "MIT",
        "format": "parquet",
    },
}

WINDOWS = [
    {"key": "30d", "label": "近 30 天", "days": 30},
    {"key": "90d", "label": "近 90 天", "days": 90},
    {"key": "365d", "label": "近 12 个月", "days": 365},
    {"key": "all", "label": "全部时间", "days": None},
]

_GRANULARITY = {
    "day": "m.stat_date",
    # Monday-anchored week start, so weekly buckets are directly comparable.
    "week": "date(m.stat_date, '-' || ((strftime('%w', m.stat_date) + 6) % 7) || ' days')",
    "month": "substr(m.stat_date, 1, 7)",
}


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def _clause(product_id, start, end, date_col: str = "review_date") -> "tuple[str, list]":
    clauses, params = [], []
    if product_id and product_id != ALL:
        clauses.append("product_id = ?")
        params.append(product_id)
    if start:
        clauses.append(f"{date_col} >= ?")
        params.append(start)
    if end:
        clauses.append(f"{date_col} <= ?")
        params.append(end)
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def previous_window(start, end):
    """Same-length window immediately before [start, end]."""
    if not (start and end):
        return None, None
    span = (datetime.strptime(end, "%Y-%m-%d") - datetime.strptime(start, "%Y-%m-%d")).days + 1
    prev_end = (datetime.strptime(start, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    prev_start = (datetime.strptime(prev_end, "%Y-%m-%d")
                  - timedelta(days=span - 1)).strftime("%Y-%m-%d")
    return prev_start, prev_end


def aspect_meta(conn) -> "list[dict]":
    """Aspect taxonomy (key, Chinese label, category) in display order."""
    return [
        dict(r) for r in conn.execute(
            "SELECT aspect_key, label_zh, label_en, category, sort_order "
            "FROM aspects ORDER BY sort_order"
        ).fetchall()
    ]


def date_range(conn) -> dict:
    row = conn.execute(
        "SELECT MIN(review_date) AS first_date, MAX(review_date) AS last_date FROM reviews"
    ).fetchone()
    return {"first_date": row["first_date"], "last_date": row["last_date"]} if row else {}


def window_from_preset(conn, preset: str) -> "tuple[str | None, str | None]":
    rng = date_range(conn)
    last = rng.get("last_date")
    if not last:
        return None, None
    spec = next((w for w in WINDOWS if w["key"] == preset), None)
    if spec is None or spec["days"] is None:
        return None, None
    last_day = datetime.strptime(last, "%Y-%m-%d")
    start = (last_day - timedelta(days=spec["days"] - 1)).strftime("%Y-%m-%d")
    return start, last


# --------------------------------------------------------------------------
# payload builders
# --------------------------------------------------------------------------
def get_meta(conn, db_path: str) -> dict:
    rng = date_range(conn)
    last = rng.get("last_date")
    windows = []
    for spec in WINDOWS:
        if spec["days"] and last:
            start = (datetime.strptime(last, "%Y-%m-%d")
                     - timedelta(days=spec["days"] - 1)).strftime("%Y-%m-%d")
        else:
            start = rng.get("first_date")
        windows.append({**spec, "start": start, "end": last})

    products = [
        dict(r) for r in conn.execute(
            "SELECT product_id, review_count, ROUND(avg_rating, 2) AS avg_rating, "
            "ROUND(neg_rate, 4) AS neg_rate FROM products "
            "ORDER BY review_count DESC LIMIT 300"
        ).fetchall()
    ]
    return {
        "about": ABOUT,
        "date_range": rng,
        "windows": windows,
        "aspects": aspect_meta(conn),
        "products": products,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "extractor": "rule-v1",
        "db_path": str(db_path),
    }


def _window_stats(conn, product_id, start, end) -> dict:
    where, params = _clause(product_id, start, end)
    row = conn.execute(
        "SELECT COUNT(*) AS reviews, COUNT(DISTINCT product_id) AS products, "
        "       AVG(rating) AS avg_rating, "
        "       SUM(CASE WHEN sentiment = 'negative' THEN 1 ELSE 0 END) AS neg_reviews, "
        "       SUM(CASE WHEN sentiment = 'positive' THEN 1 ELSE 0 END) AS pos_reviews, "
        "       SUM(CASE WHEN sentiment = 'neutral' THEN 1 ELSE 0 END) AS neu_reviews, "
        "       SUM(is_informative) AS informative "
        "  FROM reviews" + where,
        params,
    ).fetchone()
    stats = dict(row) if row else {}
    stats["neg_rate"] = (stats["neg_reviews"] / stats["reviews"]) if stats.get("reviews") else 0.0
    stats["avg_rating"] = round(stats.get("avg_rating") or 0.0, 3)

    m_where, m_params = _clause(product_id, start, end)
    mrow = conn.execute(
        "SELECT COUNT(*) AS mentions, "
        "       SUM(CASE WHEN sentiment = 'negative' THEN 1 ELSE 0 END) AS neg_mentions, "
        "       SUM(actionable) AS actionable, AVG(severity) AS avg_severity "
        "  FROM aspect_mentions" + m_where,
        m_params,
    ).fetchone()
    mentions = dict(mrow) if mrow else {}
    stats.update(
        {
            "mentions": mentions.get("mentions") or 0,
            "neg_mentions": mentions.get("neg_mentions") or 0,
            "actionable": int(mentions.get("actionable") or 0),
            "avg_severity": round(mentions.get("avg_severity") or 0.0, 3),
        }
    )
    return stats


def get_overview(conn, product_id=ALL, start=None, end=None) -> dict:
    """KPI header: current window + delta against the previous equal window."""
    cur = _window_stats(conn, product_id, start, end)
    prev_start, prev_end = previous_window(start, end)
    prev = _window_stats(conn, product_id, prev_start, prev_end) if prev_start else None

    def delta(key):
        if not prev:
            return None
        return round((cur.get(key) or 0) - (prev.get(key) or 0), 4)

    return {
        "window": {"product_id": product_id or ALL, "start": start, "end": end,
                   "prev_start": prev_start, "prev_end": prev_end},
        "current": cur,
        "previous": prev,
        "delta": {k: delta(k) for k in
                  ("reviews", "neg_rate", "avg_rating", "mentions", "neg_mentions")},
    }


def _severity_histogram(conn, product_id, start, end) -> dict:
    where, params = _clause(product_id, start, end)
    rows = conn.execute(
        "SELECT aspect, severity, COUNT(*) AS c FROM aspect_mentions"
        + where + " GROUP BY aspect, severity",
        params,
    ).fetchall()
    out: dict = {}
    for row in rows:
        out.setdefault(row["aspect"], {str(i): 0 for i in range(1, 6)})
        out[row["aspect"]][str(row["severity"])] = row["c"]
    return out


def get_aspects(conn, product_id=ALL, start=None, end=None) -> dict:
    """Aspect leaderboard + sentiment matrix + severity histogram."""
    rows = aggregate.aspect_summary(conn, product_id=product_id, start=start, end=end)
    labels = {a["aspect_key"]: a for a in aspect_meta(conn)}
    hist = _severity_histogram(conn, product_id, start, end)
    items = []
    for row in rows:
        key = row["aspect"]
        meta = labels.get(key, {})
        items.append(
            {
                **row,
                "label_zh": meta.get("label_zh", key),
                "category": meta.get("category", "product"),
                "severity_hist": hist.get(key, {}),
                "pos_rate": (row["pos_count"] / row["mention_count"]) if row["mention_count"] else 0.0,
                "neu_rate": (row["neu_count"] / row["mention_count"]) if row["mention_count"] else 0.0,
            }
        )
    return {"items": items, "window": {"product_id": product_id or ALL,
                                       "start": start, "end": end}}


def get_trend(conn, product_id=ALL, start=None, end=None, gran="week",
              aspects: "Iterable[str] | None" = None) -> dict:
    """Time series for every aspect (from the materialised daily roll-up)."""
    bucket = _GRANULARITY.get(gran, _GRANULARITY["week"])
    params: list = [product_id or ALL]
    sql = (
        f"SELECT {bucket} AS bucket, aspect, "
        "       SUM(mention_count) AS mentions, SUM(pos_count) AS pos_count, "
        "       SUM(neu_count) AS neu_count, SUM(neg_count) AS neg_count, "
        "       SUM(neg_count) * 1.0 / SUM(mention_count) AS neg_rate, "
        "       SUM(avg_severity * mention_count) / SUM(mention_count) AS avg_severity, "
        "       MAX(max_severity) AS max_severity, SUM(actionable_count) AS actionable "
        "  FROM aspect_daily_stats m WHERE product_id = ?"
    )
    if start:
        sql += " AND stat_date >= ?"
        params.append(start)
    if end:
        sql += " AND stat_date <= ?"
        params.append(end)
    sql += " GROUP BY bucket, aspect ORDER BY bucket, aspect"

    series: dict = {}
    buckets: list = []
    for row in conn.execute(sql, params).fetchall():
        b = row["bucket"]
        if b not in buckets:
            buckets.append(b)
        series.setdefault(row["aspect"], {})[b] = {
            "mentions": row["mentions"],
            "neg_count": row["neg_count"],
            "neg_rate": round(row["neg_rate"] or 0.0, 4),
            "avg_severity": round(row["avg_severity"] or 0.0, 3),
            "actionable": row["actionable"],
        }

    if aspects:
        wanted = [a for a in aspects if a in series]
        series = {k: v for k, v in series.items() if k in wanted}
        order = wanted
    else:
        order = [a["aspect_key"] for a in aspect_meta(conn)]

    return {
        "gran": gran,
        "buckets": buckets,
        "order": [a for a in order if a in series],
        "series": series,
        "window": {"product_id": product_id or ALL, "start": start, "end": end},
    }


def get_volume(conn, product_id=ALL, start=None, end=None, gran="week") -> dict:
    """Review volume / rating series for the whole selection."""
    bucket = _GRANULARITY.get(gran, _GRANULARITY["week"]).replace("m.stat_date", "p.stat_date")
    params: list = [product_id or ALL]
    sql = (
        f"SELECT {bucket} AS bucket, SUM(review_count) AS reviews, "
        "       SUM(neg_count) AS neg_count, SUM(pos_count) AS pos_count, "
        "       SUM(neu_count) AS neu_count, SUM(informative_count) AS informative, "
        "       SUM(avg_rating * review_count) / SUM(review_count) AS avg_rating, "
        "       SUM(neg_count) * 1.0 / SUM(review_count) AS neg_rate "
        "  FROM product_daily_stats p WHERE product_id = ?"
    )
    if start:
        sql += " AND stat_date >= ?"
        params.append(start)
    if end:
        sql += " AND stat_date <= ?"
        params.append(end)
    sql += " GROUP BY bucket ORDER BY bucket"
    rows = [
        {
            "bucket": r["bucket"],
            "reviews": r["reviews"],
            "neg_count": r["neg_count"],
            "neg_rate": round(r["neg_rate"] or 0.0, 4),
            "avg_rating": round(r["avg_rating"] or 0.0, 3),
        }
        for r in conn.execute(sql, params).fetchall()
    ]
    return {"gran": gran, "rows": rows,
            "window": {"product_id": product_id or ALL, "start": start, "end": end}}


def get_compare(conn, product_id=ALL, days=30, end=None) -> dict:
    """Current window vs the previous window of equal length, per aspect."""
    rows = aggregate.compare_windows(conn, days=days, product_id=product_id, end=end)
    labels = {a["aspect_key"]: a["label_zh"] for a in aspect_meta(conn)}
    for row in rows:
        row["label_zh"] = labels.get(row["aspect"], row["aspect"])
    return {"days": days, "items": rows,
            "window": {"product_id": product_id or ALL, "end": end}}


def get_alerts(conn, product_id=ALL, days=30) -> dict:
    rows = aggregate.alerts(conn, product_id=product_id, days=days)
    labels = {a["aspect_key"]: a["label_zh"] for a in aspect_meta(conn)}
    for row in rows:
        row["label_zh"] = labels.get(row["aspect"], row["aspect"])
    return {"days": days, "items": rows,
            "window": {"product_id": product_id or ALL}}


def get_products(conn, start=None, end=None, limit=60) -> dict:
    rows = aggregate.product_scorecard(conn, start=start, end=end, limit=limit)
    labels = {a["aspect_key"]: a["label_zh"] for a in aspect_meta(conn)}
    for row in rows:
        row["top_negative_aspects"] = [
            dict(a, label_zh=labels.get(a["aspect"], a["aspect"]))
            for a in row.get("top_negative_aspects", [])
        ]
    return {"items": rows, "window": {"start": start, "end": end}}


def get_evidence(conn, product_id=ALL, start=None, end=None, aspect=None,
                 sentiment=None, min_severity=1, q=None, limit=20, offset=0) -> dict:
    """Drill-down: one mention per row, joined back to the full review text."""
    clauses, params = [], []
    if product_id and product_id != ALL:
        clauses.append("m.product_id = ?")
        params.append(product_id)
    if start:
        clauses.append("m.review_date >= ?")
        params.append(start)
    if end:
        clauses.append("m.review_date <= ?")
        params.append(end)
    if aspect:
        clauses.append("m.aspect = ?")
        params.append(aspect)
    if sentiment:
        clauses.append("m.sentiment = ?")
        params.append(sentiment)
    if min_severity and int(min_severity) > 1:
        clauses.append("m.severity >= ?")
        params.append(int(min_severity))
    if q:
        clauses.append("(m.evidence LIKE ? OR r.review_text LIKE ?)")
        params.extend([f"%{q}%", f"%{q}%"])
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""

    total = conn.execute(
        "SELECT COUNT(*) AS c FROM aspect_mentions m JOIN reviews r ON r.id = m.review_id" + where,
        params,
    ).fetchone()["c"]

    rows = conn.execute(
        "SELECT m.id, m.aspect, m.sentiment, m.severity, m.evidence, m.actionable, "
        "       m.product_id, m.review_date, m.extractor, r.id AS review_id, "
        "       r.rating, r.review_text, r.review_text_raw "
        "  FROM aspect_mentions m JOIN reviews r ON r.id = m.review_id"
        + where
        + " ORDER BY m.severity DESC, m.review_date DESC, m.id DESC "
          " LIMIT ? OFFSET ?",
        params + [int(limit), int(offset)],
    ).fetchall()

    labels = {a["aspect_key"]: a["label_zh"] for a in aspect_meta(conn)}
    items = [dict(r, label_zh=labels.get(r["aspect"], r["aspect"])) for r in rows]
    return {
        "items": items,
        "total": total,
        "offset": int(offset),
        "limit": int(limit),
        "filters": {"product_id": product_id or ALL, "start": start, "end": end,
                    "aspect": aspect, "sentiment": sentiment,
                    "min_severity": int(min_severity), "q": q or ""},
    }


def get_weekly(conn, product_id=ALL, start=None, end=None, days=7) -> dict:
    """Automatic weekly operations report."""
    kpis = get_overview(conn, product_id, start, end)
    return build_weekly_report(conn, product_id=product_id, start=start, end=end,
                               days=days, kpis=kpis)
