"""SQLite access layer: connection, schema bootstrap, bulk writers."""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Iterable, Sequence

from . import config
from .config import SCHEMA_PATH
from .models import CleanedReview, RejectedReview

log = logging.getLogger(__name__)

BATCH_SIZE = 5000


def connect(db_path: "str | Path" = None) -> sqlite3.Connection:
    path = Path(db_path or config.DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    """(Re)create the schema from schema.sql."""
    with open(SCHEMA_PATH, "r", encoding="utf-8") as fh:
        conn.executescript(fh.read())
    conn.commit()


def rows_to_dicts(rows: Iterable[sqlite3.Row]) -> list[dict]:
    return [dict(r) for r in rows]


def query(conn: sqlite3.Connection, sql: str, params: Sequence = ()) -> list[dict]:
    return rows_to_dicts(conn.execute(sql, params).fetchall())


def start_run(conn: sqlite3.Connection, source: str, source_ref: str = "") -> int:
    cur = conn.execute(
        "INSERT INTO ingest_runs (source, source_ref, started_at) VALUES (?, ?, ?)",
        (source, source_ref, time.strftime("%Y-%m-%d %H:%M:%S")),
    )
    conn.commit()
    return int(cur.lastrowid)


def finish_run(conn: sqlite3.Connection, run_id: int, stats: dict) -> None:
    conn.execute(
        """UPDATE ingest_runs
              SET finished_at = ?, rows_read = ?, rows_valid = ?,
                  rows_inserted = ?, rows_duplicate = ?, rows_rejected = ?, notes = ?
            WHERE id = ?""",
        (
            time.strftime("%Y-%m-%d %H:%M:%S"),
            stats.get("read", 0),
            stats.get("valid", 0),
            stats.get("inserted", 0),
            stats.get("duplicate", 0),
            stats.get("rejected", 0),
            stats.get("notes", ""),
            run_id,
        ),
    )
    conn.commit()


def insert_rejects(
    conn: sqlite3.Connection,
    run_id: int,
    rejects: "Sequence[RejectedReview]",
    limit: int = 500,
) -> None:
    """Persist a bounded sample of rejects (audit trail, not a full dump)."""
    if not rejects:
        return
    conn.executemany(
        "INSERT INTO ingest_rejects (ingest_run_id, reason, payload) VALUES (?, ?, ?)",
        [
            (run_id, r.reason, json.dumps(r.payload, ensure_ascii=False)[:500])
            for r in rejects
        ],
    )
    conn.commit()


_INSERT_REVIEW = """
INSERT OR IGNORE INTO reviews
    (dedupe_hash, product_id, user_hash, review_text, review_text_raw, rating,
     sentiment, sentiment_raw, review_time, review_date, source, source_ref,
     is_informative, flags, ingest_run_id)
VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
"""


def insert_reviews(
    conn: sqlite3.Connection,
    reviews: "Iterable[CleanedReview]",
    run_id: "int | None" = None,
    batch_size: int = BATCH_SIZE,
) -> "tuple[int, int]":
    """Bulk insert cleaned reviews. Returns (inserted, duplicates_ignored)."""
    batch: list[tuple] = []
    inserted = 0
    duplicates = 0
    for review in reviews:
        batch.append(
            (
                review.dedupe_hash,
                review.product_id,
                review.user_hash,
                review.review_text,
                review.review_text_raw,
                review.rating,
                review.sentiment,
                review.sentiment_raw,
                review.review_time,
                review.review_date,
                review.source,
                review.source_ref,
                review.is_informative,
                ",".join(review.flags),
                run_id,
            )
        )
        if len(batch) >= batch_size:
            inserted, duplicates = _flush(conn, batch, inserted, duplicates)
            batch = []
    if batch:
        inserted, duplicates = _flush(conn, batch, inserted, duplicates)
    conn.commit()
    return inserted, duplicates


def _flush(
    conn: sqlite3.Connection, batch: list[tuple], inserted: int, duplicates: int
) -> "tuple[int, int]":
    ensure_products(conn, {row[1] for row in batch})
    before = conn.total_changes
    conn.executemany(_INSERT_REVIEW, batch)
    written = conn.total_changes - before
    return inserted + written, duplicates + (len(batch) - written)


def ensure_products(conn: sqlite3.Connection, product_ids: Iterable[str]) -> None:
    """Create product rows on first sight (reviews have an FK to products)."""
    conn.executemany(
        "INSERT OR IGNORE INTO products (product_id) VALUES (?)",
        [(pid,) for pid in product_ids],
    )
    conn.commit()


_INSERT_MENTION = """
INSERT OR REPLACE INTO aspect_mentions
    (review_id, product_id, review_date, aspect, sentiment, severity,
     evidence, actionable, rating, extractor)
VALUES (?,?,?,?,?,?,?,?,?,?)
"""


def insert_mentions(
    conn: sqlite3.Connection, rows: Iterable[tuple], batch_size: int = 20000
) -> int:
    batch: list[tuple] = []
    written = 0
    for row in rows:
        batch.append(row)
        if len(batch) >= batch_size:
            conn.executemany(_INSERT_MENTION, batch)
            written += len(batch)
            batch = []
    if batch:
        conn.executemany(_INSERT_MENTION, batch)
        written += len(batch)
    conn.commit()
    return written


def refresh_products(conn: sqlite3.Connection) -> int:
    """(Re)build the products dimension from the reviews fact table."""
    conn.execute(
        """
        INSERT INTO products (product_id, first_seen_at, last_seen_at,
                              review_count, avg_rating, neg_rate, updated_at)
        SELECT r.product_id,
               MIN(r.review_time), MAX(r.review_time),
               COUNT(*), AVG(r.rating),
               SUM(CASE WHEN r.sentiment = 'negative' THEN 1 ELSE 0 END) * 1.0
                   / COUNT(*),
               datetime('now')
          FROM reviews r
         GROUP BY r.product_id
        ON CONFLICT(product_id) DO UPDATE SET
            first_seen_at = excluded.first_seen_at,
            last_seen_at  = excluded.last_seen_at,
            review_count  = excluded.review_count,
            avg_rating    = excluded.avg_rating,
            neg_rate      = excluded.neg_rate,
            updated_at    = excluded.updated_at
    """
    )
    conn.execute(
        "DELETE FROM products WHERE product_id NOT IN (SELECT product_id FROM reviews)"
    )
    conn.commit()
    return int(conn.execute("SELECT COUNT(*) FROM products").fetchone()[0])


def seed_aspects(conn: sqlite3.Connection, taxonomy: Sequence[dict]) -> int:
    conn.executemany(
        """INSERT OR REPLACE INTO aspects
               (aspect_key, label_zh, label_en, category, actionable_by_default, sort_order)
           VALUES (?,?,?,?,?,?)""",
        [
            (
                a["key"],
                a["label_zh"],
                a["label_en"],
                a.get("category", "product"),
                int(a.get("actionable", True)),
                i,
            )
            for i, a in enumerate(taxonomy)
        ],
    )
    conn.commit()
    return len(taxonomy)
