"""Import pipeline: adapter -> cleaning -> SQLite."""

from __future__ import annotations

import logging
from collections import Counter
from typing import Iterable, Iterator, Union

from . import db
from .adapters import BaseAdapter
from .aspects import ASPECT_TAXONOMY, EXTRACTOR_VERSION, extract_mentions
from .clean import clean_record
from .models import CleanedReview, RejectedReview, ReviewRecord

log = logging.getLogger(__name__)

CleanResult = Union[CleanedReview, RejectedReview]


def clean_stream(
    records: Iterable[ReviewRecord], limit: "int | None" = None
) -> Iterator[CleanResult]:
    """Clean records one by one (streaming: the dataset never fits twice)."""
    for index, record in enumerate(records):
        if limit is not None and index >= limit:
            return
        yield clean_record(record)


def run_ingest(
    conn,
    adapter: BaseAdapter,
    limit: "int | None" = None,
    source_ref: str = "",
) -> dict:
    """Import one source into the database and return run statistics."""
    run_id = db.start_run(conn, adapter.source, source_ref or str(adapter.path))
    stats = Counter()
    rejects: list[RejectedReview] = []
    batch: list[CleanedReview] = []
    inserted = duplicates = 0

    def flush() -> None:
        nonlocal inserted, duplicates
        got_inserted, got_duplicates = db.insert_reviews(conn, batch, run_id)
        inserted += got_inserted
        duplicates += got_duplicates
        batch.clear()

    for result in clean_stream(adapter.iter_records(), limit=limit):
        stats["read"] += 1
        if isinstance(result, RejectedReview):
            stats["rejected"] += 1
            stats[f"reject:{result.reason}"] += 1
            if len(rejects) < 500:
                rejects.append(result)
            continue
        stats["valid"] += 1
        batch.append(result)
        if len(batch) >= db.BATCH_SIZE:
            flush()
            log.info("... %s rows read, %s inserted", stats["read"], inserted)
    if batch:
        flush()

    db.insert_rejects(conn, run_id, rejects)
    products = db.refresh_products(conn)
    db.seed_aspects(conn, ASPECT_TAXONOMY)

    reject_reasons = {
        key.split(":", 1)[1]: count
        for key, count in stats.items()
        if key.startswith("reject:")
    }
    summary = {
        "run_id": run_id,
        "read": stats["read"],
        "valid": stats["valid"],
        "inserted": inserted,
        "duplicate": duplicates,
        "rejected": stats["rejected"],
        "products": products,
        "reject_reasons": reject_reasons,
    }
    db.finish_run(conn, run_id, summary)
    log.info("ingest finished: %s", summary)
    return summary


def run_extract(
    conn, limit: "int | None" = None, only_missing: bool = True, batch_size: int = 20000
) -> dict:
    """Run aspect extraction over the stored reviews and persist mentions."""
    db.seed_aspects(conn, ASPECT_TAXONOMY)

    where = "WHERE r.is_informative = 1"
    if only_missing:
        where += " AND r.id NOT IN (SELECT review_id FROM aspect_mentions)"
    sql = (
        "SELECT r.id, r.product_id, r.review_date, r.rating, r.sentiment, r.review_text "
        "FROM reviews r " + where
    )
    params: list = []
    if limit:
        sql += " LIMIT ?"
        params.append(int(limit))

    scanned = 0
    written = 0
    rows: list[tuple] = []
    for row in conn.execute(sql, params):
        mentions = extract_mentions(row["review_text"], row["rating"], row["sentiment"])
        for mention in mentions:
            rows.append(
                (
                    row["id"],
                    row["product_id"],
                    row["review_date"],
                    mention.aspect,
                    mention.sentiment,
                    mention.severity,
                    mention.evidence,
                    int(mention.actionable),
                    row["rating"],
                    EXTRACTOR_VERSION,
                )
            )
        scanned += 1
        if len(rows) >= batch_size:
            written += db.insert_mentions(conn, rows)
            rows = []
            log.info("... extracted %s reviews", scanned)
    if rows:
        written += db.insert_mentions(conn, rows)

    summary = {
        "reviews_scanned": scanned,
        "mentions_written": written,
        "extractor": EXTRACTOR_VERSION,
    }
    log.info("extraction finished: %s", summary)
    return summary
