"""Export a fully static version of the dashboard (no server, no database).

    python dashboard/build_static.py                       # -> dashboard/site/
    python dashboard/build_static.py --windows 90d,all --top-products 10

The output directory can be uploaded as-is to any static host — EdgeOne Pages,
GitHub Pages, an OSS bucket, or even served locally with
``python -m http.server``. Every filter combination pre-computed here stays
interactive; anything outside the exported scope falls back to the closest
combination and the UI labels itself "静态包模式".
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _candidate in (
    os.environ.get("CHM_PYTHON_PATH"),
    HERE.parent / "chm_sentiment",
    HERE.parent,
    HERE.parent.parent / "chm_sentiment",
):
    if _candidate and Path(_candidate, "chm", "aggregate.py").is_file():
        sys.path.insert(0, str(_candidate))
        break
sys.path.insert(0, str(HERE))

from chm import config, db  # noqa: E402

try:
    from . import service
except ImportError:  # pragma: no cover - script mode
    import service

STATIC_DIR = HERE / "static"
DEFAULT_OUT = HERE / "site"


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", default=None)
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--windows", default="90d,all",
                        help="comma separated window keys (quote them: \"90d,all\")")
    parser.add_argument("--top-products", type=int, default=8,
                        help="besides __ALL__, how many top-volume products to export")
    parser.add_argument("--evidence-per-aspect", type=int, default=12)
    parser.add_argument("--gran", default="week")
    parser.add_argument("--product-limit", type=int, default=120)
    return parser.parse_args(argv)


def _slim_evidence(conn, product_id, start, end, aspects, per_aspect) -> list:
    """Sample evidence per aspect *and sentiment*.

    The old version sorted only by severity and took the first N rows, which
    produced an all-negative bundle: clicking a positive/neutral heatmap cell
    then drilled down into an empty list.
    """
    rows = []
    seen = set()
    for aspect in aspects:
        key = aspect["aspect_key"]
        for sentiment in ("positive", "neutral", "negative"):
            payload = service.get_evidence(
                conn, product_id, start, end,
                aspect=key, sentiment=sentiment, min_severity=1, limit=per_aspect,
            )
            for item in payload["items"]:
                item.pop("review_text_raw", None)
                marker = (item.get("review_id"), key, sentiment)
                if marker in seen:
                    continue
                seen.add(marker)
                rows.append(item)
    return rows


def build(args) -> Path:
    db_path = Path(args.db or config.DB_PATH)
    if not db_path.exists():
        print(f"[build] database not found: {db_path}", file=sys.stderr)
        raise SystemExit(2)

    conn = db.connect(str(db_path))
    conn.execute("PRAGMA busy_timeout = 5000")

    out = Path(args.out)
    if out.exists():
        shutil.rmtree(out)
    (out / "data").mkdir(parents=True, exist_ok=True)

    meta = service.get_meta(conn, str(db_path))
    meta["generated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    meta["static"] = True

    windows = [w for w in meta["windows"] if w["key"] in set(args.windows.split(","))]
    if not windows:
        windows = meta["windows"][-1:]

    products = [service.ALL] + [
        p["product_id"]
        for p in sorted(meta["products"], key=lambda p: -(p["review_count"] or 0))[: args.top_products]
    ]

    combos: dict = {}
    aspects = meta["aspects"]
    for window in windows:
        start, end = window["start"], window["end"]
        for product in products:
            print(f"[build] window={window['key']:>5} product={product}")
            key = f"{product}|{start}|{end}"
            payload = {
                "overview": service.get_overview(conn, product, start, end),
                "aspects": service.get_aspects(conn, product, start, end),
                "trend": service.get_trend(conn, product, start, end, args.gran),
                "volume": service.get_volume(conn, product, start, end, args.gran),
                "compare": service.get_compare(conn, product, 30, end),
                "alerts": service.get_alerts(conn, product, 30),
                "products": service.get_products(conn, start, end, args.product_limit),
                "weekly": service.get_weekly(conn, product, start, end),
                "evidence": {
                    "items": _slim_evidence(conn, product, start, end, aspects,
                                            args.evidence_per_aspect),
                    "total": 0,
                },
            }
            payload["evidence"]["total"] = len(payload["evidence"]["items"])
            combos[key] = payload

    meta["staticWindows"] = [w["key"] for w in windows]
    meta["staticProducts"] = [
        {"product_id": p["product_id"], "review_count": p["review_count"]}
        for p in meta["products"]
        if p["product_id"] in products
    ]

    bundle = {"meta": meta, "combos": combos,
              "built_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    bundle_path = out / "data" / "bundle.json"
    bundle_path.write_text(json.dumps(bundle, ensure_ascii=False), encoding="utf-8")

    shutil.copytree(STATIC_DIR, out, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("data"))
    (out / "index.html").write_text(
        (STATIC_DIR / "index.html").read_text(encoding="utf-8"), encoding="utf-8")

    size_mb = bundle_path.stat().st_size / 1024 / 1024
    print(f"[build] wrote {bundle_path} ({size_mb:.2f} MB, {len(combos)} combinations)")
    print(f"[build] site ready: {out}")
    print("[build] preview : python -m http.server 8080 --directory \"" + str(out) + "\"")
    return out


if __name__ == "__main__":
    build(parse_args())
