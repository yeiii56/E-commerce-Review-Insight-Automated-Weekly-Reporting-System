-- ---------------------------------------------------------------------------
-- Chinese Herbal Medicine review warehouse (SQLite)
--
--   products / aspects          dimensions
--   reviews                     fact table (one row per cleaned review)
--   aspect_mentions             fact table (one row per review x aspect)
--   product_daily_stats         materialised roll-up, keyed '__ALL__' = all products
--   aspect_daily_stats          materialised roll-up, keyed '__ALL__' = all products
--   ingest_runs / ingest_rejects   pipeline audit trail
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS products (
    product_id    TEXT    PRIMARY KEY,
    first_seen_at TEXT,
    last_seen_at  TEXT,
    review_count  INTEGER NOT NULL DEFAULT 0,
    avg_rating    REAL,
    neg_rate      REAL,
    updated_at    TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS aspects (
    aspect_key            TEXT    PRIMARY KEY,          -- e.g. "Logistics"
    label_zh              TEXT    NOT NULL,             -- e.g. "物流"
    label_en              TEXT    NOT NULL,
    category              TEXT    NOT NULL DEFAULT 'product',  -- product | fulfillment | service
    actionable_by_default INTEGER NOT NULL DEFAULT 1,
    sort_order            INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS reviews (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    dedupe_hash     TEXT    NOT NULL UNIQUE,
    product_id      TEXT    NOT NULL REFERENCES products(product_id) ON DELETE CASCADE,
    user_hash       TEXT    NOT NULL,
    review_text     TEXT    NOT NULL,                  -- cleaned text used for analysis
    review_text_raw TEXT    NOT NULL DEFAULT '',       -- original text (audit only)
    rating          INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
    sentiment       TEXT    NOT NULL CHECK (sentiment IN ('positive', 'neutral', 'negative')),
    sentiment_raw   TEXT,                              -- label as provided by the source
    review_time     TEXT    NOT NULL,                  -- 'YYYY-MM-DD HH:MM:SS'
    review_date     TEXT    NOT NULL,                  -- 'YYYY-MM-DD'
    source          TEXT    NOT NULL,                  -- 'dataset' | 'scraper'
    source_ref      TEXT    NOT NULL DEFAULT '',
    is_informative  INTEGER NOT NULL DEFAULT 1,        -- 0 = platform placeholder text
    flags           TEXT    NOT NULL DEFAULT '',       -- comma separated quality flags
    ingest_run_id   INTEGER REFERENCES ingest_runs(id) ON DELETE SET NULL,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS aspect_mentions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    review_id   INTEGER NOT NULL REFERENCES reviews(id) ON DELETE CASCADE,
    product_id  TEXT    NOT NULL,
    review_date TEXT    NOT NULL,
    aspect      TEXT    NOT NULL REFERENCES aspects(aspect_key),
    sentiment   TEXT    NOT NULL CHECK (sentiment IN ('positive', 'neutral', 'negative')),
    severity    INTEGER NOT NULL CHECK (severity BETWEEN 1 AND 5),
    evidence    TEXT    NOT NULL,                      -- verbatim span of review_text
    actionable  INTEGER NOT NULL DEFAULT 0,            -- 1 = operationally fixable
    rating      INTEGER,
    extractor   TEXT    NOT NULL DEFAULT 'rule-v1',
    created_at  TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS product_daily_stats (
    product_id        TEXT    NOT NULL,
    stat_date         TEXT    NOT NULL,
    review_count      INTEGER NOT NULL,
    informative_count INTEGER NOT NULL,
    avg_rating        REAL    NOT NULL,
    pos_count         INTEGER NOT NULL,
    neu_count         INTEGER NOT NULL,
    neg_count         INTEGER NOT NULL,
    neg_rate          REAL    NOT NULL,
    PRIMARY KEY (product_id, stat_date)
);

CREATE TABLE IF NOT EXISTS aspect_daily_stats (
    stat_date        TEXT    NOT NULL,
    product_id       TEXT    NOT NULL,
    aspect           TEXT    NOT NULL,
    mention_count    INTEGER NOT NULL,
    pos_count        INTEGER NOT NULL,
    neu_count        INTEGER NOT NULL,
    neg_count        INTEGER NOT NULL,
    neg_rate         REAL    NOT NULL,
    avg_severity     REAL    NOT NULL,
    max_severity     INTEGER NOT NULL,
    actionable_count INTEGER NOT NULL,
    risk_score       REAL    NOT NULL,
    PRIMARY KEY (stat_date, product_id, aspect)
);

CREATE TABLE IF NOT EXISTS ingest_runs (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    source         TEXT    NOT NULL,
    source_ref     TEXT    NOT NULL DEFAULT '',
    started_at     TEXT    NOT NULL,
    finished_at    TEXT,
    rows_read      INTEGER NOT NULL DEFAULT 0,
    rows_valid     INTEGER NOT NULL DEFAULT 0,
    rows_inserted  INTEGER NOT NULL DEFAULT 0,
    rows_duplicate INTEGER NOT NULL DEFAULT 0,
    rows_rejected  INTEGER NOT NULL DEFAULT 0,
    notes          TEXT    NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS ingest_rejects (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ingest_run_id INTEGER REFERENCES ingest_runs(id) ON DELETE CASCADE,
    reason        TEXT    NOT NULL,
    payload       TEXT
);

CREATE INDEX IF NOT EXISTS idx_reviews_product   ON reviews(product_id);
CREATE INDEX IF NOT EXISTS idx_reviews_date      ON reviews(review_date);
CREATE INDEX IF NOT EXISTS idx_reviews_sentiment ON reviews(sentiment);

CREATE UNIQUE INDEX IF NOT EXISTS idx_mentions_uniq    ON aspect_mentions(review_id, aspect);
CREATE INDEX IF NOT EXISTS idx_mentions_aspect         ON aspect_mentions(aspect);
CREATE INDEX IF NOT EXISTS idx_mentions_product        ON aspect_mentions(product_id);
CREATE INDEX IF NOT EXISTS idx_mentions_date           ON aspect_mentions(review_date);
CREATE INDEX IF NOT EXISTS idx_aspect_stats_aspect     ON aspect_daily_stats(aspect, stat_date);

-- ---------------------------------------------------------------------------
-- Convenience views
-- ---------------------------------------------------------------------------
CREATE VIEW IF NOT EXISTS v_aspect_summary AS
SELECT
    m.aspect,
    COUNT(*)                                                   AS mention_count,
    SUM(CASE WHEN m.sentiment = 'positive' THEN 1 ELSE 0 END)  AS pos_count,
    SUM(CASE WHEN m.sentiment = 'neutral'  THEN 1 ELSE 0 END)  AS neu_count,
    SUM(CASE WHEN m.sentiment = 'negative' THEN 1 ELSE 0 END)  AS neg_count,
    ROUND(AVG(m.severity), 3)                                  AS avg_severity,
    MAX(m.severity)                                            AS max_severity,
    SUM(m.actionable)                                          AS actionable_count
FROM aspect_mentions m
GROUP BY m.aspect;

CREATE VIEW IF NOT EXISTS v_product_health AS
SELECT
    p.product_id,
    p.review_count,
    p.avg_rating,
    p.neg_rate,
    SUM(CASE WHEN m.sentiment = 'negative' THEN 1 ELSE 0 END)  AS neg_mentions,
    COUNT(m.id)                                                AS mentions
FROM products p
LEFT JOIN aspect_mentions m ON m.product_id = p.product_id
GROUP BY p.product_id;
