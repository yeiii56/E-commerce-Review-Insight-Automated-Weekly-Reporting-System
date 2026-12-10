"""Aggregation logic: materialised daily stats, summaries, trends, alerts.

Scoring model
-------------
``risk_score`` (0-100) combines three signals so that a single loud
complaint cannot outrank a systematic problem:

    risk = 100 * neg_rate * (avg_severity / 5) * volume_weight
    volume_weight = min(1, log10(1 + mentions) / log10(1 + 30))

The volume weight saturates at 30 mentions (config.VOLUME_SATURATION), so
30 mentions count "fully" while 3 mentions only count ~35%.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta
from typing import Sequence

from .config import (
    ALERT_MIN_MENTIONS, ALERT_NEG_RATE, ALERT_SEVERITY, ALERT_SPIKE_DELTA,
    ALL_PRODUCTS, DEFAULT_RECENT_DAYS, VOLUME_SATURATION,
)

log = logging.getLogger(__name__)


def risk_score(neg_rate: float, avg_severity: float, mentions: int) -> float:
    """0-100 risk score; see module docstring."""
    volume = min(
        1.0, math.log10(1 + max(mentions, 0)) / math.log10(1 + VOLUME_SATURATION)
    )
    return round(100.0 * max(neg_rate or 0.0, 0.0) * ((avg_severity or 0.0) / 5.0) * volume, 2)


def _where(
    product_id: "str | None",
    start: "str | None",
    end: "str | None",
    date_col: str = "review_date",
) -> "tuple[str, list]":
    clauses: list[str] = []
    params: list = []
    if product_id and product_id != ALL_PRODUCTS:
        clauses.append("product_id = ?")
        params.append(product_id)
    if start:
        clauses.append(f"{date_col} >= ?")
        params.append(start)
    if end:
        clauses.append(f"{date_col} <= ?")
        params.append(end)
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def build_daily_stats(conn, start: "str | None" = None, end: "str | None" = None) -> dict:
    """Rebuild product_daily_stats and aspect_daily_stats.

    Both tables also get a cross-product roll-up row keyed ``__ALL__``.
    """
    where, params = _where(None, start, end)
    conn.execute("DELETE FROM product_daily_stats")
    conn.execute("DELETE FROM aspect_daily_stats")

    conn.execute(
        """
        INSERT INTO product_daily_stats
        SELECT product_id, review_date, COUNT(*), SUM(is_informative),
               AVG(rating),
               SUM(CASE WHEN sentiment = 'positive' THEN 1 ELSE 0 END),
               SUM(CASE WHEN sentiment = 'neutral'  THEN 1 ELSE 0 END),
               SUM(CASE WHEN sentiment = 'negative' THEN 1 ELSE 0 END),
               SUM(CASE WHEN sentiment = 'negative' THEN 1 ELSE 0 END) * 1.0 / COUNT(*)
          FROM reviews
        """
        + where
        + """
         GROUP BY product_id, review_date
    """,
        params,
    )
    conn.execute(
        """
        INSERT INTO product_daily_stats
        SELECT '"""
        + ALL_PRODUCTS
        + """', review_date, COUNT(*), SUM(is_informative),
               AVG(rating),
               SUM(CASE WHEN sentiment = 'positive' THEN 1 ELSE 0 END),
               SUM(CASE WHEN sentiment = 'neutral'  THEN 1 ELSE 0 END),
               SUM(CASE WHEN sentiment = 'negative' THEN 1 ELSE 0 END),
               SUM(CASE WHEN sentiment = 'negative' THEN 1 ELSE 0 END) * 1.0 / COUNT(*)
          FROM reviews
        """
        + where
        + """
         GROUP BY review_date
    """,
        params,
    )

    rows = [
        _stat_row(dict(r))
        for r in conn.execute(
            """
        SELECT review_date     AS stat_date,
               product_id,
               aspect,
               COUNT(*)        AS mention_count,
               SUM(CASE WHEN sentiment = 'positive' THEN 1 ELSE 0 END) AS pos_count,
               SUM(CASE WHEN sentiment = 'neutral'  THEN 1 ELSE 0 END) AS neu_count,
               SUM(CASE WHEN sentiment = 'negative' THEN 1 ELSE 0 END) AS neg_count,
               AVG(severity)   AS avg_severity,
               MAX(severity)   AS max_severity,
               SUM(actionable) AS actionable_count
          FROM aspect_mentions
        """
            + where
            + """
         GROUP BY review_date, product_id, aspect
    """,
            params,
        ).fetchall()
    ]
    rows.extend(_rolled_up(rows))
    conn.executemany(
        """
        INSERT OR REPLACE INTO aspect_daily_stats
            (stat_date, product_id, aspect, mention_count, pos_count, neu_count,
             neg_count, neg_rate, avg_severity, max_severity, actionable_count,
             risk_score)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
    """,
        rows,
    )
    conn.commit()

    counts = {
        "product_days": _count(conn, "product_daily_stats"),
        "aspect_days": _count(conn, "aspect_daily_stats"),
    }
    log.info("daily stats rebuilt: %s", counts)
    return counts


def _stat_row(row: dict) -> tuple:
    mentions = row["mention_count"] or 0
    neg_rate = (row["neg_count"] / mentions) if mentions else 0.0
    avg_severity = row["avg_severity"] or 0.0
    return (
        row["stat_date"],
        row["product_id"],
        row["aspect"],
        mentions,
        row["pos_count"],
        row["neu_count"],
        row["neg_count"],
        round(neg_rate, 4),
        round(avg_severity, 3),
        int(row["max_severity"] or 0),
        int(row["actionable_count"] or 0),
        risk_score(neg_rate, avg_severity, mentions),
    )


def _rolled_up(rows: "Sequence[tuple]") -> "list[tuple]":
    """Collapse per-product rows into cross-product (__ALL__) rows."""
    acc: dict = {}
    for row in rows:
        key = (row[0], row[2])                       # (stat_date, aspect)
        cur = acc.setdefault(key, [0, 0, 0, 0, 0.0, 0, 0])
        cur[0] += row[3]                             # mentions
        cur[1] += row[4]                             # positive
        cur[2] += row[5]                             # neutral
        cur[3] += row[6]                             # negative
        cur[4] += (row[8] or 0.0) * row[3]           # severity, weighted
        cur[5] = max(cur[5], row[9])                 # max severity
        cur[6] += row[10]                            # actionable

    out: list[tuple] = []
    for (stat_date, aspect), value in acc.items():
        mentions = value[0]
        avg_severity = (value[4] / mentions) if mentions else 0.0
        neg_rate = (value[3] / mentions) if mentions else 0.0
        out.append(
            (
                stat_date, ALL_PRODUCTS, aspect, mentions,
                value[1], value[2], value[3],
                round(neg_rate, 4), round(avg_severity, 3), value[5], value[6],
                risk_score(neg_rate, avg_severity, mentions),
            )
        )
    return out


def _count(conn, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def aspect_summary(
    conn,
    product_id: "str | None" = None,
    start: "str | None" = None,
    end: "str | None" = None,
    with_evidence: bool = True,
) -> "list[dict]":
    """Aspect leaderboard with sentiment mix, severity and risk score."""
    where, params = _where(product_id, start, end)
    rows = conn.execute(
        """
        SELECT aspect,
               COUNT(*) AS mention_count,
               SUM(CASE WHEN sentiment = 'positive' THEN 1 ELSE 0 END) AS pos_count,
               SUM(CASE WHEN sentiment = 'neutral'  THEN 1 ELSE 0 END) AS neu_count,
               SUM(CASE WHEN sentiment = 'negative' THEN 1 ELSE 0 END) AS neg_count,
               AVG(severity) AS avg_severity,
               MAX(severity) AS max_severity,
               SUM(actionable) AS actionable_count
          FROM aspect_mentions
        """
        + where
        + """
         GROUP BY aspect
    """,
        params,
    ).fetchall()

    order = {key: i for i, key in enumerate(_aspect_order(conn))}
    out: list[dict] = []
    for row in rows:
        item = dict(row)
        mentions = item["mention_count"] or 0
        neg_rate = (item["neg_count"] / mentions) if mentions else 0.0
        item["neg_rate"] = round(neg_rate, 4)
        item["avg_severity"] = round(item["avg_severity"] or 0.0, 3)
        item["risk_score"] = risk_score(neg_rate, item["avg_severity"], mentions)
        if with_evidence:
            item["evidence"] = sample_evidence(
                conn, item["aspect"], product_id, start, end, limit=3
            )
        out.append(item)
    out.sort(key=lambda r: (-r["risk_score"], order.get(r["aspect"], 99)))
    return out


def _aspect_order(conn) -> "list[str]":
    return [r[0] for r in conn.execute(
        "SELECT aspect_key FROM aspects ORDER BY sort_order"
    ).fetchall()]


def sample_evidence(
    conn,
    aspect: str,
    product_id: "str | None" = None,
    start: "str | None" = None,
    end: "str | None" = None,
    limit: int = 3,
) -> "list[dict]":
    """Highest-severity verbatim quotes for one aspect."""
    where, params = _where(product_id, start, end)
    sql = (
        """
        SELECT sentiment, severity, evidence, product_id, review_date
          FROM aspect_mentions
        """
        + where
        + (" AND aspect = ?" if where else " WHERE aspect = ?")
        + """
         ORDER BY severity DESC, id
         LIMIT ?
    """
    )
    return [
        dict(r) for r in conn.execute(sql, params + [aspect, limit]).fetchall()
    ]


def product_scorecard(
    conn, start: "str | None" = None, end: "str | None" = None, limit: int = 20
) -> "list[dict]":
    """Per-product health: volume, rating, risk and worst aspects."""
    where, params = _where(None, start, end, date_col="r.review_date")
    rows = conn.execute(
        """
        SELECT r.product_id,
               COUNT(*)                                                  AS review_count,
               AVG(r.rating)                                             AS avg_rating,
               SUM(CASE WHEN r.sentiment = 'negative' THEN 1 ELSE 0 END) AS neg_count,
               SUM(CASE WHEN r.sentiment = 'negative' THEN 1 ELSE 0 END) * 1.0
                   / COUNT(*)                                            AS neg_rate
          FROM reviews r
        """
        + where
        + """
         GROUP BY r.product_id
         ORDER BY neg_rate DESC, review_count DESC
         LIMIT ?
    """,
        params + [limit],
    ).fetchall()

    date_clause = _date_clause(start, end)
    date_params = _date_params(start, end)
    out: list[dict] = []
    for row in rows:
        item = dict(row)
        item["avg_rating"] = round(item["avg_rating"] or 0.0, 3)
        item["neg_rate"] = round(item["neg_rate"] or 0.0, 4)
        aspects = [
            {"aspect": r["aspect"], "mentions": r["mentions"],
             "neg_count": r["neg_count"],
             "avg_severity": round(r["avg_severity"] or 0.0, 3)}
            for r in conn.execute(
                """
            SELECT aspect, COUNT(*) AS mentions,
                   SUM(CASE WHEN sentiment = 'negative' THEN 1 ELSE 0 END) AS neg_count,
                   AVG(severity) AS avg_severity
              FROM aspect_mentions
             WHERE product_id = ?
            """
                + date_clause
                + """
             GROUP BY aspect
             ORDER BY neg_count DESC
             LIMIT 3
        """,
                [item["product_id"]] + date_params,
            ).fetchall()
        ]
        mentions = sum(a["mentions"] for a in aspects)
        avg_severity = (
            sum(a["avg_severity"] * a["mentions"] for a in aspects) / mentions
            if mentions
            else 0.0
        )
        item["top_negative_aspects"] = aspects
        item["risk_score"] = risk_score(item["neg_rate"], avg_severity, mentions)
        out.append(item)
    return out


def _date_clause(start: "str | None", end: "str | None") -> str:
    if start and end:
        return " AND review_date BETWEEN ? AND ?"
    if start:
        return " AND review_date >= ?"
    if end:
        return " AND review_date <= ?"
    return ""


def _date_params(start: "str | None", end: "str | None") -> list:
    return [value for value in (start, end) if value]


def trend(
    conn,
    aspect: "str | None" = None,
    product_id: "str | None" = None,
    start: "str | None" = None,
    end: "str | None" = None,
) -> "list[dict]":
    """Daily series from the materialised aspect_daily_stats table."""
    params: list = [product_id or ALL_PRODUCTS]
    sql = (
        "SELECT stat_date, aspect, mention_count, neg_count, neg_rate, "
        "avg_severity, risk_score FROM aspect_daily_stats WHERE product_id = ?"
    )
    if aspect:
        sql += " AND aspect = ?"
        params.append(aspect)
    if start:
        sql += " AND stat_date >= ?"
        params.append(start)
    if end:
        sql += " AND stat_date <= ?"
        params.append(end)
    sql += " ORDER BY stat_date, aspect"
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def compare_windows(
    conn, days: int = DEFAULT_RECENT_DAYS, product_id: "str | None" = None,
    end: "str | None" = None,
) -> "list[dict]":
    """Current window vs the previous window of the same length, per aspect."""
    end = end or _max_date(conn)
    if not end:
        return []

    def window(a: str, b: str) -> "dict[str, dict]":
        rows = conn.execute(
            """
            SELECT aspect,
                   SUM(mention_count) AS mentions,
                   SUM(neg_count)     AS neg_count,
                   AVG(avg_severity)  AS avg_severity
              FROM aspect_daily_stats
             WHERE product_id = ? AND stat_date BETWEEN ? AND ?
             GROUP BY aspect
        """,
            [product_id or ALL_PRODUCTS, a, b],
        ).fetchall()
        return {r["aspect"]: dict(r) for r in rows}

    current_start = _shift(end, -(days - 1))
    previous_end = _shift(current_start, -1)
    previous_start = _shift(previous_end, -(days - 1))
    current = window(current_start, end)
    previous = window(previous_start, previous_end)

    out: list[dict] = []
    for aspect, cur in current.items():
        prev = previous.get(aspect, {})
        cur_mentions = cur["mentions"] or 0
        prev_mentions = prev.get("mentions") or 0
        cur_neg_rate = (cur["neg_count"] / cur_mentions) if cur_mentions else 0.0
        prev_neg_rate = (prev.get("neg_count", 0) / prev_mentions) if prev_mentions else 0.0
        avg_severity = cur["avg_severity"] or 0.0
        out.append(
            {
                "aspect": aspect,
                "mentions": cur_mentions,
                "prev_mentions": prev_mentions,
                "neg_rate": round(cur_neg_rate, 4),
                "prev_neg_rate": round(prev_neg_rate, 4),
                "delta_neg_rate": round(cur_neg_rate - prev_neg_rate, 4),
                "avg_severity": round(avg_severity, 3),
                "risk_score": risk_score(cur_neg_rate, avg_severity, cur_mentions),
            }
        )
    out.sort(key=lambda r: -r["delta_neg_rate"])
    return out


def _max_date(conn) -> "str | None":
    row = conn.execute("SELECT MAX(stat_date) FROM aspect_daily_stats").fetchone()
    return row[0] if row else None


def _shift(date: str, days: int) -> str:
    return (datetime.strptime(date, "%Y-%m-%d") + timedelta(days=days)).strftime("%Y-%m-%d")


def alerts(
    conn,
    min_mentions: int = ALERT_MIN_MENTIONS,
    neg_rate: float = ALERT_NEG_RATE,
    severity: float = ALERT_SEVERITY,
    days: int = DEFAULT_RECENT_DAYS,
    product_id: "str | None" = None,
) -> "list[dict]":
    """Actionable alerts: high-risk aspects + week-over-week spikes."""
    max_date = _max_date(conn)
    start = _shift(max_date, -(days - 1)) if max_date else None

    out: list[dict] = []
    for row in aspect_summary(conn, product_id=product_id, start=start, end=max_date):
        if row["mention_count"] < min_mentions:
            continue
        bad_rate = row["neg_rate"] >= neg_rate
        bad_sev = row["avg_severity"] >= severity
        if not (bad_rate or bad_sev):
            continue
        out.append(
            {
                "level": "critical" if (bad_rate and bad_sev) else "warning",
                "aspect": row["aspect"],
                "mentions": row["mention_count"],
                "neg_rate": row["neg_rate"],
                "avg_severity": row["avg_severity"],
                "risk_score": row["risk_score"],
                "actionable_count": row["actionable_count"],
                "evidence": row.get("evidence", []),
            }
        )

    for row in compare_windows(conn, days=days, product_id=product_id, end=max_date):
        if row["delta_neg_rate"] >= ALERT_SPIKE_DELTA and row["mentions"] >= min_mentions:
            out.append(
                {
                    "level": "spike",
                    "aspect": row["aspect"],
                    "mentions": row["mentions"],
                    "neg_rate": row["neg_rate"],
                    "prev_neg_rate": row["prev_neg_rate"],
                    "delta_neg_rate": row["delta_neg_rate"],
                    "risk_score": row["risk_score"],
                }
            )
    return out


def overview(conn) -> dict:
    """Top-line KPIs for a dashboard header."""
    row = conn.execute(
        """
        SELECT COUNT(*) AS reviews,
               COUNT(DISTINCT product_id) AS products,
               AVG(rating) AS avg_rating,
               SUM(CASE WHEN sentiment = 'negative' THEN 1 ELSE 0 END) * 1.0 / COUNT(*) AS neg_rate,
               MIN(review_date) AS first_date,
               MAX(review_date) AS last_date
          FROM reviews
    """
    ).fetchone()
    data = dict(row)
    data["avg_rating"] = round(data.get("avg_rating") or 0.0, 3)
    data["neg_rate"] = round(data.get("neg_rate") or 0.0, 4)
    data["mentions"] = int(conn.execute("SELECT COUNT(*) FROM aspect_mentions").fetchone()[0])
    return data
