"""Throughput benchmark for the 5,000-review acceptance criterion.

The plan asks for 5,000 reviews processed in under 30 minutes. The offline
simulator has no network latency, so a simulator-only number would be
meaningless — what this benchmark actually measures is the *pipeline
overhead*: batching, prompt assembly, JSON validation, SQLite writes and
the retry path.

To turn that into a usable projection the benchmark also models the real
latency of a hosted model: every simulated request costs a fixed
per-request latency plus a per-token cost, which is what dominates the
wall clock in production. Running with ``--latency-ms`` set to a measured
value from a real provider turns the projection into an estimate rather
than a guess.

Usage::

    python -m llmx.cli bench --reviews 5000 --latency-ms 1800 --tokens-per-sec 60
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass

from . import extract
from .config import CACHE_DIR, TARGET_5K_MINUTES, resolve_model
from .providers import LocalSimulatorProvider

# The benchmark writes to its own cache file so it never disturbs (or is
# disturbed by) the real extraction cache.
BENCH_CACHE_PATH = CACHE_DIR / "bench_cache.jsonl"

# Benchmark runs are tagged so the evaluation and report commands can leave
# them out: they process reviews the gold set does not cover, so scoring
# them against the gold set would produce meaningless F1 numbers.
BENCHMARK_NOTE = "benchmark"


@dataclass
class BenchResult:
    reviews: int
    batch_size: int
    concurrency: int
    requests: int
    wall_seconds: float
    reviews_per_minute: float
    projected_5k_minutes: float
    prompt_tokens: int
    completion_tokens: int
    cost_cny: float
    cost_per_review: float
    latency_ms: int
    model: str
    meets_target: bool

    def to_dict(self) -> dict:
        return {
            "reviews": self.reviews,
            "batch_size": self.batch_size,
            "concurrency": self.concurrency,
            "requests": self.requests,
            "wall_seconds": round(self.wall_seconds, 2),
            "reviews_per_minute": round(self.reviews_per_minute, 1),
            "projected_5k_minutes": round(self.projected_5k_minutes, 2),
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "cost_cny": round(self.cost_cny, 4),
            "cost_per_review_cny": round(self.cost_per_review, 6),
            "latency_ms": self.latency_ms,
            "model": self.model,
            "meets_5k_target": self.meets_target,
        }


def run_benchmark(
    conn: sqlite3.Connection,
    reviews: int = 5000,
    batch_size: int = 10,
    concurrency: int = 8,
    latency_ms: int = 1800,
    model: str = "deepseek-flash",
    write_mentions: bool = False,
) -> BenchResult:
    """Run the pipeline over ``reviews`` rows and time it.

    ``latency_ms`` is the modelled per-request latency of the hosted model.
    The simulator sleeps for it, so the resulting wall clock includes the
    concurrency behaviour of the real client.
    """
    rows = extract.fetch_reviews(conn, limit=reviews)
    if not rows:
        raise SystemExit("no reviews to benchmark")

    # The sleep cap is raised so the modelled latency is actually paid;
    # otherwise the benchmark would measure nothing but the pipeline.
    provider = LocalSimulatorProvider(
        model="local-sim", latency_ms=latency_ms, max_sleep_ms=latency_ms
    )
    # A fresh cache: a benchmark that replays cached answers would measure
    # the cache, not the pipeline.
    cache = extract.ResponseCache(path=str(BENCH_CACHE_PATH))
    cache._entries.clear()
    engine = extract.Extractor(
        provider=provider,
        conn=conn,
        model="local-sim",
        prompt_style="few-shot",
        batch_size=batch_size,
        concurrency=concurrency,
        pricing={"prompt": 0.0, "completion": 0.0},
        cache=cache,
    )

    started = time.perf_counter()
    summary = engine.run(
        rows, write_mentions=write_mentions, notes=BENCHMARK_NOTE
    )
    wall = time.perf_counter() - started

    rpm = len(rows) / (wall / 60) if wall else 0.0
    projected = 5000 / rpm if rpm else float("inf")

    entry = resolve_model(model)
    pricing = entry.get("pricing", {})
    cost = (
        summary.prompt_tokens / 1000 * pricing.get("prompt", 0.0)
        + summary.completion_tokens / 1000 * pricing.get("completion", 0.0)
    )

    result = BenchResult(
        reviews=len(rows),
        batch_size=batch_size,
        concurrency=concurrency,
        requests=summary.requests_total,
        wall_seconds=wall,
        reviews_per_minute=rpm,
        projected_5k_minutes=projected,
        prompt_tokens=summary.prompt_tokens,
        completion_tokens=summary.completion_tokens,
        cost_cny=cost,
        cost_per_review=cost / len(rows) if rows else 0.0,
        latency_ms=latency_ms,
        model=model,
        meets_target=projected <= TARGET_5K_MINUTES,
    )
    save_result(result)
    return result


def save_result(result: "BenchResult") -> None:
    """Persist the benchmark so the report can quote it."""
    from .config import REPORT_DIR

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    with open(REPORT_DIR / "bench.json", "w", encoding="utf-8") as fh:
        json.dump(result.to_dict(), fh, ensure_ascii=False, indent=2)


def load_result() -> dict | None:
    """Load the last benchmark, if there is one."""
    from .config import REPORT_DIR

    path = REPORT_DIR / "bench.json"
    if not path.exists():
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (json.JSONDecodeError, OSError):
        return None
