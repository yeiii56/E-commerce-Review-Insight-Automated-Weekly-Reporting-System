"""Command line interface for the LLM extraction layer.

    python -m llmx.cli init-db                 # create the LLM-side tables
    python -m llmx.cli gold sample             # draw the stratified sample
    python -m llmx.cli gold preannotate         # machine pre-annotation draft
    python -m llmx.cli gold template            # export the annotation worksheet
    python -m llmx.cli gold import <csv>        # merge a completed worksheet
    python -m llmx.cli extract --model ...      # run the extraction pipeline
    python -m llmx.cli evaluate --run <id>      # score a run against the gold set
    python -m llmx.cli ab                       # compare runs
    python -m llmx.cli report                   # write the metrics report
    python -m llmx.cli sample "<review>"        # one review, end to end
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path

from . import bench, config, evaluate as evaluation, extract, goldset, report
from .providers import build_provider

def _connect(args):
    conn = extract.connect(args.db)
    extract.init_llm_schema(conn)
    return conn


def _progress(done: int, total: int) -> None:
    if total:
        pct = done * 100 / total
        sys.stderr.write(f"\r  {done}/{total} ({pct:.0f}%)")
        sys.stderr.flush()
        if done >= total:
            sys.stderr.write("\n")


def _gold_path(args) -> Path:
    """Resolve the evaluation gold file; ``--gold`` overrides the default."""
    return Path(args.gold) if getattr(args, "gold", None) else goldset.GOLD_FILE


def _add_gold_arg(parser) -> None:
    parser.add_argument(
        "--gold",
        default=None,
        help=(
            "gold set JSONL; default is the official "
            f"{goldset.GOLD_FILE.name} (120 reviews / 208 mentions)"
        ),
    )


# --------------------------------------------------------------------------
# gold
# --------------------------------------------------------------------------
def _cmd_gold_sample(args) -> None:
    conn = _connect(args)
    rows = goldset.sample_reviews(conn, total=args.size, seed=args.seed)
    print(f"sampled {len(rows)} reviews")
    out = Path(args.out) if args.out else config.GOLD_DIR / "sample.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"written -> {out}")


def _cmd_gold_preannotate(args) -> None:
    conn = _connect(args)
    source = Path(args.sample) if args.sample else config.GOLD_DIR / "sample.jsonl"
    if not source.exists():
        rows = goldset.sample_reviews(conn, total=args.size, seed=args.seed)
    else:
        rows = [
            json.loads(line)
            for line in source.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    annotated = goldset.annotate_with_rules(rows)
    count = goldset.write_gold(annotated)
    print(f"wrote {count} pre-annotated rows -> {goldset.LEGACY_GOLD_FILE}")
    print("next: python -m llmx.cli gold template   (hand these to the annotators)")


def _cmd_gold_template(args) -> None:
    # Annotation worksheet workflow stays on the legacy draft file.
    rows = goldset.read_gold(goldset.LEGACY_GOLD_FILE)
    if not rows:
        print("no gold set yet; run: python -m llmx.cli gold preannotate")
        return
    count = goldset.export_template(rows)
    print(f"wrote {count} rows -> {goldset.TEMPLATE_CSV}")


def _cmd_gold_import(args) -> None:
    # Annotation workflow reads and rewrites the legacy draft, never the
    # official Round-1 evaluation set.
    rows = goldset.read_gold(goldset.LEGACY_GOLD_FILE)
    if not rows:
        print("no gold set yet")
        return
    merged, problems = goldset.import_annotations(
        rows, Path(args.path), annotator=args.annotator
    )
    goldset.write_gold(merged)
    print(f"merged annotations from {args.path} (annotator={args.annotator})")
    for problem in problems[:20]:
        print("  !", problem)
    if problems:
        print(f"  ({len(problems)} problems total)")


def _cmd_gold_stats(args) -> None:
    gold_path = _gold_path(args)
    rows = goldset.read_gold(gold_path)
    print(f"gold set: {gold_path.name}")
    print(json.dumps(goldset.coverage_report(rows), ensure_ascii=False, indent=2))


# --------------------------------------------------------------------------
# extract
# --------------------------------------------------------------------------
def _cmd_init_db(args) -> None:
    conn = _connect(args)
    count = conn.execute("SELECT COUNT(*) FROM llm_runs").fetchone()[0]
    print(f"LLM tables ready at {args.db or config.DB_PATH} ({count} runs recorded)")


def _cmd_extract(args) -> None:
    conn = _connect(args)
    entry = config.resolve_model(args.model)
    pricing = entry.get("pricing", {})

    ids = None
    if args.gold_only:
        gold_path = _gold_path(args)
        rows = goldset.read_gold(gold_path)
        ids = [row["review_id"] for row in rows] or None
        if ids is None:
            print("no gold set yet; run: python -m llmx.cli gold preannotate")
            return
        print(f"gold set: {gold_path.name} ({len(ids)} reviews)")

    reviews = extract.fetch_reviews(
        conn,
        limit=args.limit,
        product_id=args.product,
        start=args.start,
        end=args.end,
        ids=ids,
        skip_done=(
            (args.model, args.prompt_style) if args.skip_done else None
        ),
    )
    if not reviews:
        print("no reviews matched")
        return
    if args.skip_done:
        print(
            f"skipping reviews already extracted by "
            f"{args.model}/{args.prompt_style}"
        )
    print(
        f"extracting {len(reviews)} reviews | model={args.model} "
        f"style={args.prompt_style} batch={args.batch_size} conc={args.concurrency}"
    )

    provider = build_provider(
        args.model,
        api_key=args.api_key,
        base_url=args.base_url,
        timeout=args.timeout,
        max_retries=args.max_retries,
    )
    engine = extract.Extractor(
        provider=provider,
        conn=conn,
        model=args.model,
        prompt_style=args.prompt_style,
        batch_size=args.batch_size,
        concurrency=args.concurrency,
        max_retries=args.max_retries,
        temperature=args.temperature,
        pricing=pricing,
        on_progress=_progress,
    )
    started = time.perf_counter()
    summary = engine.run(reviews, notes=args.notes or "")
    elapsed = time.perf_counter() - started

    payload = summary.to_dict()
    payload["reviews_per_minute"] = round(len(reviews) / (elapsed / 60), 1) if elapsed else 0
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    print(f"run_id = {summary.run_id}")


def _cmd_evaluate(args) -> None:
    conn = _connect(args)
    gold_path = _gold_path(args)
    rows = goldset.read_gold(gold_path)
    print(f"gold set: {gold_path.name}")
    if not rows:
        print("no gold set yet")
        return
    run_ids = args.run or extract.list_runs(conn, limit=args.limit)
    results = evaluation.compare_runs(conn, rows, run_ids)
    for row in results:
        print(json.dumps(row, ensure_ascii=False, indent=2))


def _cmd_ab(args) -> None:
    conn = _connect(args)
    gold_path = _gold_path(args)
    rows = goldset.read_gold(gold_path)
    print(f"gold set: {gold_path.name}")
    if not rows:
        print("no gold set yet")
        return
    run_ids = args.run or extract.list_runs(conn, limit=args.limit)
    results = evaluation.compare_runs(conn, rows, run_ids)
    print(evaluation.ab_table(results))


def _cmd_report(args) -> None:
    conn = _connect(args)
    gold_path = _gold_path(args)
    rows = goldset.read_gold(gold_path)
    print(f"gold set: {gold_path.name}")
    run_ids = args.run or extract.list_runs(conn, limit=args.limit)
    results = evaluation.compare_runs(conn, rows, run_ids) if rows else []
    coverage = goldset.coverage_report(rows) if rows else {}

    throughput = None
    bench_result = bench.load_result()
    if bench_result:
        throughput = {
            "reviews": bench_result.get("reviews", 0),
            "seconds": bench_result.get("wall_seconds", 0),
            "reviews_per_minute": bench_result.get("reviews_per_minute", 0),
            "projected_5k_minutes": bench_result.get("projected_5k_minutes", 0),
            "cost_per_review": bench_result.get("cost_per_review_cny", 0),
            "latency_ms": bench_result.get("latency_ms", 0),
            "model": bench_result.get("model", ""),
            "batch_size": bench_result.get("batch_size", 0),
            "concurrency": bench_result.get("concurrency", 0),
            "meets_5k_target": bench_result.get("meets_5k_target", False),
        }
    elif run_ids:
        best = conn.execute(
            "SELECT reviews_total, wall_seconds, cost_cny FROM llm_runs "
            "WHERE id = ?",
            (run_ids[0],),
        ).fetchone()
        if best and best["wall_seconds"]:
            rpm = best["reviews_total"] / (best["wall_seconds"] / 60)
            throughput = {
                "reviews": best["reviews_total"],
                "seconds": best["wall_seconds"],
                "reviews_per_minute": round(rpm, 1),
                "projected_5k_minutes": round(5000 / rpm, 1) if rpm else 0,
                "cost_per_review": round(
                    best["cost_cny"] / best["reviews_total"], 6
                )
                if best["reviews_total"]
                else 0,
            }
            throughput["meets_5k_target"] = (
                throughput["projected_5k_minutes"] <= config.TARGET_5K_MINUTES
            )

    out = report.write_report(results, coverage, throughput)
    print(f"report -> {out}")
    print(f"json   -> {config.REPORT_DIR / 'llm_metrics.json'}")


def _cmd_bench(args) -> None:
    from . import bench

    conn = _connect(args)
    print(
        f"benchmarking {args.reviews} reviews | batch={args.batch_size} "
        f"conc={args.concurrency} latency={args.latency_ms}ms"
    )
    result = bench.run_benchmark(
        conn,
        reviews=args.reviews,
        batch_size=args.batch_size,
        concurrency=args.concurrency,
        latency_ms=args.latency_ms,
        model=args.model,
    )
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    verdict = "meets" if result.meets_target else "MISSES"
    print(f"5,000-review projection: {result.projected_5k_minutes:.1f} min "
          f"(target <= {config.TARGET_5K_MINUTES}) -> {verdict}")


def _cmd_sample(args) -> None:
    """Run one review through the whole pipeline and print the result."""
    provider = build_provider(args.model, api_key=args.api_key, base_url=args.base_url)
    from .prompts import build_system_prompt, build_user_prompt
    from .schema import parse_batched

    messages = [
        {"role": "system", "content": build_system_prompt(args.prompt_style)}
    ]
    if args.prompt_style == "few-shot":
        from .prompts import build_few_shot_messages

        messages.extend(build_few_shot_messages())
    messages.append(
        {
            "role": "user",
            "content": build_user_prompt(
                [
                    {
                        "index": 0,
                        "text": args.text,
                        "rating": args.rating,
                        "sentiment": args.sentiment,
                    }
                ]
            ),
        }
    )
    response = provider.complete(
        messages,
        temperature=0.0,
        max_tokens=config.DEFAULT_MAX_TOKENS,
        # Same request shape as the `extract` path, so a single-review trial
        # exercises the real JSON mode rather than a laxer variant.
        response_format=extract.response_format_for(
            args.prompt_style,
            getattr(provider, "supports_json_schema", False),
        ),
    )
    print("raw response:")
    print(response.text)
    print()
    try:
        parsed = parse_batched(response.text)
        print("parsed:")
        print(json.dumps(parsed, ensure_ascii=False, indent=2))
    except Exception as exc:
        print(f"parse failed: {exc}")


# --------------------------------------------------------------------------
# argparse
# --------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="llmx", description=__doc__)
    parser.add_argument("--db", default=None, help="override the SQLite path")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    # -- gold --------------------------------------------------------------
    gold = sub.add_parser("gold", help="gold set workflow").add_subparsers(
        dest="gold_command", required=True
    )
    p = gold.add_parser("sample", help="draw the stratified sample")
    p.add_argument("--size", type=int, default=120)
    p.add_argument("--seed", type=int, default=20240)
    p.add_argument("--out", default=None)
    p.set_defaults(func=_cmd_gold_sample)

    p = gold.add_parser("preannotate", help="machine pre-annotation draft")
    p.add_argument("--sample", default=None)
    p.add_argument("--size", type=int, default=120)
    p.add_argument("--seed", type=int, default=20240)
    p.set_defaults(func=_cmd_gold_preannotate)

    p = gold.add_parser("template", help="export the annotation worksheet")
    p.set_defaults(func=_cmd_gold_template)

    p = gold.add_parser("import", help="merge a completed worksheet")
    p.add_argument("path")
    p.add_argument("--annotator", default="annotator-a")
    p.set_defaults(func=_cmd_gold_import)

    p = gold.add_parser("stats", help="gold set coverage")
    _add_gold_arg(p)
    p.set_defaults(func=_cmd_gold_stats)

    # -- extract -----------------------------------------------------------
    p = sub.add_parser("init-db", help="create the LLM-side tables")
    p.set_defaults(func=_cmd_init_db)

    p = sub.add_parser("extract", help="run the extraction pipeline")
    p.add_argument("--model", default=config.DEFAULT_MODEL)
    p.add_argument("--prompt-style", default="few-shot", choices=list(config.PROMPT_STYLES))
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--product", default=None)
    p.add_argument("--start", default=None)
    p.add_argument("--end", default=None)
    p.add_argument("--batch-size", type=int, default=config.DEFAULT_BATCH_SIZE)
    p.add_argument("--concurrency", type=int, default=config.DEFAULT_CONCURRENCY)
    p.add_argument("--max-retries", type=int, default=config.DEFAULT_MAX_RETRIES)
    p.add_argument("--timeout", type=float, default=config.DEFAULT_TIMEOUT)
    p.add_argument("--temperature", type=float, default=config.DEFAULT_TEMPERATURE)
    p.add_argument("--api-key", default=None)
    p.add_argument("--base-url", default=None)
    p.add_argument("--gold-only", action="store_true", help="only the gold set reviews")
    _add_gold_arg(p)
    p.add_argument("--skip-done", action="store_true",
                   help="skip reviews that already succeeded for this model+prompt")
    p.add_argument("--notes", default="")
    p.set_defaults(func=_cmd_extract)

    # -- evaluate ----------------------------------------------------------
    p = sub.add_parser("evaluate", help="score runs against the gold set")
    p.add_argument("--run", type=int, action="append", default=None)
    p.add_argument("--limit", type=int, default=10)
    _add_gold_arg(p)
    p.set_defaults(func=_cmd_evaluate)

    p = sub.add_parser("ab", help="compare runs in a table")
    p.add_argument("--run", type=int, action="append", default=None)
    p.add_argument("--limit", type=int, default=10)
    _add_gold_arg(p)
    p.set_defaults(func=_cmd_ab)

    p = sub.add_parser("report", help="write the metrics report")
    p.add_argument("--run", type=int, action="append", default=None)
    p.add_argument("--limit", type=int, default=10)
    _add_gold_arg(p)
    p.set_defaults(func=_cmd_report)

    p = sub.add_parser("sample", help="one review, end to end")
    p.add_argument("text")
    p.add_argument("--rating", type=int, default=3)
    p.add_argument("--sentiment", default="neutral", choices=list(config.SENTIMENTS))
    p.add_argument("--model", default=config.DEFAULT_MODEL)
    p.add_argument("--prompt-style", default="few-shot", choices=list(config.PROMPT_STYLES))
    p.add_argument("--api-key", default=None)
    p.add_argument("--base-url", default=None)
    p.set_defaults(func=_cmd_sample)

    # -- bench -------------------------------------------------------------
    p = sub.add_parser("bench", help="throughput benchmark for the 5k criterion")
    p.add_argument("--reviews", type=int, default=5000)
    p.add_argument("--batch-size", type=int, default=config.DEFAULT_BATCH_SIZE)
    p.add_argument("--concurrency", type=int, default=config.DEFAULT_CONCURRENCY)
    p.add_argument("--latency-ms", type=int, default=1800,
                   help="modelled per-request latency of the hosted model")
    p.add_argument("--model", default="deepseek-flash",
                   help="model whose pricing is used for the cost estimate")
    p.set_defaults(func=_cmd_bench)

    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    args.func(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
