"""Postgres connection + schema for the Stable Engine.

Adapted from Stable Market Board by Ryan Scott (shared within The Stable, 2026).
Math unchanged; data layer swapped Polygon->yfinance and DuckDB->Postgres.

The engine is synchronous (pandas-heavy compute run from scheduler jobs / backfill),
so it uses psycopg2 rather than the hub's async asyncpg pool. API endpoints read the
resulting `stable_*` tables via the async pool. All tables are additive and prefixed
`stable_` — nothing existing is touched.

Connection precedence: STABLE_DB_URL -> DATABASE_URL -> assembled from the hub's
DB_HOST/DB_PORT/DB_NAME/DB_USER/DB_PASSWORD env vars (as used by postgres_client).
"""

from __future__ import annotations

import os
from contextlib import contextmanager

import pandas as pd
import psycopg2
from psycopg2.extras import execute_values


def _dsn() -> str:
    url = os.getenv("STABLE_DB_URL") or os.getenv("DATABASE_URL")
    if url:
        return url
    # Assemble from the hub's discrete env vars (Railway internal networking).
    host = os.getenv("DB_HOST") or "localhost"
    port = os.getenv("DB_PORT") or "5432"
    name = os.getenv("DB_NAME") or "railway"
    user = os.getenv("DB_USER") or "postgres"
    pw = os.getenv("DB_PASSWORD") or ""
    return f"postgresql://{user}:{pw}@{host}:{port}/{name}"


@contextmanager
def connect():
    """Open a psycopg2 connection (context-managed, auto-commit on clean exit)."""
    conn = psycopg2.connect(_dsn())
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def read_df(sql: str, params: list | tuple | None = None) -> pd.DataFrame:
    """Run a read query and return a DataFrame. Uses %s placeholders (psycopg2)."""
    with connect() as conn:
        return pd.read_sql(sql, conn, params=params)


# ── Schema (Postgres) ─────────────────────────────────────────────────────────
# Column names for stable_daily_bars follow the brief: (ticker, date, o, h, l, c, v).
# The metrics columns mirror the source `metrics` table 1:1 so the ported math is
# byte-identical.
# R-IV.1587(c) build 9: stable_daily_bars' DDL is its own constant so a READ path (the prior-day
# route, services/read_only/prior_day.py) can create the table before it reads -- R-IV.1052(b),
# a read never waits on a writer -- while this module stays the table's one author.
DAILY_BARS_DDL = """CREATE TABLE IF NOT EXISTS stable_daily_bars (
    ticker  TEXT NOT NULL,
    date    DATE NOT NULL,
    o       DOUBLE PRECISION,
    h       DOUBLE PRECISION,
    l       DOUBLE PRECISION,
    c       DOUBLE PRECISION,
    v       BIGINT,
    PRIMARY KEY (ticker, date)
);
CREATE INDEX IF NOT EXISTS idx_stable_bars_date ON stable_daily_bars(date);
"""

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS stable_universe (
    ticker          TEXT PRIMARY KEY,
    name            TEXT,
    sector          TEXT,
    industry        TEXT,
    theme           TEXT,
    subtheme        TEXT,
    liquidity_tier  TEXT
);

""" + DAILY_BARS_DDL + """
CREATE TABLE IF NOT EXISTS stable_metrics (
    ticker          TEXT NOT NULL,
    date            DATE NOT NULL,
    ret_1d          DOUBLE PRECISION,
    ret_5d          DOUBLE PRECISION,
    ret_20d         DOUBLE PRECISION,
    ret_60d         DOUBLE PRECISION,
    ma_10           DOUBLE PRECISION,
    ma_20           DOUBLE PRECISION,
    ma_21           DOUBLE PRECISION,
    ma_50           DOUBLE PRECISION,
    ma_200          DOUBLE PRECISION,
    dist_ma10_pct   DOUBLE PRECISION,
    dist_ma20_pct   DOUBLE PRECISION,
    dist_ma21_pct   DOUBLE PRECISION,
    dist_ma50_pct   DOUBLE PRECISION,
    dist_ma200_pct  DOUBLE PRECISION,
    above_ma10      SMALLINT,
    above_ma20      SMALLINT,
    above_ma21      SMALLINT,
    above_ma50      SMALLINT,
    above_ma200     SMALLINT,
    atr_14          DOUBLE PRECISION,
    atr_ext_50ma    DOUBLE PRECISION,
    vol_ma_20       DOUBLE PRECISION,
    vol_ratio       DOUBLE PRECISION,
    high_20d        DOUBLE PRECISION,
    high_52w        DOUBLE PRECISION,
    new_high_20d    SMALLINT,
    new_high_52w    SMALLINT,
    rs_qqq_20d      DOUBLE PRECISION,
    rs_qqq_60d      DOUBLE PRECISION,
    rs_rsp_20d      DOUBLE PRECISION,
    rs_rsp_60d      DOUBLE PRECISION,
    PRIMARY KEY (ticker, date)
);
CREATE INDEX IF NOT EXISTS idx_stable_metrics_date ON stable_metrics(date);

CREATE TABLE IF NOT EXISTS stable_theme_scores (
    theme            TEXT NOT NULL,
    date             DATE NOT NULL,
    anchor           TEXT NOT NULL,          -- 'close' | 'provisional'
    score            DOUBLE PRECISION,
    status           TEXT,
    rank             INTEGER,
    score_1d_delta   DOUBLE PRECISION,
    n_names          INTEGER,
    breadth          DOUBLE PRECISION,
    leadership       DOUBLE PRECISION,
    momentum         DOUBLE PRECISION,
    extension_raw    DOUBLE PRECISION,
    pct_above_20ma   DOUBLE PRECISION,
    pct_above_50ma   DOUBLE PRECISION,
    pct_above_200ma  DOUBLE PRECISION,
    pct_new_high_20d DOUBLE PRECISION,
    pct_new_high_52w DOUBLE PRECISION,
    avg_ret_5d       DOUBLE PRECISION,
    avg_ret_20d      DOUBLE PRECISION,
    avg_atr_ext_50ma DOUBLE PRECISION,
    avg_rs_qqq_20d   DOUBLE PRECISION,
    as_of            TIMESTAMPTZ,
    data_age_seconds DOUBLE PRECISION,
    degraded         BOOLEAN DEFAULT FALSE,
    PRIMARY KEY (theme, date, anchor)
);
CREATE INDEX IF NOT EXISTS idx_stable_theme_scores_date ON stable_theme_scores(date);

CREATE TABLE IF NOT EXISTS stable_live_strip (
    symbol      TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,               -- 'index' | 'yield' | 'spread' | 'sector' | 'fx'
    value       DOUBLE PRECISION,            -- % change (index/sector/fx) or yield percent
    day_change  DOUBLE PRECISION,            -- indices: n/a; yields: basis points; spread: bp
    extra       DOUBLE PRECISION,            -- yields: raw level; free slot otherwise
    as_of       TIMESTAMPTZ,
    reason      TEXT,                        -- why value is NULL; rendered as UNAVAILABLE
    prior_close DOUBLE PRECISION             -- the base `value` was divided by, so it can be checked
);
-- Additive for deployments created before these columns existed: CREATE TABLE
-- IF NOT EXISTS above is a no-op on them, so they have to be added explicitly.
ALTER TABLE stable_live_strip ADD COLUMN IF NOT EXISTS reason TEXT;
ALTER TABLE stable_live_strip ADD COLUMN IF NOT EXISTS prior_close DOUBLE PRECISION;

-- Funds and bitcoin outside the session (stable_engine/ext_hours.py). Its own
-- table: stable_live_strip is keyed on symbol alone, so an extended-hours SPY row
-- there would overwrite the regular-hours one.
CREATE TABLE IF NOT EXISTS stable_ext_quotes (
    symbol       TEXT PRIMARY KEY,           -- 'SPY' ... or 'BTC-USD'; the ten futures' last rows remain (R-IV.1690)
    kind         TEXT NOT NULL,              -- 'fund' | 'crypto' ('future' | 'etf' before R-IV.1690)
    label        TEXT,
    leads        TEXT,                       -- unused since R-IV.1690
    last         DOUBLE PRECISION,
    base         DOUBLE PRECISION,           -- price at 16:00 ET of base_session
    pct          DOUBLE PRECISION,           -- last / base - 1, percent; NULL carries reason
    bar_ts       TIMESTAMPTZ,                -- the newest bar's own time (not the fetch)
    base_session DATE,
    ext_session  TEXT,                       -- fund: 'after_hours' | 'overnight' | 'pre_market' (sessions.session_at)
    reason       TEXT,
    spark        TEXT,                       -- JSON list of percent-from-base since the close
    fetched_at   TIMESTAMPTZ
);

-- The overnight line (stable_engine/overnight_line.py, build 23): ONE ROW PER READ of SPY, QQQ
-- and IWM outside the regular session (and at night of DIA, USO, GLD and IEF, R-IV.1690), kept.
-- stable_ext_quotes above holds one row per symbol and
-- is overwritten every tick, so the history lives beside it. Display only (#42).
CREATE TABLE IF NOT EXISTS stable_ext_quote_reads (
    id             BIGSERIAL PRIMARY KEY,
    symbol         TEXT NOT NULL,
    read_at        TIMESTAMPTZ NOT NULL,     -- when the hub asked
    session        TEXT NOT NULL,            -- sessions.session_at(read_at): pre_market | after_hours | overnight
    trade_date     DATE,                     -- the trading date that session belongs to
    last           DOUBLE PRECISION,
    last_trade_at  TIMESTAMPTZ,              -- the vendor's own time for `last`
    vendor_session TEXT,                     -- the vendor's market_time, verbatim
    base           DOUBLE PRECISION,         -- the last regular close
    base_date      DATE,
    pct            DOUBLE PRECISION,         -- last / base - 1, percent
    volume         BIGINT,                   -- cumulative volume as the vendor serves it
    reason         TEXT                      -- why `last` (or `pct`) is NULL
);
CREATE INDEX IF NOT EXISTS idx_stable_ext_reads_symbol_read ON stable_ext_quote_reads(symbol, read_at DESC);

-- Off-hours SPY alerts (stable_engine/offhours_alerts.py, build 24): one row per FIRED alert.
-- The unique key is the rule: one alert per direction per whole percent per night (night = the
-- regular close the move is measured from). Written before the push; the push outcome after.
CREATE TABLE IF NOT EXISTS stable_offhours_alerts (
    id          BIGSERIAL PRIMARY KEY,
    symbol      TEXT NOT NULL,
    base_date   DATE NOT NULL,            -- the regular close the move is measured from
    direction   TEXT NOT NULL,            -- 'up' | 'down'
    level       INTEGER NOT NULL,         -- whole percent: 1, 2, 3 ...
    pct         DOUBLE PRECISION NOT NULL,
    session     TEXT NOT NULL,            -- pre_market | after_hours | overnight
    price_at    TIMESTAMPTZ NOT NULL,     -- the price's own time
    fired_at    TIMESTAMPTZ NOT NULL,
    text        TEXT NOT NULL,            -- exactly what was pushed
    push_sent   BOOLEAN,
    push_reason TEXT,
    UNIQUE (symbol, base_date, direction, level)
);

-- Other markets (stable_engine/world_indexes.py, build 27): five foreign cash indexes from Yahoo.
-- The latest read per index (upserted), every read (appended: the measured lateness lives here),
-- and the per-index "sharp" figure with the date it was computed.
CREATE TABLE IF NOT EXISTS stable_world_indexes (
    symbol       TEXT PRIMARY KEY,
    label        TEXT NOT NULL,
    last         DOUBLE PRECISION,
    prev_close   DOUBLE PRECISION,
    prev_date    DATE,                     -- the index's OWN previous session (local date)
    pct          DOUBLE PRECISION,         -- last / prev_close - 1, percent
    bar_ts       TIMESTAMPTZ,              -- the newest 5-minute bar's start
    session_date DATE,                     -- that bar's local date
    lateness_s   INTEGER,                  -- fetch time minus the bar's end, measured while open
    status       TEXT,                     -- open | break | closed | holiday | unknown, at fetch
    reason       TEXT,
    fetched_at   TIMESTAMPTZ NOT NULL
);
CREATE TABLE IF NOT EXISTS stable_world_index_reads (
    id           BIGSERIAL PRIMARY KEY,
    symbol       TEXT NOT NULL,
    fetched_at   TIMESTAMPTZ NOT NULL,
    status       TEXT,
    last         DOUBLE PRECISION,
    prev_close   DOUBLE PRECISION,
    prev_date    DATE,
    pct          DOUBLE PRECISION,
    bar_ts       TIMESTAMPTZ,
    session_date DATE,
    lateness_s   INTEGER,
    reason       TEXT
);
CREATE INDEX IF NOT EXISTS idx_stable_world_reads_symbol ON stable_world_index_reads(symbol, fetched_at DESC);
CREATE TABLE IF NOT EXISTS stable_world_sharp (
    symbol      TEXT NOT NULL,
    computed_on DATE NOT NULL,
    sharp_pct   DOUBLE PRECISION NOT NULL,  -- max(1.5, p95_pct)
    p95_pct     DOUBLE PRECISION NOT NULL,  -- 95th pct of |close-to-close %|, last 500 sessions
    n_moves     INTEGER NOT NULL,
    PRIMARY KEY (symbol, computed_on)
);

CREATE TABLE IF NOT EXISTS stable_intraday_points (
    symbol  TEXT NOT NULL,
    ts      TIMESTAMPTZ NOT NULL,
    value   DOUBLE PRECISION,
    PRIMARY KEY (symbol, ts)
);
CREATE INDEX IF NOT EXISTS idx_stable_intraday_symbol_ts ON stable_intraday_points(symbol, ts);

CREATE TABLE IF NOT EXISTS stable_movers (
    side    TEXT NOT NULL,          -- 'gainer' | 'loser'
    rank    INTEGER NOT NULL,
    ticker  TEXT NOT NULL,
    pct     DOUBLE PRECISION,       -- day % change
    price   DOUBLE PRECISION,
    theme   TEXT,                   -- from universe (null if not in universe)
    as_of   TIMESTAMPTZ,
    PRIMARY KEY (side, rank)
);
-- Build 20 (R-IV.1611(e)3): the vendor's own time for each price, so the 08:00 ET pull says
-- whose change it holds (the previous session's, before the open). Additive.
ALTER TABLE stable_movers ADD COLUMN IF NOT EXISTS quote_at TIMESTAMPTZ;
"""


def init_schema() -> None:
    """Create the stable_* tables if missing. Idempotent, additive only."""
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(SCHEMA_SQL)


def upsert_bars(rows: list[tuple]) -> int:
    """Upsert (ticker, date, o, h, l, c, v) rows into stable_daily_bars."""
    if not rows:
        return 0
    sql = """
        INSERT INTO stable_daily_bars (ticker, date, o, h, l, c, v)
        VALUES %s
        ON CONFLICT (ticker, date) DO UPDATE SET
            o = EXCLUDED.o, h = EXCLUDED.h, l = EXCLUDED.l,
            c = EXCLUDED.c, v = EXCLUDED.v
    """
    with connect() as conn:
        with conn.cursor() as cur:
            execute_values(cur, sql, rows, page_size=5000)
    return len(rows)


def latest_bar_date_per_ticker() -> dict:
    """Return {ticker: latest_date} for incremental ingestion."""
    df = read_df("SELECT ticker, MAX(date) AS d FROM stable_daily_bars GROUP BY ticker")
    return {r["ticker"]: r["d"] for _, r in df.iterrows()}
