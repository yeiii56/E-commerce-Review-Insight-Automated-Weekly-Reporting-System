# CHM Sentiment — Cleaned Data & Database

Chinese herbal medicine (中药) e-commerce reviews: import → clean → SQLite warehouse →
aspect-level aggregation. This document describes **what is in the cleaned data** and
**how the database is laid out**.

```
source parquet (234,879 rows)
      │  adapters.py        canonical ReviewRecord
      ▼
clean.py                    normalise + validate + de-duplicate
      │
      ▼  reviews            230,717 rows
aspects.py                  rule extractor (rule-v1)
      │
      ▼  aspect_mentions    368,401 rows
aggregate.py                daily roll-ups, risk scores, alerts
      │
      ▼  product_daily_stats / aspect_daily_stats
```

- Source: `Chinese-Herbal-Medicine-Sentiment` (Hugging Face parquet export,
  `data/train-*.parquet` + `data/validation-*.parquet`, 234,879 rows, 2010-01-13 → 2024-07-02).
- Database: `data/chm.db` (SQLite, WAL). Schema: `chm/schema.sql`.
- Code: `chm/` package. CLI: `python -m chm.cli [--db PATH] <command>`.

---

## 1. Cleaning rules

Applied per record in `chm/clean.py`; a record either becomes a `CleanedReview`
or a `RejectedReview` with an explicit reason.

| Step | Rule |
|---|---|
| Text normalisation | NFKC fold, control/zero-width characters removed, CRLF/TAB → space, whitespace collapsed, character runs (`哈哈哈哈哈`) capped at 2. Chinese punctuation is protected from the NFKC fold so clause boundaries survive. |
| Product id | `str.strip()`, trailing `.0` removed (parquet float artefacts); empty → reject `bad_product` |
| Rating | accepts `5`, `"5"`, `"5星"`, `4.0` → int 1–5; otherwise `None` |
| Sentiment | `好评/中评/差评`, `positive/neutral/negative`, `pos/neg`, … → canonical label |
| Imputation | rating missing → derived from sentiment (pos 5 / neu 3 / neg 1), flag `rating_imputed`; sentiment missing → derived from rating (1 neg, 2–3 neu, 4–5 pos), flag `sentiment_imputed`; disagreement → flag `label_rating_mismatch` |
| Timestamp | 8 format patterns + 10/13-digit epochs → `%Y-%m-%d %H:%M:%S` and `review_date`; unparseable → reject `bad_time` |
| Empty text | no usable characters → reject `empty_text` |
| Length | `< 2` chars → flag `too_short` |
| Placeholder | platform filler (`此用户未填写评价内容`, `默认好评`, …) → flag `placeholder_text` and `is_informative = 0` |
| Privacy | user id replaced by `sha256(salt|user_id)[:16]`, never stored raw |
| De-duplication | `dedupe_hash = sha1(user_hash|product_id|text|review_time)`, `UNIQUE` in the DB → `INSERT OR IGNORE` |

**Result of the reference run**

| Metric | Value |
|---|---|
| rows read | 234,879 |
| inserted | 230,717 |
| duplicates skipped | 4,162 (1.8%) |
| rejected | 0 |
| products | 259 |
| informative / placeholder | 225,928 / 4,789 |
| flags | `placeholder_text` 4,789, `too_short` 898 |

Rating ↔ sentiment after cleaning (100% consistent by construction):
1★ → negative, 2★/3★ → neutral, 4★/5★ → positive.

---

## 2. Database schema

### `products` (259) — dimension
`product_id` PK, `first_seen_at`, `last_seen_at`, `review_count`, `avg_rating`, `neg_rate`, `updated_at`. Rebuilt from `reviews` after every import.

### `aspects` (12) — dimension, the extraction taxonomy

| aspect_key | label_zh | category | actionable by default |
|---|---|---|---|
| Efficacy | 疗效 | product | ✔ |
| Quality | 品质 | product | ✔ |
| Taste | 口感气味 | product | ✔ |
| Packaging | 包装 | fulfillment | ✔ |
| Logistics | 物流 | fulfillment | ✔ |
| Freshness | 日期新鲜 | product | ✔ |
| Price | 价格 | product | ✘ (pricing is a business decision) |
| Authenticity | 正品真伪 | product | ✔ |
| Service | 服务 | service | ✔ |
| SideEffect | 副作用 | product | ✔ |
| Description | 描述相符 | product | ✔ |
| Usage | 用法用量 | service | ✔ |

### `reviews` (230,717) — fact table
| column | notes |
|---|---|
| `id`, `dedupe_hash` (unique) | identity |
| `product_id` → `products`, `user_hash` | pseudonymised author |
| `review_text` / `review_text_raw` | cleaned text used for analysis / verbatim original |
| `rating` 1–5, `sentiment` positive\|neutral\|negative, `sentiment_raw` | label as shipped by the source |
| `review_time`, `review_date` | `'YYYY-MM-DD HH:MM:SS'`, `'YYYY-MM-DD'` |
| `source` (`dataset`\|`scraper`), `source_ref` | provenance, e.g. `100055922033-好评.xls` |
| `is_informative` | 0 for platform placeholder text — excluded from extraction |
| `flags` | comma separated quality flags |
| `ingest_run_id` → `ingest_runs` | audit |

Indexes: `product_id`, `review_date`, `sentiment`.

### `aspect_mentions` (368,401) — fact table, one row per (review × aspect)
| column | notes |
|---|---|
| `review_id` → `reviews`, `product_id`, `review_date` | denormalised for fast slicing |
| `aspect` → `aspects` | |
| `sentiment`, `severity` 1–5 | issue severity, not sentiment strength |
| `evidence` | verbatim clause from `review_text`, clipped to 60 chars |
| `actionable` | 1 = operationally fixable |
| `rating`, `extractor` (`rule-v1`) | |

Unique on `(review_id, aspect)` — a review can never double-count the same aspect.

### `product_daily_stats` (109,360) — materialised
`product_id` (or `__ALL__`), `stat_date`, `review_count`, `informative_count`, `avg_rating`, `pos/neu/neg_count`, `neg_rate`.

### `aspect_daily_stats` (287,252) — materialised
`stat_date`, `product_id` (or `__ALL__`), `aspect`, `mention_count`, `pos/neu/neg_count`, `neg_rate`, `avg_severity`, `max_severity`, `actionable_count`, `risk_score`.

### `ingest_runs` / `ingest_rejects` — pipeline audit
Per-run counters (`rows_read/valid/inserted/duplicate/rejected`) plus a bounded sample
(≤ 500) of rejected payloads.

### Views
`v_aspect_summary` (per-aspect totals), `v_product_health` (per-product volume + negative mentions).

---

## 3. Extraction output (fixed schema)

For every informative review the rule extractor (`chm/aspects.py`) emits zero or more
mentions. The JSON shape is fixed and is what `AspectMention.to_dict()` returns:

```json
{ "aspect": "Logistics", "sentiment": "Negative", "severity": 3,
  "evidence": "物流太慢了，下单到收货等了九天", "actionable": true }
```

How each field is produced:

1. The review is split into clauses on Chinese/ASCII punctuation.
2. A clause is attached to every aspect whose keywords occur in it.
3. Clause polarity = sum of polarity-lexicon weights with negation handling
   (`不/没/无…`, `不用担心`, `并没有`); with no cue the review-level sentiment is inherited.
4. `severity` is an **issue** severity: positive → 1, neutral → 2, negative → 3,
   +2 for severe terms (假货/发霉/中毒/过敏…), else +1 for intensifiers (非常/太/根本…),
   +1 for 1-star reviews — capped at 5.
5. `actionable` = negative, or neutral with severity ≥ 3, **and** the aspect is
   operationally fixable (everything except `Price`).
6. Per (review, aspect) only the highest-severity mention is kept.

Severity distribution: 1 → 310,826 · 2 → 10,876 · 3 → 17,122 · 4 → 22,932 · 5 → 6,645.

---

## 4. Aggregation logic

`chm/aggregate.py`. All queries accept `product_id` (`__ALL__` = cross-product roll-up),
`start` and `end` filters.

**Risk score (0–100)** — a single loud complaint must not outrank a systemic problem:

```
risk = 100 * neg_rate * (avg_severity / 5) * volume_weight
volume_weight = min(1, log10(1 + mentions) / log10(1 + 30))
```

The volume weight saturates at 30 mentions, so 30 mentions count fully while 3 count ~35%.

| Function | Returns |
|---|---|
| `build_daily_stats()` | rebuilds both daily tables, including `__ALL__` roll-up rows |
| `overview()` | reviews, products, avg rating, neg rate, date range, mentions |
| `aspect_summary()` | per-aspect leaderboard: sentiment mix, severity, risk, sample evidence |
| `product_scorecard()` | per-product volume, rating, neg rate, top-3 negative aspects, risk |
| `trend()` | daily series from `aspect_daily_stats` |
| `compare_windows(days=30)` | current window vs the previous window of equal length, per aspect |
| `alerts()` | `critical` / `warning` (high risk) and `spike` (Δneg_rate ≥ 0.15) rows |
| `risk_score()` | the scoring function above |

Thresholds live in `chm/config.py`: `ALERT_MIN_MENTIONS=5`, `ALERT_NEG_RATE=0.25`,
`ALERT_SEVERITY=3.5`, `ALERT_SPIKE_DELTA=0.15`, `DEFAULT_RECENT_DAYS=30`.

### Current contents (all products, all time)

| aspect | mentions | neg_rate | avg_severity | actionable | risk |
|---|---:|---:|---:|---:|---:|
| SideEffect | 6,094 | 65.0% | 2.80 | 3,968 | **36.5** |
| Authenticity | 7,360 | 26.4% | 1.82 | 1,946 | **9.6** |
| Description | 11,618 | 19.0% | 1.62 | 2,331 | 6.2 |
| Taste | 51,063 | 13.6% | 1.45 | 7,553 | 3.9 |
| Price | 43,104 | 13.9% | 1.37 | 0 | 3.8 |
| Efficacy | 40,923 | 12.4% | 1.36 | 5,246 | 3.4 |
| Freshness | 7,915 | 11.9% | 1.41 | 977 | 3.3 |
| Quality | 59,515 | 11.2% | 1.39 | 7,168 | 3.1 |
| Service | 29,600 | 10.7% | 1.36 | 3,253 | 2.9 |
| Packaging | 43,544 | 7.6% | 1.27 | 3,589 | 1.9 |
| Logistics | 52,839 | 6.7% | 1.20 | 3,656 | 1.6 |
| Usage | 14,826 | 5.9% | 1.21 | 929 | 1.4 |

Overall: 230,717 reviews · 259 products · avg rating 4.23 · neg rate 12.4% ·
368,401 mentions · daily series 2010-03-19 → 2024-07-02 (3,813 distinct days).
Worst products by risk: `100044240795` (14.9), `100010690104` (14.5), `100004590395` (13.2).

---

## 5. Usage

```bash
pip install -r requirements.txt

python -m chm.cli init-db                 # create schema + seed aspects
python -m chm.cli ingest                  # parquet -> reviews (add --limit N for a smoke run)
python -m chm.cli extract                 # reviews -> aspect_mentions (incremental; --all to redo)
python -m chm.cli stats                   # rebuild the daily roll-ups
python -m chm.cli summary                 # overview + aspect leaderboard
python -m chm.cli alerts                  # actionable alerts
python -m chm.cli sample "物流太慢了，等了九天才到" --rating 1 --sentiment negative
```

Global options go **before** the subcommand: `python -m chm.cli --db data/chm.db -v stats`.
Other sources (JSON/JSONL, CSV/TSV, legacy `*.xls` crawls) are supported via
`python -m chm.cli ingest --kind json|csv|xls --path <dir>`.

Environment overrides: `CHM_DB` (database path), `CHM_DATASET_DIR` (source directory),
`CHM_USER_SALT` (salt used for the pseudonymous user hash).

```python
from chm import aggregate, db

conn = db.connect()                                  # row_factory = sqlite3.Row
aggregate.overview(conn)
aggregate.aspect_summary(conn, start="2024-01-01")
aggregate.trend(conn, aspect="Logistics")
aggregate.alerts(conn)
```

---

## 6. Caveats

- Sentiment is rule-based (`rule-v1`), not a trained model: it is explainable and
  deterministic, but it inherits recall limits from the lexicons (reviews with no aspect
  keyword produce zero mentions, e.g. generic 好评 filler).
- The dataset is heavily skewed to 5-star reviews (75%), so absolute negative counts are
  small; compare rates and risk scores rather than raw counts.
- `Price` mentions are never `actionable` by design.
- `reviews.review_text` is the cleaned analysis text; use `review_text_raw` when quoting
  a review verbatim in a report.
