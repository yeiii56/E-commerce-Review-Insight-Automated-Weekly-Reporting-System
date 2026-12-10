"""Command line entry point for the pipeline.

    python -m chm.cli init-db
    python -m chm.cli ingest           # parquet dataset -> reviews
    python -m chm.cli extract          # reviews -> aspect_mentions
    python -m chm.cli stats            # materialise the daily roll-ups
    python -m chm.cli summary
    python -m chm.cli alerts
    python -m chm.cli sample "物流太慢了，等了九天才到"
"""

from __future__ import annotations

import argparse
import json
import logging
import sys

from . import adapters, aggregate, config, db, ingest
from .aspects import ASPECT_TAXONOMY, extract_mentions


def _cmd_init_db(args) -> None:
    conn = db.connect(args.db)
    db.init_db(conn)
    db.seed_aspects(conn, ASPECT_TAXONOMY)
    print(f"schema ready at {args.db or config.DB_PATH}")


def _cmd_ingest(args) -> None:
    conn = db.connect(args.db)
    db.init_db(conn)
    adapter = adapters.build_adapter(args.kind, args.path or config.DATASET_DIR)
    summary = ingest.run_ingest(conn, adapter, limit=args.limit, source_ref=args.source_ref)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def _cmd_extract(args) -> None:
    conn = db.connect(args.db)
    summary = ingest.run_extract(conn, limit=args.limit, only_missing=not args.all)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def _cmd_stats(args) -> None:
    conn = db.connect(args.db)
    print(json.dumps(aggregate.build_daily_stats(conn, args.start, args.end), indent=2))


def _cmd_summary(args) -> None:
    conn = db.connect(args.db)
    print(json.dumps(aggregate.overview(conn), ensure_ascii=False, indent=2))
    print(json.dumps(
        aggregate.aspect_summary(conn, product_id=args.product, start=args.start, end=args.end),
        ensure_ascii=False, indent=2,
    ))


def _cmd_alerts(args) -> None:
    conn = db.connect(args.db)
    print(json.dumps(aggregate.alerts(conn, product_id=args.product), ensure_ascii=False, indent=2))


def _cmd_sample(args) -> None:
    mentions = extract_mentions(args.text, args.rating, args.sentiment)
    print(json.dumps([m.to_dict() for m in mentions], ensure_ascii=False, indent=2))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="chm", description=__doc__)
    parser.add_argument("--db", default=None, help="override the SQLite path")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="create the schema").set_defaults(func=_cmd_init_db)

    p = sub.add_parser("ingest", help="import a source into reviews")
    p.add_argument("--kind", default="dataset", help="dataset|json|csv|xls")
    p.add_argument("--path", default=None, help="file or directory")
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--source-ref", default="")
    p.set_defaults(func=_cmd_ingest)

    p = sub.add_parser("extract", help="run the aspect extractor")
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--all", action="store_true", help="re-extract already processed reviews")
    p.set_defaults(func=_cmd_extract)

    p = sub.add_parser("stats", help="rebuild the daily roll-ups")
    p.add_argument("--start", default=None)
    p.add_argument("--end", default=None)
    p.set_defaults(func=_cmd_stats)

    p = sub.add_parser("summary", help="overview + aspect leaderboard")
    p.add_argument("--product", default=None)
    p.add_argument("--start", default=None)
    p.add_argument("--end", default=None)
    p.set_defaults(func=_cmd_summary)

    p = sub.add_parser("alerts", help="actionable alerts")
    p.add_argument("--product", default=None)
    p.set_defaults(func=_cmd_alerts)

    p = sub.add_parser("sample", help="extract mentions from one sentence")
    p.add_argument("text")
    p.add_argument("--rating", type=int, default=3)
    p.add_argument("--sentiment", default="neutral",
                   choices=["positive", "neutral", "negative"])
    p.set_defaults(func=_cmd_sample)

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    args.func(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
