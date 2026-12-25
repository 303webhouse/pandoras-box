"""
PostgreSQL Client for Permanent Signal Logging
Stores all signals for backtesting and historical analysis
"""

import asyncpg

from models.position_status import STATUSES as _POSITION_STATUSES
from models.signal_lifecycle import STATUS_VALUES as _SIGNAL_STATUS_VALUES
from models.exit_plan import STOP_TYPES as _STOP_TYPES
from models.position_lots import (LOT_SOURCES as _LOT_SOURCES,
                                  PRINCIPAL_ENTRY_SOURCE_REGEX as _PRINCIPAL_ENTRY_SOURCE_REGEX,
                                  BROKER_REF_EXPORT_REGEX as _BROKER_REF_EXPORT_REGEX,
                                  BROKER_REF_FIDELITY_REGEX as _BROKER_REF_FIDELITY_REGEX)
import os
from typing import Optional, Dict, Any, List
from datetime import datetime, timezone
from decimal import Decimal
import json
import logging
from dotenv import load_dotenv

from utils.json_sanitize import sanitize_for_json as _sanitize_for_json
from utils.json_sanitize import dumps_jsonb
from utils.audit_actor import BOOT_MIGRATION, name_actor  # R-IV.462(b): boot writes name themselves

logger = logging.getLogger(__name__)


def iso_utc(value: datetime) -> str:
    """A datetime as ISO text WITH an offset. RV1's rule, in one place.

    A naive value is read as UTC, because that is what this database stores and what
    the writer puts there. Six modules had their own `_row_to_dict` doing a bare
    `.isoformat()`, which is the same defect copied five more times: the page's
    `Date.parse` reads an offset-less string as LOCAL, so every one of them showed
    Mountain Time readers six hours late.
    """
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def serialize_db_row(row_dict: Dict) -> Dict:
    """Convert a database row to a JSON-serializable dict.

    RV1 (R-IV.566(e)1): A NAIVE TIMESTAMP IS SERIALIZED AS UTC, WITH THE OFFSET.

    Ten of the twelve timestamp columns on `signals` are `timestamp without time
    zone`, and `_normalize_timestamp_for_db` below writes them as UTC-naive on
    purpose. `isoformat()` on a naive datetime emits no offset, so the page's
    `Date.parse` reads "2026-09-24T19:45:00" as LOCAL time -- and in Mountain Time
    every signal on the River showed six hours late. A signal fired at 19:45Z read
    19:45 MT instead of 13:45 MT.

    Stamping UTC here is the narrow fix and it is correct for every column this
    serializer touches, because the writer is the one that made them naive-UTC. The
    wide fix is migrating the columns to `timestamptz`, which is a data migration on
    a 23,000-row table and a separate piece of work.

    An AWARE datetime is untouched: its offset is already right, and re-stamping one
    would be the same error in the other direction.
    """
    result = {}
    for key, value in row_dict.items():
        if isinstance(value, datetime):
            result[key] = iso_utc(value)
        elif isinstance(value, Decimal):
            result[key] = float(value)
        elif value is None:
            result[key] = None
        else:
            result[key] = value
    return result


def _normalize_timestamp_for_db(raw_timestamp: Any) -> datetime:
    """
    Normalize signal timestamps for PostgreSQL TIMESTAMP columns.

    Database schema uses TIMESTAMP (without timezone), so we always write a
    UTC-naive datetime to avoid offset-aware/naive adapter errors in asyncpg.
    """
    timestamp = raw_timestamp
    if isinstance(timestamp, str):
        normalized = timestamp.strip()
        if normalized.endswith("Z"):
            normalized = normalized[:-1] + "+00:00"
        timestamp = datetime.fromisoformat(normalized)

    if not isinstance(timestamp, datetime):
        timestamp = datetime.utcnow()

    if timestamp.tzinfo is not None:
        timestamp = timestamp.astimezone(timezone.utc).replace(tzinfo=None)

    return timestamp


async def _build_calendar_metadata(timestamp: datetime, ticker: Optional[str]) -> Dict[str, Any]:
    """
    Compute calendar context fields for signal archival.

    Falls back safely so signal persistence never fails on enrichment errors.
    """
    defaults = {
        "day_of_week": timestamp.weekday(),
        "hour_of_day": timestamp.hour,
        "is_opex_week": False,
        "days_to_earnings": None,
        "market_event": None,
    }
    try:
        from analytics.calendar_context import get_signal_calendar_fields

        fields = await get_signal_calendar_fields(timestamp, ticker or "")
        if isinstance(fields, dict):
            defaults.update(fields)
    except Exception as exc:
        logger.debug("Calendar enrichment skipped for %s: %s", ticker, exc)
    return defaults

# Load environment variables from .env file
load_dotenv(os.path.join(os.path.dirname(__file__), '..', '..', 'config', '.env'))

# PostgreSQL configuration
DB_HOST = os.getenv("DB_HOST") or "localhost"
DB_PORT = int(os.getenv("DB_PORT") or 5432)
DB_NAME = os.getenv("DB_NAME") or "pandoras_box"
DB_USER = os.getenv("DB_USER") or "postgres"
DB_PASSWORD = os.getenv("DB_PASSWORD") or "postgres"

# Global connection pool
_db_pool: Optional[asyncpg.Pool] = None


def _numeric_text(value) -> str:
    """How a Python value is written into a NUMERIC column (R-IV.463(e), first finding).

    asyncpg's own encoder writes a float by its EXACT BINARY EXPANSION, so 34.81 was stored as
    34.81000000000000227373675443232059478759765625 and 0.015 as 0.0149999999999999994448...
    Measured 2026-09-19: 171 of 407 realized figures in the book carried such residue, 204 of
    452 entry prices, 192 of 326 lot prices. repr() is the shortest decimal that reads back as
    the same float -- what the writer meant. The same class as the quantity fix: the book holds
    the number that was given, not an artefact of how it travelled.

    float() first: a numpy float64 is a float, and its repr under NumPy 2 is "np.float64(...)".
    """
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, float):
        return repr(float(value))
    return str(value)


_BOOT_ROW_ID: Optional[int] = None


async def _record_boot(conn) -> None:
    """Record THIS boot before anything else is attempted (R-IV.464(f), R-IV.465 follow-up).

    It was written inside the schema loop and so was only written when the schema work reached
    it: the deploys of 2026-09-20 recorded themselves, and the restart at 15:21:32 UTC that ran
    for the next 53 hours did not. **A record that exists only when everything else worked is not
    a record of what happened.** It is now the first write of the boot, in its own transaction,
    and a failure here is logged and never blocks startup.

    The row is completed at the end of init_database. A row that never gains its completion note
    is a boot whose schema init did not finish -- readable in SQL, without a console.
    """
    global _BOOT_ROW_ID
    _BOOT_ROW_ID = None
    sha = (os.getenv("RAILWAY_GIT_COMMIT_SHA") or os.getenv("GIT_COMMIT_SHA")
           or os.getenv("SOURCE_COMMIT") or "")
    try:
        async with conn.transaction():
            await conn.execute("SELECT set_config('app.actor', $1, true)", "boot-migration")
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS service_boots (
                    id          BIGSERIAL   PRIMARY KEY,
                    booted_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    commit_sha  TEXT,
                    note        TEXT
                )""")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_service_boots_at ON service_boots (booted_at DESC)")
            _BOOT_ROW_ID = await conn.fetchval(
                "INSERT INTO service_boots (commit_sha, note) VALUES ($1, $2) RETURNING id",
                sha[:40] or None, "boot")
    except Exception as e:
        print(f"WARNING: boot not recorded: {type(e).__name__}: {e}")


async def _mark_schema_ready(conn) -> None:
    """The boot's row gains its completion note once the schema work is done."""
    if _BOOT_ROW_ID is None:
        return
    try:
        await conn.execute(
            "UPDATE service_boots SET note = $1 WHERE id = $2",
            "boot; schema init complete", _BOOT_ROW_ID)
    except Exception as e:
        print(f"WARNING: boot completion not recorded: {type(e).__name__}: {e}")


async def _init_connection(conn) -> None:
    """Every pooled connection writes NUMERIC through _numeric_text and reads it as Decimal
    (unchanged). Text format; arrays of numeric (breakeven) use the same codec -- both verified
    read-only against production 2026-09-19 before this shipped."""
    await conn.set_type_codec("numeric", encoder=_numeric_text, decoder=Decimal,
                              schema="pg_catalog", format="text")

#: R-IV.1580(c)2: HOW LONG ANY CALLER MAY WAIT FOR A POOL CONNECTION, IN SECONDS.
#:
#: asyncpg's own default is to wait forever, and on 2026-12-03 that is what happened: ten
#: overlapping notables renders each held one connection and waited for a second, nothing was
#: ever released, and every database read and write in the app -- both capture jobs included --
#: queued silently behind them from 16:11Z until a restart at 05:56Z the next day. /health hung
#: with them, so nothing reported anything.
#:
#: Thirty seconds because it is the pool's own `statement_timeout` below: no single statement
#: can keep a connection longer than that, so in a working pool a connection comes free well
#: inside it. A wait longer than that means connections are held and not being given back, and
#: the right answer then is an error the caller can see, not a queue. It also ends a wedge by
#: itself: a caller that gives up releases the connection it was holding.
ACQUIRE_TIMEOUT_S = 30.0

#: How long /health's own probe waits for a connection before it calls the pool exhausted.
#: Short, because /health must answer while the pool is wedged; that is the point of it.
POOL_PROBE_TIMEOUT_S = 5.0


class _TimedPool(asyncpg.pool.Pool):
    """asyncpg's Pool with a default acquire timeout (R-IV.1580(c)2).

    asyncpg takes the timeout per call only (`acquire(timeout=...)`) and the pool has
    `__slots__`, so there is no setting and no instance patch: every `pool.acquire()` in the
    backend and asyncpg's own pool-level `fetch`/`execute`/... (which call `self.acquire()`)
    get it here, without editing each caller. An explicit timeout is kept.
    """

    __slots__ = ()

    def acquire(self, *, timeout=None):
        return super().acquire(timeout=ACQUIRE_TIMEOUT_S if timeout is None else timeout)


async def pool_probe(timeout: float = POOL_PROBE_TIMEOUT_S) -> Dict[str, Any]:
    """Can a caller get a connection right now? Read by /health before any database block.

    `exhausted` is the 12-03 wedge: the pool exists and the database may be fine, but no
    connection comes free within `timeout`. Never raises.
    """
    import asyncio
    import time

    pool = _db_pool
    if pool is None:
        return {"state": "not_created"}
    out: Dict[str, Any] = {}
    try:
        out.update(size=pool.get_size(), idle=pool.get_idle_size(), max=pool.get_max_size())
    except Exception:
        pass
    t0 = time.monotonic()
    try:
        async with pool.acquire(timeout=timeout) as conn:
            await conn.fetchval("SELECT 1", timeout=timeout)
        out.update(state="ok", wait_ms=round((time.monotonic() - t0) * 1000))
    except (asyncio.TimeoutError, TimeoutError):
        out.update(state="exhausted", waited_s=round(time.monotonic() - t0, 1),
                   reason="no pool connection came free within %gs" % timeout)
    except Exception as exc:
        out.update(state="error", error=type(exc).__name__)
    return out


async def get_postgres_client() -> asyncpg.Pool:
    """Get or create PostgreSQL connection pool"""
    global _db_pool
    
    if _db_pool is None:
        # `asyncpg.create_pool(...)` is `Pool(...)` with these same defaults; the subclass is
        # built the same way so that every acquire carries ACQUIRE_TIMEOUT_S.
        _db_pool = await _TimedPool(
            host=DB_HOST,
            port=DB_PORT,
            database=DB_NAME,
            user=DB_USER,
            password=DB_PASSWORD,
            min_size=2,
            max_size=10,
            max_queries=50000,
            max_inactive_connection_lifetime=300.0,
            setup=None,
            loop=None,
            connection_class=asyncpg.connection.Connection,
            record_class=asyncpg.Record,
            init=_init_connection,          # R-IV.463(e): NUMERIC gets the number, not its float
            server_settings={
                'idle_in_transaction_session_timeout': '300000',  # 5 min — kill zombie transactions
                'statement_timeout': '30000',  # 30s — prevent runaway queries
            },
        )
    
    return _db_pool

async def close_postgres_client():
    """Close PostgreSQL connection pool"""
    global _db_pool
    if _db_pool:
        await _db_pool.close()
        _db_pool = None

async def init_database():
    """
    Initialize database schema
    Run this once on first deployment
    """
    pool = await get_postgres_client()

    async with pool.acquire() as conn:
        # Safety: fail fast on lock contention instead of blocking the table indefinitely.
        # Without this, ALTER TABLE can hold ACCESS EXCLUSIVE lock for hours if another
        # query is running, blocking ALL reads and writes to the table.
        await _record_boot(conn)            # R-IV.464(f): this boot, named by its build
        await conn.execute("SET lock_timeout = '5s'")
        # Temporarily raise statement_timeout for DDL (CREATE TABLE can be slow on first run)
        await conn.execute("SET statement_timeout = '60s'")

        # Signals table - logs every trade recommendation
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS signals (
                id SERIAL PRIMARY KEY,
                signal_id VARCHAR(255) UNIQUE NOT NULL,
                timestamp TIMESTAMP NOT NULL,
                strategy VARCHAR(100) NOT NULL,
                ticker VARCHAR(20) NOT NULL,
                asset_class VARCHAR(20) NOT NULL,
                direction VARCHAR(10) NOT NULL,
                signal_type VARCHAR(50) NOT NULL,
                entry_price DECIMAL(10, 2),
                stop_loss DECIMAL(10, 2),
                target_1 DECIMAL(10, 2),
                target_2 DECIMAL(10, 2),
                risk_reward DECIMAL(5, 2),
                timeframe VARCHAR(20),
                bias_level VARCHAR(50),
                adx DECIMAL(5, 2),
                line_separation DECIMAL(10, 2),
                user_action VARCHAR(20),
                dismissed_at TIMESTAMP,
                selected_at TIMESTAMP,
                day_of_week INTEGER,
                hour_of_day INTEGER,
                is_opex_week BOOLEAN DEFAULT FALSE,
                days_to_earnings INTEGER,
                market_event TEXT,
                created_at TIMESTAMP DEFAULT NOW()
            )
        """)
        
        # Positions table - tracks selected trades
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS positions (
                id SERIAL PRIMARY KEY,
                signal_id VARCHAR(255) NOT NULL,
                ticker VARCHAR(20) NOT NULL,
                direction VARCHAR(10) NOT NULL,
                entry_price DECIMAL(10, 2),
                entry_time TIMESTAMP,
                exit_price DECIMAL(10, 2),
                exit_time TIMESTAMP,
                stop_loss DECIMAL(10, 2),
                target_1 DECIMAL(10, 2),
                quantity DECIMAL(18, 8),
                realized_pnl DECIMAL(10, 2),
                status VARCHAR(20),
                broker VARCHAR(50),
                created_at TIMESTAMP DEFAULT NOW(),
                FOREIGN KEY (signal_id) REFERENCES signals(signal_id)
            )
        """)

        # Trades table - user execution archive for analytics workflows.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS trades (
                id SERIAL PRIMARY KEY,
                signal_id VARCHAR(255),
                ticker VARCHAR(20) NOT NULL,
                direction VARCHAR(10),
                status VARCHAR(20) DEFAULT 'open',
                account VARCHAR(50),
                structure TEXT,
                signal_source TEXT,
                entry_price DECIMAL(10, 2),
                stop_loss DECIMAL(10, 2),
                target_1 DECIMAL(10, 2),
                quantity DECIMAL(18, 8),
                opened_at TIMESTAMPTZ DEFAULT NOW(),
                closed_at TIMESTAMPTZ,
                exit_price DECIMAL(10, 2),
                pnl_dollars DECIMAL(12, 2),
                pnl_percent DECIMAL(8, 3),
                rr_achieved DECIMAL(8, 3),
                exit_reason TEXT,
                bias_at_entry VARCHAR(50),
                risk_amount DECIMAL(12, 2),
                risk_pct DECIMAL(8, 3),
                account_balance_at_open DECIMAL(12, 2),
                notes TEXT
            )
        """)

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_trades_ticker_status
                ON trades(ticker, status);
        """)

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_trades_account
                ON trades(account);
        """)

        # Price history for backtesting and benchmark derivation.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS price_history (
                id SERIAL PRIMARY KEY,
                ticker TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                timestamp TIMESTAMPTZ NOT NULL,
                open REAL,
                high REAL,
                low REAL,
                close REAL,
                volume REAL,
                UNIQUE(ticker, timeframe, timestamp)
            )
        """)

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_price_ticker_tf
                ON price_history(ticker, timeframe, timestamp);
        """)

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_price_timeframe_timestamp
                ON price_history(timeframe, timestamp);
        """)

        # Multi-leg execution journal linked to trades.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS trade_legs (
                id SERIAL PRIMARY KEY,
                trade_id INTEGER REFERENCES trades(id) NOT NULL,
                timestamp TIMESTAMPTZ NOT NULL,
                action TEXT NOT NULL,
                direction TEXT NOT NULL,
                quantity REAL NOT NULL,
                price REAL NOT NULL,
                strike REAL,
                expiry DATE,
                leg_type TEXT,
                commission REAL DEFAULT 0,
                notes TEXT
            )
        """)

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_legs_trade
                ON trade_legs(trade_id);
        """)

        # Benchmark time-series for performance comparison.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS benchmarks (
                id SERIAL PRIMARY KEY,
                timestamp TIMESTAMPTZ NOT NULL,
                benchmark TEXT NOT NULL,
                cumulative_return REAL
            )
        """)

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_benchmarks_ts
                ON benchmarks(benchmark, timestamp);
        """)

        # Portfolio-level risk snapshots.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS portfolio_snapshots (
                id SERIAL PRIMARY KEY,
                timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                account TEXT NOT NULL,
                total_positions INTEGER,
                net_delta REAL,
                total_risk REAL,
                risk_pct_of_account REAL,
                largest_position_pct REAL,
                sector_exposure JSONB DEFAULT '{}'::jsonb,
                direction_exposure JSONB DEFAULT '{}'::jsonb,
                correlated_positions INTEGER,
                max_correlated_loss REAL
            )
        """)

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_portfolio_ts
                ON portfolio_snapshots(account, timestamp);
        """)

        # R-IV.1665(e)1: each account's largest bet as a share of its own value, one row a session
        # (analytics/portfolio_monitor.py). portfolio_snapshots above keeps its old rows; nothing writes it.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS correlated_risk_daily (
                session_date DATE NOT NULL,
                account TEXT NOT NULL,
                taken_at TIMESTAMPTZ NOT NULL,
                state TEXT NOT NULL,
                reason TEXT,
                name TEXT,
                themed BOOLEAN,
                side TEXT,
                lines INTEGER,
                usd NUMERIC,
                account_value NUMERIC,
                pct NUMERIC,
                unknown_lines INTEGER NOT NULL DEFAULT 0,
                over_line BOOLEAN NOT NULL DEFAULT FALSE,
                PRIMARY KEY (session_date, account)
            )
        """)

        # Strategy health snapshots (rolling quality scores per signal source).
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS strategy_health (
                id SERIAL PRIMARY KEY,
                source TEXT NOT NULL,
                window_days INTEGER NOT NULL DEFAULT 30,
                signals_count INTEGER NOT NULL DEFAULT 0,
                outcomes_count INTEGER NOT NULL DEFAULT 0,
                accuracy REAL,
                false_signal_rate REAL,
                expectancy REAL,
                avg_mfe_pct REAL,
                avg_mae_pct REAL,
                mfe_mae_ratio REAL,
                regime_breakdown JSONB DEFAULT '{}'::jsonb,
                convergence_signals INTEGER DEFAULT 0,
                convergence_accuracy REAL,
                grade VARCHAR(2) NOT NULL,
                computed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_strategy_health_source_time
                ON strategy_health(source, computed_at DESC);
        """)

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_strategy_health_computed_at
                ON strategy_health(computed_at DESC);
        """)

        # Strategy health alerts for degraded grades and grade transitions.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS health_alerts (
                id SERIAL PRIMARY KEY,
                source TEXT NOT NULL,
                previous_grade VARCHAR(2),
                new_grade VARCHAR(2) NOT NULL,
                threshold_trigger TEXT NOT NULL,
                message TEXT,
                metadata JSONB DEFAULT '{}'::jsonb,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                resolved_at TIMESTAMPTZ
            )
        """)

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_health_alerts_source_created
                ON health_alerts(source, created_at DESC);
        """)

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_health_alerts_unresolved
                ON health_alerts(resolved_at)
                WHERE resolved_at IS NULL;
        """)

        # Unusual Whales screenshot intelligence snapshots (vision-extracted context).
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS uw_snapshots (
                id SERIAL PRIMARY KEY,
                timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                dashboard_type TEXT NOT NULL,
                time_slot TEXT,
                extracted_data JSONB NOT NULL DEFAULT '{}'::jsonb,
                raw_summary TEXT,
                signal_alignment TEXT
            )
        """)

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_uw_snap_ts
                ON uw_snapshots(timestamp, dashboard_type);
        """)
        
        # TICK history table
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS tick_history (
                id SERIAL PRIMARY KEY,
                date DATE UNIQUE NOT NULL,
                tick_high INTEGER NOT NULL,
                tick_low INTEGER NOT NULL,
                range_type VARCHAR(20) NOT NULL,
                created_at TIMESTAMP DEFAULT NOW()
            )
        """)
        
        # Bias history table
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS bias_history (
                id SERIAL PRIMARY KEY,
                timestamp TIMESTAMP NOT NULL,
                timeframe VARCHAR(20) NOT NULL,
                bias_level VARCHAR(50) NOT NULL,
                supporting_data JSONB,
                created_at TIMESTAMP DEFAULT NOW()
            )
        """)

        # Factor history table (Pivot factor updates)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS factor_history (
                id SERIAL PRIMARY KEY,
                factor_name VARCHAR(50) NOT NULL,
                score FLOAT NOT NULL,
                bias VARCHAR(20) NOT NULL,
                data JSONB,
                collected_at TIMESTAMP NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_factor_history_name_time
                ON factor_history (factor_name, collected_at DESC);
        """)

        # Factor readings table (normalized history for weekly integrity audits)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS factor_readings (
                id SERIAL PRIMARY KEY,
                factor_id TEXT NOT NULL,
                timestamp TIMESTAMP NOT NULL,
                score FLOAT NOT NULL,
                signal TEXT,
                source TEXT,
                metadata JSONB,
                created_at TIMESTAMP DEFAULT NOW()
            )
        """)

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_factor_readings_factor_time
                ON factor_readings (factor_id, timestamp DESC);
        """)

        # Composite bias history
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS bias_composite_history (
                id SERIAL PRIMARY KEY,
                composite_score FLOAT NOT NULL,
                bias_level VARCHAR(20) NOT NULL,
                bias_numeric INTEGER NOT NULL,
                active_factors TEXT[] NOT NULL,
                stale_factors TEXT[] NOT NULL,
                velocity_multiplier FLOAT NOT NULL DEFAULT 1.0,
                override VARCHAR(20),
                confidence VARCHAR(10) NOT NULL,
                factor_scores JSONB NOT NULL,
                created_at TIMESTAMP DEFAULT NOW()
            )
        """)

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_bias_history_created
                ON bias_composite_history(created_at);
        """)

        # Watchlist tickers (primary source of ticker membership)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS watchlist_tickers (
                id SERIAL PRIMARY KEY,
                symbol VARCHAR(10) NOT NULL,
                sector VARCHAR(100) NOT NULL DEFAULT 'Uncategorized',
                source VARCHAR(20) NOT NULL DEFAULT 'manual',
                muted BOOLEAN NOT NULL DEFAULT false,
                priority VARCHAR(20) NOT NULL DEFAULT 'normal',
                added_at TIMESTAMP DEFAULT NOW(),
                muted_at TIMESTAMP,
                position_id INTEGER,
                notes VARCHAR(200),
                UNIQUE(symbol)
            )
        """)

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_watchlist_tickers_sector
                ON watchlist_tickers(sector);
        """)

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_watchlist_tickers_source
                ON watchlist_tickers(source);
        """)

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_watchlist_tickers_muted
                ON watchlist_tickers(muted);
        """)

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_watchlist_tickers_priority
                ON watchlist_tickers(priority);
        """)

        # Signal outcomes table (historical hit rate tracking)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS signal_outcomes (
                id SERIAL PRIMARY KEY,
                signal_id VARCHAR(100) NOT NULL,
                symbol VARCHAR(10) NOT NULL,
                signal_type VARCHAR(50) NOT NULL,
                direction VARCHAR(10) NOT NULL,
                cta_zone VARCHAR(30),
                entry DECIMAL(12, 2),
                stop DECIMAL(12, 2),
                t1 DECIMAL(12, 2),
                t2 DECIMAL(12, 2),
                invalidation_level DECIMAL(12, 2),
                created_at TIMESTAMP NOT NULL,
                outcome VARCHAR(20),
                outcome_at TIMESTAMP,
                outcome_price DECIMAL(12, 2),
                max_favorable DECIMAL(12, 2),
                max_adverse DECIMAL(12, 2),
                days_to_outcome INTEGER,
                UNIQUE(signal_id)
            )
        """)

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_signal_outcomes_symbol
                ON signal_outcomes(symbol);
        """)

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_signal_outcomes_type
                ON signal_outcomes(signal_type);
        """)

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_signal_outcomes_outcome
                ON signal_outcomes(outcome);
        """)
        
        # Add new columns to signals table for Trade Ideas enhancement
        # These are added separately to support existing databases
        # Wrapped in try/except: if lock_timeout fires, skip rather than crash startup
        try:
            await conn.execute("""
                ALTER TABLE signals
                ADD COLUMN IF NOT EXISTS score DECIMAL(5, 2),
                ADD COLUMN IF NOT EXISTS bias_alignment VARCHAR(20),
                ADD COLUMN IF NOT EXISTS triggering_factors JSONB,
                ADD COLUMN IF NOT EXISTS actual_entry_price DECIMAL(10, 2),
                ADD COLUMN IF NOT EXISTS actual_exit_price DECIMAL(10, 2),
                ADD COLUMN IF NOT EXISTS actual_stop_hit BOOLEAN,
                ADD COLUMN IF NOT EXISTS trade_outcome VARCHAR(20),
                ADD COLUMN IF NOT EXISTS loss_reason VARCHAR(50),
                ADD COLUMN IF NOT EXISTS notes TEXT,
                ADD COLUMN IF NOT EXISTS bias_at_signal JSONB,
                ADD COLUMN IF NOT EXISTS day_of_week INTEGER,
                ADD COLUMN IF NOT EXISTS hour_of_day INTEGER,
                ADD COLUMN IF NOT EXISTS is_opex_week BOOLEAN DEFAULT FALSE,
                ADD COLUMN IF NOT EXISTS days_to_earnings INTEGER,
                ADD COLUMN IF NOT EXISTS market_event TEXT
            """)
        except Exception as e:
            print(f"WARNING: signals ALTER TABLE 1 skipped (lock timeout?): {e}")

        # Phase 4: Trade Ideas lifecycle columns on existing signals table
        try:
            await conn.execute("""
                ALTER TABLE signals
                ADD COLUMN IF NOT EXISTS status VARCHAR(30) DEFAULT 'ACTIVE',
                ADD COLUMN IF NOT EXISTS expires_at TIMESTAMP,
                ADD COLUMN IF NOT EXISTS enrichment_data JSONB,
                ADD COLUMN IF NOT EXISTS enriched_at TIMESTAMP,
                ADD COLUMN IF NOT EXISTS committee_run_id VARCHAR(100),
                ADD COLUMN IF NOT EXISTS committee_data JSONB,
                ADD COLUMN IF NOT EXISTS committee_requested_at TIMESTAMP,
                ADD COLUMN IF NOT EXISTS committee_completed_at TIMESTAMP,
                ADD COLUMN IF NOT EXISTS pending_trade_id VARCHAR(100),
                ADD COLUMN IF NOT EXISTS decided_at TIMESTAMP,
                ADD COLUMN IF NOT EXISTS decision_source VARCHAR(20),
                ADD COLUMN IF NOT EXISTS source VARCHAR(50) DEFAULT 'tradingview',
                ADD COLUMN IF NOT EXISTS regime VARCHAR(30),
                ADD COLUMN IF NOT EXISTS confluence_score DECIMAL(5, 2),
                ADD COLUMN IF NOT EXISTS score_v2 DECIMAL(5, 2),
                ADD COLUMN IF NOT EXISTS score_v2_factors JSONB,
                ADD COLUMN IF NOT EXISTS signal_category VARCHAR(20) DEFAULT 'TRADE_SETUP'
            """)
        except Exception as e:
            print(f"WARNING: signals ALTER TABLE 2 skipped (lock timeout?): {e}")

        # Phase 4: Indexes for Trade Ideas feed queries
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_signals_status ON signals(status);
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_signals_status_score ON signals(status, score DESC NULLS LAST);
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_signals_expires ON signals(expires_at) WHERE expires_at IS NOT NULL;
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_signals_source ON signals(source);
        """)

        # ZEUS Phase 5: ADX value for Artemis regime filter + outcome analysis
        try:
            await conn.execute("""
                ALTER TABLE signals
                ADD COLUMN IF NOT EXISTS adx_value FLOAT
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_signals_adx
                ON signals(adx_value) WHERE adx_value IS NOT NULL
            """)
        except Exception as e:
            print(f"WARNING: signals adx_value migration skipped: {e}")

        # ZEUS Phase 5: audit columns for ADX score-ceiling and feed-tier ceiling
        try:
            await conn.execute("""
                ALTER TABLE signals
                ADD COLUMN IF NOT EXISTS feed_tier_ceiling TEXT,
                ADD COLUMN IF NOT EXISTS score_ceiling_reason TEXT
            """)
        except Exception as e:
            print(f"WARNING: signals ceiling audit columns migration skipped: {e}")

        # ARTEMIS mode (R-IV.1198(b), salvage fix-first #4; mirrors migrations/054).
        #
        # webhooks/tradingview.py has populated `signal_data["artemis_mode"]` since Artemis
        # shipped, and the INSERT bound 40 named columns with this one not among them -- so the
        # value was built, logged once, and discarded at the write. The field was the only thing
        # separating a Normal fire (trend plus a confirmation candle at the VWAP band) from a
        # Flush fire (exhaustion reversal after a 3%+ move into the band), which is the
        # distinction every Artemis outcome question turns on.
        #
        # TEXT, NOT VARCHAR(n), deliberately. The value reaches here from a webhook payload via
        # `(alert.mode or "Normal").capitalize()`, so its length is the sender's choice. On a
        # VARCHAR a long one raises inside the INSERT, and log_signal re-raises by design --
        # which would mean losing the whole SIGNAL over a label. A label must never be able to
        # reject a fire.
        #
        # NO BACKFILL (R-IV.1198(b)): the field starts recording at the deploy. Rows written
        # before it are NULL, and NULL here means "not recorded", never "Normal".
        try:
            await conn.execute("""
                ALTER TABLE signals
                ADD COLUMN IF NOT EXISTS artemis_mode TEXT
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_signals_artemis_mode
                ON signals(artemis_mode) WHERE artemis_mode IS NOT NULL
            """)
        except Exception as e:
            print(f"WARNING: signals artemis_mode migration skipped: {e}")

        # R-IV.1443(c): signals.outcome_source_valid admits 'UNGRADEABLE' (mirrors
        # migrations/056). Widens only when the live definition lacks a value; never raises.
        from database.outcome_source_check import ensure_outcome_source_check
        await ensure_outcome_source_check(conn)

        # R-IV.1443(b)3: every grade names the grader that produced it (mirrors migrations/057).
        # Metadata-only ADD COLUMN; lock_timeout so a busy table cannot stall the boot. If it
        # does not land, score_signals still grades, without the version, and logs it.
        try:
            async with conn.transaction():
                await conn.execute("SET LOCAL lock_timeout = '5s'")
                await conn.execute(
                    "ALTER TABLE signal_outcomes ADD COLUMN IF NOT EXISTS grader_version TEXT")
        except Exception as e:
            print(f"WARNING: signal_outcomes.grader_version migration skipped: {e}")

        # One-time cleanup: expire stuck COMMITTEE_REVIEW signals from April 2026 credit outage
        try:
            await conn.execute("""
                UPDATE signals
                SET status = 'EXPIRED',
                    notes = COALESCE(notes, '') || ' | Auto-expired 2026-04-21: stuck COMMITTEE_REVIEW (7+ days, credit outage)'
                WHERE signal_id IN ('HG_SNOW_20260414_131507', 'ARTEMIS_CRM_20260416_141203_140577')
                  AND status = 'COMMITTEE_REVIEW'
            """)
        except Exception as e:
            print(f"WARNING: stuck-signal cleanup skipped: {e}")

        # One-time cleanup: expire stale PENDING_REVIEW backlog (2026-04-22 threshold-raise)
        # 156 signals stuck in pre-ZEUS PENDING_REVIEW queue, none reviewed in 7+ days
        try:
            await conn.execute("""
                UPDATE signals
                SET status = 'EXPIRED',
                    notes = COALESCE(notes, '') || ' | Auto-expired 2026-04-22: stale PENDING_REVIEW backlog (pre-threshold-raise cleanup)'
                WHERE status = 'PENDING_REVIEW'
                  AND timestamp < NOW() - INTERVAL '7 days'
            """)
        except Exception as e:
            print(f"WARNING: PENDING_REVIEW backlog cleanup skipped: {e}")

        # Backfill: existing signals without status get ACTIVE if undecided, DISMISSED/SELECTED if acted on
        await conn.execute("""
            UPDATE signals SET status = 'DISMISSED' WHERE status IS NULL AND user_action = 'DISMISSED'
        """)
        await conn.execute("""
            UPDATE signals SET status = 'ACCEPTED_OPTIONS' WHERE status IS NULL AND user_action = 'SELECTED'
        """)
        await conn.execute("""
            UPDATE signals SET status = 'ACTIVE' WHERE status IS NULL AND user_action IS NULL
        """)

        # Add recommendation capture fields to the trade journal table.
        try:
            await conn.execute("""
                ALTER TABLE IF EXISTS trades
                ADD COLUMN IF NOT EXISTS pivot_recommendation TEXT,
                ADD COLUMN IF NOT EXISTS pivot_conviction TEXT,
                ADD COLUMN IF NOT EXISTS full_context JSONB DEFAULT '{}'::jsonb
            """)
        except Exception as e:
            print(f"WARNING: trades ALTER TABLE skipped: {e}")

        await conn.execute("""
            ALTER TABLE IF EXISTS trades
            ADD COLUMN IF NOT EXISTS structure TEXT,
            ADD COLUMN IF NOT EXISTS signal_source TEXT,
            ADD COLUMN IF NOT EXISTS origin TEXT DEFAULT 'manual',
            ADD COLUMN IF NOT EXISTS strike DECIMAL(10, 2),
            ADD COLUMN IF NOT EXISTS expiry DATE,
            ADD COLUMN IF NOT EXISTS short_strike DECIMAL(10, 2),
            ADD COLUMN IF NOT EXISTS long_strike DECIMAL(10, 2),
            ADD COLUMN IF NOT EXISTS exit_price DECIMAL(10, 2),
            ADD COLUMN IF NOT EXISTS pnl_dollars DECIMAL(12, 2),
            ADD COLUMN IF NOT EXISTS pnl_percent DECIMAL(8, 3),
            ADD COLUMN IF NOT EXISTS rr_achieved DECIMAL(8, 3),
            ADD COLUMN IF NOT EXISTS exit_reason TEXT,
            ADD COLUMN IF NOT EXISTS bias_at_entry VARCHAR(50),
            ADD COLUMN IF NOT EXISTS risk_amount DECIMAL(12, 2),
            ADD COLUMN IF NOT EXISTS risk_pct DECIMAL(8, 3),
            ADD COLUMN IF NOT EXISTS account_balance_at_open DECIMAL(12, 2)
        """)

        await conn.execute("""
            UPDATE trades
            SET origin = 'manual'
            WHERE origin IS NULL
        """)
        
        # Add new columns to positions table for enhanced tracking
        await conn.execute("""
            ALTER TABLE positions
            ADD COLUMN IF NOT EXISTS strategy VARCHAR(100),
            ADD COLUMN IF NOT EXISTS asset_class VARCHAR(20),
            ADD COLUMN IF NOT EXISTS signal_type VARCHAR(50),
            ADD COLUMN IF NOT EXISTS bias_level VARCHAR(50),
            ADD COLUMN IF NOT EXISTS target_2 DECIMAL(10, 2),
            ADD COLUMN IF NOT EXISTS actual_entry_price DECIMAL(10, 2),
            ADD COLUMN IF NOT EXISTS actual_exit_price DECIMAL(10, 2),
            ADD COLUMN IF NOT EXISTS trade_outcome VARCHAR(20),
            ADD COLUMN IF NOT EXISTS loss_reason VARCHAR(50),
            ADD COLUMN IF NOT EXISTS notes TEXT,
            ADD COLUMN IF NOT EXISTS quantity_closed DECIMAL(18, 8) DEFAULT 0,
            ADD COLUMN IF NOT EXISTS bias_at_open JSONB,
            ADD COLUMN IF NOT EXISTS bias_at_close JSONB
        """)

        # Ensure crypto position sizing supports fractional quantities.
        await conn.execute("""
            ALTER TABLE positions
            ALTER COLUMN quantity TYPE DECIMAL(18, 8) USING quantity::DECIMAL(18, 8)
        """)
        await conn.execute("""
            ALTER TABLE positions
            ALTER COLUMN quantity_closed TYPE DECIMAL(18, 8) USING quantity_closed::DECIMAL(18, 8)
        """)
        
        # Create indexes for efficient queries
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_signals_score ON signals(score DESC NULLS LAST);
            CREATE INDEX IF NOT EXISTS idx_signals_user_action ON signals(user_action);
            CREATE INDEX IF NOT EXISTS idx_signals_created_at ON signals(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_signals_ticker ON signals(ticker);
            CREATE INDEX IF NOT EXISTS idx_signals_strategy ON signals(strategy);
            CREATE INDEX IF NOT EXISTS idx_signals_calendar ON signals(day_of_week, hour_of_day);
            CREATE INDEX IF NOT EXISTS idx_positions_status ON positions(status);
            CREATE INDEX IF NOT EXISTS idx_positions_ticker ON positions(ticker);
            CREATE INDEX IF NOT EXISTS idx_trades_status ON trades(status);
            CREATE INDEX IF NOT EXISTS idx_trades_structure ON trades(structure);
            CREATE INDEX IF NOT EXISTS idx_trades_signal_source ON trades(signal_source);
        """)

        # Brief 07: Account balances across all brokerages
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS account_balances (
                id SERIAL PRIMARY KEY,
                account_name TEXT NOT NULL UNIQUE,
                broker TEXT NOT NULL,
                balance NUMERIC(12,2) NOT NULL,
                cash NUMERIC(12,2),
                buying_power NUMERIC(12,2),
                margin_total NUMERIC(12,2),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_by TEXT NOT NULL DEFAULT 'manual'
            )
        """)

        # Brief 07 `open_positions` table REMOVED 2026-06-17 — superseded by
        # unified_positions (single source of truth). Was recreated here on every
        # boot; removed so DROP is not resurrected. See
        # docs/codex-briefs/2026-06-17-deprecate-open-positions-table.md
        # Brief 10: Closed positions — proper P&L analytics table
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS closed_positions (
                id SERIAL PRIMARY KEY,
                position_id INTEGER,
                ticker TEXT NOT NULL,
                position_type TEXT NOT NULL,
                direction TEXT NOT NULL,
                quantity NUMERIC NOT NULL,
                option_type TEXT,
                strike NUMERIC(10,2),
                short_strike NUMERIC(10,2),
                expiry DATE,
                spread_type TEXT,
                cost_basis NUMERIC(10,2),
                exit_value NUMERIC(10,2),
                exit_price NUMERIC(10,2),
                pnl_dollars NUMERIC(10,2),
                pnl_percent NUMERIC(6,2),
                opened_at TIMESTAMPTZ,
                closed_at TIMESTAMPTZ DEFAULT NOW(),
                hold_days INTEGER,
                signal_id TEXT,
                account TEXT DEFAULT 'robinhood',
                close_reason TEXT,
                notes TEXT
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_closed_positions_ticker
            ON closed_positions (ticker)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_closed_positions_signal
            ON closed_positions (signal_id) WHERE signal_id IS NOT NULL
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_closed_positions_date
            ON closed_positions (closed_at DESC)
        """)
        # R-IV.1672(b)1: a closed trade keeps its fraction of a share. A table made before this holds
        # whole numbers; the step changes that column once and records it (mirrors migrations/058).
        from database.closed_quantity import ensure_closed_quantity_decimal
        await ensure_closed_quantity_decimal(conn)

        # Brief 10: Unified positions table (replaces positions + open_positions + options_positions)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS unified_positions (
                id SERIAL PRIMARY KEY,
                position_id TEXT UNIQUE NOT NULL,

                -- What
                ticker TEXT NOT NULL,
                asset_type TEXT NOT NULL DEFAULT 'OPTION',
                structure TEXT,
                direction TEXT NOT NULL,
                legs JSONB,

                -- Entry
                entry_price NUMERIC,
                entry_date TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                quantity NUMERIC NOT NULL DEFAULT 1,   -- R-IV.458(b): exact, fractions included
                cost_basis NUMERIC,

                -- Risk (auto-calculated for spreads, user-provided for equity)
                max_loss NUMERIC,
                max_profit NUMERIC,
                stop_loss NUMERIC,
                target_1 NUMERIC,
                target_2 NUMERIC,
                breakeven NUMERIC[],

                -- Current state
                current_price NUMERIC,
                long_leg_price NUMERIC,
                short_leg_price NUMERIC,
                unrealized_pnl NUMERIC,
                price_updated_at TIMESTAMPTZ,

                -- Options-specific
                expiry DATE,
                dte INTEGER,
                long_strike NUMERIC,
                short_strike NUMERIC,

                -- Metadata
                source TEXT NOT NULL DEFAULT 'MANUAL',
                signal_id TEXT,
                account TEXT DEFAULT 'ROBINHOOD',
                notes TEXT,
                tags TEXT[],

                -- Lifecycle
                status TEXT NOT NULL DEFAULT 'OPEN',
                exit_price NUMERIC,
                exit_date TIMESTAMPTZ,
                realized_pnl NUMERIC,
                trade_outcome TEXT,
                trade_id INTEGER,

                -- Housekeeping
                created_at TIMESTAMPTZ DEFAULT NOW(),
                updated_at TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_unified_positions_status ON unified_positions(status)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_unified_positions_ticker ON unified_positions(ticker)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_unified_positions_signal ON unified_positions(signal_id)
        """)
        # Add leg price columns for mark-to-market display
        await conn.execute("""
            ALTER TABLE unified_positions
            ADD COLUMN IF NOT EXISTS long_leg_price NUMERIC,
            ADD COLUMN IF NOT EXISTS short_leg_price NUMERIC
        """)

        # R-IV.448(b): the broker's reference ON the position row. Nine captured references
        # were living in `notes`, where they are prose -- readable by a human and by nothing
        # else, so the verification that depends on one could not be enforced. Two columns
        # because a row carries the order that opened it AND the order that closed it; neither
        # is unique, because one fill can close several positions (the 60-share SOXS sale
        # covers three rows). Mirrors migrations/042.
        await conn.execute("""
            ALTER TABLE unified_positions
            ADD COLUMN IF NOT EXISTS broker_ref      TEXT,
            ADD COLUMN IF NOT EXISTS exit_broker_ref TEXT,
            ADD COLUMN IF NOT EXISTS provenance      TEXT,
            ADD COLUMN IF NOT EXISTS verified_at     TIMESTAMPTZ,
            ADD COLUMN IF NOT EXISTS verified_event  TEXT
        """)
        async with conn.transaction():                                # R-IV.462(b)
            await name_actor(conn, BOOT_MIGRATION, "boot: provenance backfill (migrations/042)")
            await conn.execute("""
                UPDATE unified_positions
                   SET provenance = CASE
                        WHEN source IN ('IMPORTED_HISTORICAL', 'CSV_IMPORT', 'CSV_SYNC',
                                        'CSV_RECONCILE', 'fidelity_confirm') THEN 'IMPORTED'
                        ELSE 'PRINCIPAL_REPORTED'
                   END
                 WHERE provenance IS NULL
            """)
        await conn.execute("""
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_constraint
                                WHERE conname = 'unified_positions_provenance_check') THEN
                    ALTER TABLE unified_positions ADD CONSTRAINT unified_positions_provenance_check
                        CHECK (provenance IS NULL OR provenance IN ('PRINCIPAL_REPORTED',
                               'BROKER_VERIFIED', 'IMPORTED', 'UNKNOWN'));
                END IF;
                IF NOT EXISTS (SELECT 1 FROM pg_constraint
                                WHERE conname = 'unified_positions_verified_needs_evidence') THEN
                    ALTER TABLE unified_positions
                        ADD CONSTRAINT unified_positions_verified_needs_evidence
                        CHECK (provenance <> 'BROKER_VERIFIED'
                               OR (broker_ref IS NOT NULL AND verified_event IS NOT NULL
                                   AND verified_at IS NOT NULL));
                END IF;
            END $$;
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_unified_positions_broker_ref
                ON unified_positions (broker_ref) WHERE broker_ref IS NOT NULL
        """)

        # R-IV.449(a): a duplicate is retired by being MARKED, never deleted -- it is the only
        # record that the duplication happened. The pointer is a column because a keeper named
        # in prose cannot be joined or checked, and the constraints make the two fields agree.
        # Mirrors migrations/043.
        await conn.execute("""
            ALTER TABLE unified_positions ADD COLUMN IF NOT EXISTS duplicate_of TEXT
        """)
        # A CHECK that existing data violates cannot be added, and an ALTER that raises here
        # takes every statement after it down with it -- measured 2026-09-18, when one row
        # carrying the status without its pointer stopped the rest of this sequence silently.
        # So each constraint is attempted on its own, and a refusal NAMES the rows that
        # blocked it instead of ending the boot.
        for _name, _check, _violation in (
            ("unified_positions_duplicate_pointer",
             "(status = 'DUPLICATE_OF') = (duplicate_of IS NOT NULL)",
             "status = 'DUPLICATE_OF' AND duplicate_of IS NULL "
             "OR status <> 'DUPLICATE_OF' AND duplicate_of IS NOT NULL"),
            ("unified_positions_duplicate_not_self",
             "duplicate_of IS NULL OR duplicate_of <> position_id",
             "duplicate_of = position_id"),
        ):
            try:
                await conn.execute(f"""
                    DO $$
                    BEGIN
                        IF NOT EXISTS (SELECT 1 FROM pg_constraint
                                        WHERE conname = '{_name}') THEN
                            ALTER TABLE unified_positions
                                ADD CONSTRAINT {_name} CHECK ({_check});
                        END IF;
                    END $$;
                """)
            except Exception as e:
                _bad = await conn.fetch(
                    f"SELECT position_id, status, duplicate_of FROM unified_positions "
                    f"WHERE {_violation} LIMIT 5")
                print(f"WARNING: {_name} not applied ({type(e).__name__}); "
                      f"blocking rows: {[dict(r) for r in _bad]}")
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_unified_positions_duplicate_of
                ON unified_positions (duplicate_of) WHERE duplicate_of IS NOT NULL
        """)

        # R-IV.454(c)(d): a terminal status is reachable only with an exit recorded. The app
        # routes are closed in code; this trigger closes the door for direct writes. It fires on
        # the TRANSITION only, so historical rows that ended with no result stay editable.
        # Mirrors migrations/044. Each statement is attempted on its own (R-IV.449): a refusal
        # must never end the rest of the bootstrap.
        for _label, _sql in (
            ("terminal-needs-exit function", """
                CREATE OR REPLACE FUNCTION unified_positions_terminal_needs_exit()
                RETURNS trigger AS $$
                BEGIN
                    IF NEW.status IN ('CLOSED', 'EXPIRED')
                       AND (TG_OP = 'INSERT' OR OLD.status IS DISTINCT FROM NEW.status)
                       AND NEW.exit_price IS NULL
                       AND NEW.realized_pnl IS NULL
                       AND NEW.trade_outcome IS NULL THEN
                        RAISE EXCEPTION
                            'R-IV.454(d): % would reach % with no exit recorded (no exit_price, realized_pnl or trade_outcome). Use the close or reduce path, or record the outcome explicitly -- UNKNOWN is a valid one.',
                            NEW.position_id, NEW.status
                            USING ERRCODE = 'check_violation';
                    END IF;
                    RETURN NEW;
                END $$ LANGUAGE plpgsql
            """),
            ("terminal-needs-exit trigger", """
                DROP TRIGGER IF EXISTS trg_unified_positions_terminal_needs_exit
                    ON unified_positions
            """),
            ("terminal-needs-exit trigger create", """
                CREATE TRIGGER trg_unified_positions_terminal_needs_exit
                    BEFORE INSERT OR UPDATE OF status ON unified_positions
                    FOR EACH ROW EXECUTE FUNCTION unified_positions_terminal_needs_exit()
            """),
            # R-IV.517(c) — a leg's qty must equal the OPEN REMAINDER on an OPEN row.
            #
            # Twice a live row's quantity changed while its legs did not (R-IV.494, and
            # WEAT 367 on 2026-09-24), and the MARK PATH READS THE LEGS. So the mark went
            # on being computed from a size the position no longer held, and nothing
            # disagreed out loud.
            #
            # A CHECK cannot span tables, so this is a trigger, and it fires from BOTH
            # sides — a leg write and a lot write can each break the same invariant, and
            # guarding only one leaves the other as the way in.
            #
            # The remainder is SUM(qty) including negative disposal lots (convention #29),
            # because a leg describes what is still OPEN, not what was once opened.
            #
            # Census before adding, 2026-09-24: 18 OPEN rows carry legs, 35 legs, **zero**
            # disagreements, and **zero** ratio structures — every multi-leg OPEN row holds
            # the same qty on every leg. So no backfill, and no ratio term is written today
            # rather than guessed at; when a ratio structure first appears this refuses it
            # loudly, which is the right way to find out.
            #
            # Two OPEN rows carry legs and NO lots. They are exempt by construction: with
            # no lots there is no remainder to equal, and firing on them would block the
            # ordinary case of a position booked before its fills.
            ("legs-match-remainder function", """
                CREATE OR REPLACE FUNCTION position_legs_match_open_remainder()
                RETURNS trigger AS $$
                DECLARE
                    v_position_id TEXT;
                    v_status      TEXT;
                    v_lots        INT;
                    v_remainder   NUMERIC;
                    v_bad         INT;
                BEGIN
                    v_position_id := COALESCE(NEW.position_id, OLD.position_id);

                    SELECT status INTO v_status FROM unified_positions
                     WHERE position_id = v_position_id;
                    IF v_status IS DISTINCT FROM 'OPEN' THEN
                        RETURN COALESCE(NEW, OLD);
                    END IF;

                    SELECT COUNT(*), COALESCE(SUM(qty), 0) INTO v_lots, v_remainder
                      FROM position_lots WHERE position_id = v_position_id;

                    IF v_lots = 0 THEN
                        -- A row with NO lots is exempt: a position can be booked with its
                        -- legs before its fills are lotted, and two live OPEN rows (IWM,
                        -- META, booked 2026-09-23) are exactly that.
                        --
                        -- But "never had lots" and "had lots, all of them just deleted" are
                        -- not the same state, and the exemption must not be reachable by
                        -- emptying the table under legs that still assert a size. A probe
                        -- found this: the target held ONE lot, so deleting it landed in the
                        -- exempt arm and the delete was accepted. Told apart by the
                        -- operation, which is the only thing here that knows the difference.
                        IF TG_TABLE_NAME = 'position_lots' AND TG_OP = 'DELETE'
                           AND EXISTS (SELECT 1 FROM position_legs
                                        WHERE position_id = v_position_id
                                          AND COALESCE(qty, 0) <> 0) THEN
                            RAISE EXCEPTION
                                'R-IV.517(c): deleting that lot would leave % with no lots while its legs still assert a non-zero size. The mark path reads the legs, so this leaves a mark with nothing behind it. Zero the legs in the same transaction, or close the position.',
                                v_position_id
                                USING ERRCODE = 'check_violation';
                        END IF;
                        RETURN COALESCE(NEW, OLD);
                    END IF;

                    SELECT COUNT(*) INTO v_bad FROM position_legs
                     WHERE position_id = v_position_id
                       AND qty IS DISTINCT FROM v_remainder;

                    IF v_bad > 0 THEN
                        RAISE EXCEPTION
                            'R-IV.517(c): % has % leg(s) whose qty does not equal the open remainder (%). The mark path reads the legs, so a leg that disagrees with the lots marks a size the position does not hold. Update the legs and the lots together.',
                            v_position_id, v_bad, v_remainder
                            USING ERRCODE = 'check_violation';
                    END IF;
                    RETURN COALESCE(NEW, OLD);
                END $$ LANGUAGE plpgsql
            """),
            ("legs-match-remainder trigger drop (legs)", """
                DROP TRIGGER IF EXISTS trg_position_legs_match_remainder ON position_legs
            """),
            ("legs-match-remainder trigger create (legs)", """
                CREATE CONSTRAINT TRIGGER trg_position_legs_match_remainder
                    AFTER INSERT OR UPDATE OR DELETE ON position_legs
                    DEFERRABLE INITIALLY DEFERRED
                    FOR EACH ROW EXECUTE FUNCTION position_legs_match_open_remainder()
            """),
            ("legs-match-remainder trigger drop (lots)", """
                DROP TRIGGER IF EXISTS trg_position_lots_match_legs ON position_lots
            """),
            ("legs-match-remainder trigger create (lots)", """
                CREATE CONSTRAINT TRIGGER trg_position_lots_match_legs
                    AFTER INSERT OR UPDATE OR DELETE ON position_lots
                    DEFERRABLE INITIALLY DEFERRED
                    FOR EACH ROW EXECUTE FUNCTION position_legs_match_open_remainder()
            """),
            ("backfill exemption column", """
                ALTER TABLE unified_positions ADD COLUMN IF NOT EXISTS backfill_exempt_reason TEXT
            """),
            # TA-123 / R-IV.794(b)2: three taxonomies, three columns. `strategy_tag` held all
            # three in one text field, so each row kept only whichever was written last -- and
            # filtering it for the Roth's 20% tactical cap read 8.26% against a true 19.50%,
            # because TSLQ's TACTICAL had been overwritten by its bucket B2.
            #
            # Nullable and without a CHECK, following strategy_tag's own precedent. NULL means
            # "not recorded", and until the backfill lands it means "not yet migrated" -- which
            # is why the payloads carry `classification_backfilled` instead of leaving a reader
            # to infer anything from a null.
            ("three taxonomy columns (TA-123)", """
                ALTER TABLE unified_positions
                    ADD COLUMN IF NOT EXISTS classification TEXT,
                    ADD COLUMN IF NOT EXISTS sleeve_tag TEXT,
                    ADD COLUMN IF NOT EXISTS bucket TEXT
            """),
            # TA-126 / R-IV.804(b)+(c): THE ROW CARRIES ITS OWN BASIS.
            #
            # The R-IV.797(c) backfill passed a citation on every write, so the audit log holds
            # them -- but `classification_reason` was COMPUTED and returned None whenever a row
            # was classified, so all 11 Fidelity rows served a null basis. A reader of the
            # payload could see the verdict and not where it came from, and a citation only an
            # auditor can reach is not served provenance. These columns hold it on the row.
            ("taxonomy basis columns (TA-126)", """
                ALTER TABLE unified_positions
                    ADD COLUMN IF NOT EXISTS classification_reason TEXT,
                    ADD COLUMN IF NOT EXISTS bucket_reason TEXT
            """),
            # R-IV.827(e): the expiry sweep marked rows EXPIRED and left their lots open --
            # IWM 956 netting +1 with 13.08 of basis unrealized, which POSITIONS had already
            # fixed by hand on 562 and 518. A terminal row whose lots are still open makes
            # every lot-derived figure count a position that ended.
            #
            # NOT A STATUS. `status` is (OPEN, CLOSED, EXPIRED, DUPLICATE_OF) and every reader
            # is written against that set. The contract did end, so the row still becomes
            # EXPIRED; this column says the MONEY is outstanding and why. A reason rather than a
            # boolean, because "needs the document" and "needs it because no strike was
            # recorded" send POSITIONS to different places.
            ("expiry needs-document flag (R-IV.827(e))", """
                ALTER TABLE unified_positions
                    ADD COLUMN IF NOT EXISTS needs_document TEXT
            """),
            # R-IV.456(a) (migrations/045): a basis covering less than the quantity says so.
            ("basis incomplete column", """
                ALTER TABLE unified_positions
                    ADD COLUMN IF NOT EXISTS basis_incomplete_reason TEXT
            """),
            ("NVDA 415 basis mark", """
                UPDATE unified_positions
                   SET basis_incomplete_reason = 'R-IV.456(a): quantity 3, basis 32.00 covers 2 structures (net 0.16); the third structure has no recorded fill. Legs entered from a broker screen showing marks, not fills.'
                 WHERE position_id = 'POS_NVDA_20260911_001150'
                   AND basis_incomplete_reason IS NULL
            """),
            # R-IV.456(b) (migrations/046): a correction to a cash snapshot is labelled as one.
            ("cash adjustments table", """
                CREATE TABLE IF NOT EXISTS cash_adjustments (
                    id           BIGSERIAL   PRIMARY KEY,
                    account      TEXT        NOT NULL,
                    amount       NUMERIC     NOT NULL,
                    cash_before  NUMERIC,
                    cash_after   NUMERIC,
                    reason       TEXT        NOT NULL,
                    ruling       TEXT        NOT NULL,
                    actor        TEXT        NOT NULL,
                    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """),
            # R-IV.458 (migrations/047): quantity is exact; a mark says how it was made.
            ("quantity numeric", """
                ALTER TABLE unified_positions
                    ALTER COLUMN quantity TYPE NUMERIC USING quantity::numeric
            """),
            ("mark reason column", """
                ALTER TABLE unified_positions ADD COLUMN IF NOT EXISTS mark_reason TEXT
            """),
            ("group E marks", """
                UPDATE unified_positions
                   SET backfill_exempt_reason = 'R-IV.454(c) GROUP E: honest absence under R-IV.112-b -- closed with no realized figure the record can support. EXEMPT from any backfill; no blanket backfill of closed-with-no-realized, ever.'
                 WHERE position_id IN ('POS_GUSH_20260609_232044', 'POS_SOXS_20260610_154556',
                                       'POS_GDXJ_20260618_174846', 'POS_XLE_20260618_174913')
                   AND backfill_exempt_reason IS NULL
            """),
            # R-IV.470(a) (migrations/052): SCREEN_VERIFIED joins the vocabulary as its own rung,
            # with its own evidence -- what the screen showed, when it was captured, who read it.
            ("provenance vocabulary: unified_positions", """
                DO $$
                BEGIN
                    ALTER TABLE unified_positions DROP CONSTRAINT IF EXISTS unified_positions_provenance_check;
                    ALTER TABLE unified_positions ADD CONSTRAINT unified_positions_provenance_check
                        CHECK (provenance IS NULL OR provenance IN
                               ('PRINCIPAL_REPORTED', 'SCREEN_VERIFIED', 'BROKER_VERIFIED',
                                'IMPORTED', 'UNKNOWN'));
                END $$
            """),
            ("provenance vocabulary: position_lots", """
                DO $$
                BEGIN
                    ALTER TABLE position_lots DROP CONSTRAINT IF EXISTS position_lots_provenance_check;
                    ALTER TABLE position_lots ADD CONSTRAINT position_lots_provenance_check
                        CHECK (provenance IN ('PRINCIPAL_REPORTED', 'SCREEN_VERIFIED',
                                              'BROKER_VERIFIED', 'IMPORTED', 'UNKNOWN'));
                END $$
            """),
            # R-IV.512(c)1 — broker_ref FORM, to POSITIONS' SPEC.md (sha256 1edbc39c…).
            #
            # TWO forms, and admitting only the first would silently invalidate seven live
            # lots. A Fidelity confirmation number is not an export line; it is the broker's
            # own document reference, which is STRONGER evidence than a CSV record, and all
            # seven are FIDELITY_ROTH / IMPORTED.
            #
            #   <sha12>:L<a>-L<b>            span — only when every record in it is the lot's
            #   <sha12>:L<a>,L<b>,…          record list (R-IV.504(b)) — the normal roll case
            #   <sha12>:L<a>-L<b>#<i>-<j>    contract slice (R-IV.507(c)), FIFO ordinals
            #   NNNNN-XXXXXX                 Fidelity confirmation
            #
            # No backfill: measured 2026-09-24, 114 lots carry a ref, 114 distinct, 107 export
            # form + 7 confirmation form, 0 malformed. The form is what makes a ref unique and
            # resolvable; it does NOT make it true — that is the re-derivation test beside it.
            # GENERATED from models.position_lots (R-IV.644(e)), not retyped. The pattern had
            # been written out here AND copied into test_broker_ref_form.py under the comment
            # "the regex the constraint carries, verbatim" -- three authors for one form, and
            # the test would have gone on passing against its own stale copy.
            ("broker_ref form: position_lots", """
                DO $$
                BEGIN
                    ALTER TABLE position_lots DROP CONSTRAINT IF EXISTS position_lots_broker_ref_form;
                    ALTER TABLE position_lots ADD CONSTRAINT position_lots_broker_ref_form
                        CHECK (
                            broker_ref IS NULL
                            OR broker_ref ~ '%s'
                            OR broker_ref ~ '%s'
                        );
                END $$
            """ % (_BROKER_REF_EXPORT_REGEX, _BROKER_REF_FIDELITY_REGEX)),
            # One author for the status vocabulary (conventions #9).
            ("provenance vocabulary: position_legs", """
                DO $$
                BEGIN
                    ALTER TABLE position_legs DROP CONSTRAINT IF EXISTS position_legs_provenance_check;
                    ALTER TABLE position_legs ADD CONSTRAINT position_legs_provenance_check
                        CHECK (provenance IN ('PRINCIPAL_REPORTED', 'SCREEN_VERIFIED',
                                              'BROKER_VERIFIED', 'IMPORTED', 'UNKNOWN'));
                END $$
            """),
            # R-IV.548(d): STATUS IS A VOCABULARY, AND THE COLUMN NOW SAYS SO.
            #
            # Without a CHECK any word is accepted, and a new word slips past every
            # consumer's filter at once -- `status = 'OPEN'` misses it, `status !=
            # 'OPEN'` swallows it into the realized set, and nothing anywhere raises.
            # DUPLICATE_OF is the case that already happened: it needed
            # `models/position_status.py` written to stop `!= 'OPEN'` counting a
            # retired duplicate as a completed trade.
            #
            # The list is NOT retyped here. It is generated from that module's own
            # STATUSES tuple, so the constraint and the vocabulary cannot drift --
            # two copies of a vocabulary is how the second one gets forgotten.
            #
            # Census before constraining (2026-09-24, 489 rows): CLOSED 408,
            # EXPIRED 34, DUPLICATE_OF 24, OPEN 23. Nothing else, so nothing is
            # broken by adding it.
            # R-IV.566(c): the live form writes a lot the moment a position exists,
            # stamped `principal-entry@<instant>`. Generated from
            # models/position_lots.py rather than retyped here.
            ("lot source vocabulary: position_lots", """
                DO $$
                BEGIN
                    ALTER TABLE position_lots DROP CONSTRAINT IF EXISTS position_lots_source_check;
                    ALTER TABLE position_lots ADD CONSTRAINT position_lots_source_check
                        CHECK (source IN (%s) OR source ~ '%s');
                END $$
            """ % (", ".join("'" + x + "'" for x in _LOT_SOURCES),
                   _PRINCIPAL_ENTRY_SOURCE_REGEX)),
            # R-IV.584(e): ONE FACT, TWO COLUMNS, ONE AUTHOR.
            #
            # `status` and `user_action` both record what became of a signal, and five
            # writers each updated the half it cared about. The only writer that kept
            # them in step had `WHERE status = 'ACTIVE'`, so a row that drifted out of
            # ACTIVE could never drift back -- 754 rows sat at COMMITTEE_REVIEW of which
            # only 4 were actually unattended.
            #
            # The constraint is GENERATED from models/signal_lifecycle.py. PENDING_REVIEW
            # is deliberately absent: nothing has written it since the 2026-04-22 cleanup
            # (verified -- every remaining reference is a read or that one-time sweep),
            # and carrying a dead word forward is how it comes back.
            #
            # Census before constraining (2026-09-25, 23,144 rows): EXPIRED 18,678,
            # DISMISSED 3,442, COMMITTEE_REVIEW 754, SHADOW 203, ACTIVE 67. Nothing else.
            ("state vocabulary: signals", """
                DO $$
                BEGIN
                    ALTER TABLE signals DROP CONSTRAINT IF EXISTS signals_status_check;
                    ALTER TABLE signals ADD CONSTRAINT signals_status_check
                        CHECK (status IS NULL OR status IN (%s));
                END $$
            """ % ", ".join("'%s'" % s for s in _SIGNAL_STATUS_VALUES)),
            # R-IV.565 / R-IV.587(b): A HELD SIGNAL IS A ROW, NOT A TIMER.
            #
            # A swing or weekly signal that fires overnight is held to the next regular open.
            # The hold lives HERE so a restart cannot lose it -- this process restarts on every
            # deploy, and a hold kept in memory would release everything early, once, silently.
            # NULL means "serve it now", so every row written before this rule reads correctly
            # with no backfill.
            # R-IV.597(c): IV AT FIRE TIME, WHICH CANNOT BE BACKDATED.
            #
            # No history exists (QUERY), so every session without it is lost for good. Three
            # columns rather than one: `iv_rank_at_fire` is the 0-100 rank this codebase already
            # reads, `iv_at_fire` is an IV LEVEL if the payload turns out to carry one, and
            # `iv_source` names WHICH field a value came from -- so a figure is never anonymous
            # and a NULL is distinguishable from a field nobody looked for.
            # R-IV.571 / gap 3 (R-IV.597(b)): AN EXIT PLAN IS FIELDS, NOT A SENTENCE.
            #
            # Trade Analysis writes the plan into `notes`. Prose cannot be queried or counted,
            # and R-IV.568's exit block would otherwise parse it on every read -- every reader
            # parsing it slightly differently. `notes` is left exactly as it is: it stays the
            # record of what was written, and these become what code reads.
            #
            # `stop_type` is NULLABLE on purpose. A row whose line omits the stop has not
            # declared one, and defaulting that to 'none' would state that the principal chose to
            # have no stop when nobody wrote it down -- the same distinction the loss alert
            # already keeps between an unknown broker stop and an absent one (R-IV.526).
            ("exit plan: unified_positions", """
                ALTER TABLE unified_positions
                    ADD COLUMN IF NOT EXISTS invalidation TEXT,
                    ADD COLUMN IF NOT EXISTS time_stop    DATE,
                    ADD COLUMN IF NOT EXISTS stop_type    TEXT
            """),
            ("stop type vocabulary: unified_positions", """
                DO $$
                BEGIN
                    ALTER TABLE unified_positions DROP CONSTRAINT IF EXISTS unified_positions_stop_type_check;
                    ALTER TABLE unified_positions ADD CONSTRAINT unified_positions_stop_type_check
                        CHECK (stop_type IS NULL OR stop_type IN (%s));
                END $$
            """ % ", ".join("'%s'" % s for s in _STOP_TYPES)),
            # R-IV.599(b)1: THE CLAMPED RANKS ARE FLAGGED INVALID, AND THE ROWS ARE KEPT.
            #
            # `iv_rank_valid` is NULL for anything written before the refusal landed and FALSE
            # where the clamp produced the figure. No reader may use a row that is not TRUE, and
            # the proxy-versus-true review restarts from the first valid capture. Kept rather
            # than deleted: the constant is the evidence that the conversion was wrong, and a
            # deleted row cannot be counted in the census that proved it.
            ("iv validity: triton_flow_shadow", """
                ALTER TABLE triton_flow_shadow
                    ADD COLUMN IF NOT EXISTS iv_rank_valid BOOLEAN
            """),
            ("iv at fire: triton_flow_shadow", """
                ALTER TABLE triton_flow_shadow
                    ADD COLUMN IF NOT EXISTS iv_rank_at_fire NUMERIC(6,2),
                    ADD COLUMN IF NOT EXISTS iv_at_fire      NUMERIC(10,6),
                    ADD COLUMN IF NOT EXISTS iv_source       TEXT,
                    ADD COLUMN IF NOT EXISTS iv_rank_raw     NUMERIC(14,6)
            """),
            ("release stamp: signals", """
                ALTER TABLE signals ADD COLUMN IF NOT EXISTS release_at TIMESTAMP
            """),
            ("release stamp index: signals", """
                CREATE INDEX IF NOT EXISTS idx_signals_release_at
                    ON signals (release_at) WHERE release_at IS NOT NULL
            """),
            ("signal lifecycle audit", """
                CREATE TABLE IF NOT EXISTS signal_lifecycle_events (
                    id                BIGSERIAL   PRIMARY KEY,
                    signal_id         TEXT        NOT NULL,
                    from_status       TEXT,
                    from_user_action  TEXT,
                    from_state        TEXT,
                    to_status         TEXT        NOT NULL,
                    to_user_action    TEXT,
                    to_state          TEXT        NOT NULL,
                    reason            TEXT        NOT NULL,
                    ruling            TEXT,
                    actor             TEXT        NOT NULL,
                    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """),
            ("signal lifecycle audit index", """
                CREATE INDEX IF NOT EXISTS idx_signal_lifecycle_events_signal
                    ON signal_lifecycle_events (signal_id, created_at DESC)
            """),
            ("status vocabulary: unified_positions", """
                DO $$
                BEGIN
                    ALTER TABLE unified_positions DROP CONSTRAINT IF EXISTS unified_positions_status_check;
                    ALTER TABLE unified_positions ADD CONSTRAINT unified_positions_status_check
                        CHECK (status IN (%s));
                END $$
            """ % ", ".join("'%s'" % s for s in _POSITION_STATUSES)),
            ("screen verification needs its evidence: unified_positions", """
                DO $$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                                    WHERE conname = 'unified_positions_screen_needs_evidence') THEN
                        ALTER TABLE unified_positions ADD CONSTRAINT unified_positions_screen_needs_evidence
                            CHECK (provenance <> 'SCREEN_VERIFIED'
                                   OR (verified_event IS NOT NULL AND verified_at IS NOT NULL));
                    END IF;
                END $$
            """),
            ("screen verification needs its evidence: position_lots", """
                DO $$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                                    WHERE conname = 'position_lots_screen_needs_evidence') THEN
                        ALTER TABLE position_lots ADD CONSTRAINT position_lots_screen_needs_evidence
                            CHECK (provenance <> 'SCREEN_VERIFIED'
                                   OR (verified_event IS NOT NULL AND verified_at IS NOT NULL));
                    END IF;
                END $$
            """),
            ("screen verification needs its evidence: position_legs", """
                DO $$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                                    WHERE conname = 'position_legs_screen_needs_evidence') THEN
                        ALTER TABLE position_legs ADD CONSTRAINT position_legs_screen_needs_evidence
                            CHECK (provenance <> 'SCREEN_VERIFIED'
                                   OR (verified_event IS NOT NULL AND verified_at IS NOT NULL));
                    END IF;
                END $$
            """),
            # R-IV.463(c) (migrations/049): the side a position was entered on, for a set of legs
            # whose value can take either sign.
            ("entry side column", """
                ALTER TABLE unified_positions ADD COLUMN IF NOT EXISTS entry_side TEXT
            """),
            ("entry side check", """
                DO $$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                                    WHERE conname = 'unified_positions_entry_side_check') THEN
                        ALTER TABLE unified_positions ADD CONSTRAINT unified_positions_entry_side_check
                            CHECK (entry_side IS NULL OR entry_side IN ('DEBIT', 'CREDIT'));
                    END IF;
                END $$
            """),
            # R-IV.463(e) (migrations/050): an INSERT is audited like any other write -- a row
            # written straight into the book was the one write with no trail.
            ("audit trigger function, inserts included", """
                CREATE OR REPLACE FUNCTION unified_positions_audit() RETURNS trigger AS $$
                BEGIN
                    IF (TG_OP = 'INSERT') THEN
                        INSERT INTO position_sync_audit
                            (operation, position_id, ticker, structure,
                             before_state, after_state, actor, reason, executed_at)
                        VALUES ('INSERT', NEW.position_id, NEW.ticker, NEW.structure,
                                NULL, to_jsonb(NEW),
                                COALESCE(NULLIF(current_setting('app.actor', true), ''), 'legacy-ui'),
                                NULLIF(current_setting('app.reason', true), ''), now());
                        RETURN NEW;
                    ELSIF (TG_OP = 'UPDATE') THEN
                        IF to_jsonb(OLD) IS DISTINCT FROM to_jsonb(NEW) THEN
                            INSERT INTO position_sync_audit
                                (operation, position_id, ticker, structure,
                                 before_state, after_state, actor, reason, executed_at)
                            VALUES ('UPDATE', NEW.position_id, NEW.ticker, NEW.structure,
                                    to_jsonb(OLD), to_jsonb(NEW),
                                    COALESCE(NULLIF(current_setting('app.actor', true), ''), 'legacy-ui'),
                                    NULLIF(current_setting('app.reason', true), ''), now());
                        END IF;
                        RETURN NEW;
                    ELSIF (TG_OP = 'DELETE') THEN
                        INSERT INTO position_sync_audit
                            (operation, position_id, ticker, structure,
                             before_state, after_state, actor, reason, executed_at)
                        VALUES ('DELETE', OLD.position_id, OLD.ticker, OLD.structure,
                                to_jsonb(OLD), NULL,
                                COALESCE(NULLIF(current_setting('app.actor', true), ''), 'legacy-ui'),
                                NULLIF(current_setting('app.reason', true), ''), now());
                        RETURN OLD;
                    END IF;
                    RETURN NULL;
                END;
                $$ LANGUAGE plpgsql
            """),
            ("audit trigger fires on insert", """
                DO $$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_trigger
                                    WHERE tgname = 'trg_unified_positions_audit'
                                      AND tgrelid = 'unified_positions'::regclass
                                      AND (tgtype & 4) = 4) THEN
                        DROP TRIGGER IF EXISTS trg_unified_positions_audit ON unified_positions;
                        CREATE TRIGGER trg_unified_positions_audit
                            AFTER INSERT OR UPDATE OR DELETE ON unified_positions
                            FOR EACH ROW EXECUTE FUNCTION unified_positions_audit();
                    END IF;
                END $$
            """),
            # R-IV.462(b) (migrations/048): the instant machine writers began naming themselves,
            # recorded by the first boot of the build that does it, and what it means for rows
            # written before it.
            ("audit actor epochs table", """
                CREATE TABLE IF NOT EXISTS audit_actor_epochs (
                    epoch     TEXT        PRIMARY KEY,
                    began_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    note      TEXT        NOT NULL
                )
            """),
            ("audit actor epoch: machine writers named", """
                INSERT INTO audit_actor_epochs (epoch, note)
                VALUES ('machine-writers-named', 'R-IV.462(b): from began_at every machine writer names itself in app.actor (mark-to-market, boot-migration, expiry-sweep, a script by its file name). Before began_at the audit trigger''s default legacy-ui also covered machine writes -- the mark job, boot backfills and scripts -- so a legacy-ui row before began_at is AMBIGUOUS: it may be a person or a job. A deploy runs the old and new builds side by side for a few minutes, so old-build legacy-ui mark writes can appear shortly after began_at.')
                ON CONFLICT (epoch) DO NOTHING
            """),
            ("audit actor column comment", """
                COMMENT ON COLUMN position_sync_audit.actor IS 'Who made the change: the writer sets app.actor in the same transaction; absent, the trigger records legacy-ui. BEFORE audit_actor_epochs.began_at (epoch machine-writers-named) legacy-ui is AMBIGUOUS -- measured 2026-09-19 05:30 UTC, 6,271 such UPDATE rows since 2026-08-27, 3,239 of them the mark job -- and cannot be read as a person. Rows before 2026-08-27 carry no actor at all. AFTER it, legacy-ui means a request to an endpoint whose caller named no actor (R-IV.116). R-IV.462(b).'
            """),
        ):
            try:
                # R-IV.462(b): a boot write names itself; its own transaction carries the name.
                async with conn.transaction():
                    await name_actor(conn, BOOT_MIGRATION, f"boot: {_label}")
                    await conn.execute(_sql)
            except Exception as e:
                print(f"WARNING: {_label} not applied: {type(e).__name__}: {e}")

        # position_legs — what a multi-leg position actually holds (R-IV.444(b)). Two strike
        # columns describe a vertical and nothing else, so a three-leg structure had to be split
        # across rows or written into a note, and a screen reading those rows renders one
        # position twice. Mirrors migrations/039; the expansion itself lives in
        # database/legs_migration.py and runs below, guarded by its own outcome table.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS position_legs (
                id            BIGSERIAL   PRIMARY KEY,
                position_id   TEXT        NOT NULL
                              REFERENCES unified_positions(position_id) ON DELETE CASCADE,
                leg_seq       INTEGER     NOT NULL,
                option_type   TEXT        NOT NULL CHECK (option_type IN ('CALL', 'PUT')),
                side          TEXT        NOT NULL CHECK (side IN ('LONG', 'SHORT')),
                strike        NUMERIC     NOT NULL,
                expiry        DATE        NOT NULL,
                qty           NUMERIC     NOT NULL,
                price         NUMERIC,
                provenance    TEXT        NOT NULL
                              CHECK (provenance IN ('PRINCIPAL_REPORTED', 'BROKER_VERIFIED',
                                                    'IMPORTED', 'UNKNOWN')),
                broker_ref    TEXT,
                migrated_from TEXT,
                created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE (position_id, leg_seq)
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_position_legs_position ON position_legs (position_id)
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS position_legs_migration (
                position_id   TEXT        PRIMARY KEY
                              REFERENCES unified_positions(position_id) ON DELETE CASCADE,
                outcome       TEXT        NOT NULL,
                detail        TEXT,
                legs_written  INTEGER     NOT NULL DEFAULT 0,
                merged_into   TEXT,
                migrated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        try:
            from database.legs_migration import run as _expand_legs
            _legs = await _expand_legs(conn)
            if _legs:
                print(f"  position legs migration: {_legs}")
        except Exception as e:
            # A boot-time data migration must never take the app down with it.
            print(f"WARNING: position legs migration skipped: {type(e).__name__}: {e}")


        # factor_write_audit — who wrote into the regime engine (R-IV.442(b)). A factor POST
        # changes a score the composite reads on the spot; the reading's own `source` is a label
        # the caller chose, and this is the half that can be checked. Mirrors migrations/038.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS factor_write_audit (
                id              BIGSERIAL   PRIMARY KEY,
                endpoint        TEXT        NOT NULL,
                factor_id       TEXT,
                caller          TEXT        NOT NULL,
                auth_mode       TEXT        NOT NULL,
                claimed_source  TEXT,
                score           NUMERIC,
                accepted_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_factor_write_audit_time
                ON factor_write_audit (accepted_at DESC)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_factor_write_audit_factor
                ON factor_write_audit (factor_id, accepted_at DESC)
        """)

        # position_lots — the fills behind a position, and the ONLY place its entry price and
        # cost basis come from (R-IV.310(b), R-IV.441(a)). The table has existed in production
        # since 2026-08-26 under different column names; migrations/037 renames rather than
        # recreates, and boot mirrors the migration so a fresh database and the live one reach
        # the same shape. Keep the two in sync.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS position_lots (
                id           SERIAL PRIMARY KEY,
                position_id  TEXT        NOT NULL
                             REFERENCES unified_positions(position_id) ON DELETE CASCADE,
                fill_time    TIMESTAMPTZ NOT NULL,
                qty          NUMERIC     NOT NULL,
                price        NUMERIC,
                fees         NUMERIC     NOT NULL DEFAULT 0,
                source       TEXT        NOT NULL DEFAULT 'MANUAL'
                             CHECK (source IN ('MANUAL', 'IMPORT', 'LEGACY-SINGLE-LOT')),
                provenance   TEXT,
                broker_ref   TEXT,
                created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_position_lots_position ON position_lots (position_id)
        """)
        # The renames, conditioned on both names, so a database at either shape converges and a
        # second boot is a no-op.
        await conn.execute("""
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM information_schema.columns
                            WHERE table_name = 'position_lots' AND column_name = 'quantity')
                   AND NOT EXISTS (SELECT 1 FROM information_schema.columns
                            WHERE table_name = 'position_lots' AND column_name = 'qty') THEN
                    ALTER TABLE position_lots RENAME COLUMN quantity TO qty;
                END IF;
                IF EXISTS (SELECT 1 FROM information_schema.columns
                            WHERE table_name = 'position_lots' AND column_name = 'fill_date')
                   AND NOT EXISTS (SELECT 1 FROM information_schema.columns
                            WHERE table_name = 'position_lots' AND column_name = 'fill_time') THEN
                    ALTER TABLE position_lots RENAME COLUMN fill_date TO fill_time;
                END IF;
            END $$;
        """)
        await conn.execute("""
            ALTER TABLE position_lots
            ADD COLUMN IF NOT EXISTS provenance TEXT,
            ADD COLUMN IF NOT EXISTS broker_ref TEXT
        """)
        # Provenance is inherited from the parent position and never defaulted; the mapping is
        # migration 037's, applied here to any row that still carries none. Guarded on NULL, so
        # boot can never overwrite a value a later path set.
        await conn.execute("""
            UPDATE position_lots l
               SET provenance = CASE
                    WHEN l.price IS NULL THEN 'UNKNOWN'
                    WHEN p.source IN ('IMPORTED_HISTORICAL', 'CSV_IMPORT', 'CSV_SYNC',
                                      'CSV_RECONCILE', 'fidelity_confirm') THEN 'IMPORTED'
                    ELSE 'PRINCIPAL_REPORTED'
               END
              FROM unified_positions p
             WHERE p.position_id = l.position_id AND l.provenance IS NULL
        """)
        await conn.execute("""
            UPDATE position_lots SET provenance = 'UNKNOWN' WHERE provenance IS NULL
        """)
        await conn.execute("ALTER TABLE position_lots ALTER COLUMN provenance SET NOT NULL")
        await conn.execute("""
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_constraint
                                WHERE conname = 'position_lots_provenance_check') THEN
                    ALTER TABLE position_lots ADD CONSTRAINT position_lots_provenance_check
                        CHECK (provenance IN ('PRINCIPAL_REPORTED', 'BROKER_VERIFIED',
                                              'IMPORTED', 'UNKNOWN'));
                END IF;
                -- The reference-only rule that used to be created here is SUPERSEDED by
                -- position_lots_verified_needs_evidence below (R-IV.447(b)). Creating it here
                -- as well reinstated the weaker rule on every boot, because this block runs
                -- after the one that drops it.
            END $$;
        """)

        # position_lot_closures — a reduction ALLOCATES against the fills it consumes rather
        # than editing them (R-IV.444(c)). The disposal is its own negative-quantity lot.
        #
        # CONVENTION #29 (R-IV.511(c)) — this comment used to say "SUM(qty) still equals the
        # position", and that is wrong in a way that matters:
        #
        #   unified_positions.quantity  = THE SIZE OPENED. It does not move when the
        #                                 position is reduced.
        #   SUM(position_lots.qty)      = THE OPEN REMAINDER, because the disposal lots are
        #                                 negative and net against the acquisitions.
        #   SUM(qty) WHERE qty > 0      = the size opened, and THAT is what equals
        #                                 unified_positions.quantity wherever lots exist.
        #
        # Reading SUM(qty) as "the position" silently reports a partially-closed position at
        # its remainder while `quantity` still reads the opened size — two numbers that
        # disagree by exactly the amount disposed. Mirrors migrations/040.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS position_lot_closures (
                id                BIGSERIAL   PRIMARY KEY,
                position_id       TEXT        NOT NULL
                                  REFERENCES unified_positions(position_id) ON DELETE CASCADE,
                disposal_lot_id   INTEGER     NOT NULL
                                  REFERENCES position_lots(id) ON DELETE CASCADE,
                acquired_lot_id   INTEGER     NOT NULL
                                  REFERENCES position_lots(id) ON DELETE CASCADE,
                qty               NUMERIC     NOT NULL,
                cost_per_unit     NUMERIC,
                proceeds_per_unit NUMERIC,
                realized          NUMERIC,
                multiplier        INTEGER     NOT NULL DEFAULT 1,
                created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_lot_closures_position
                ON position_lot_closures (position_id, created_at DESC)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_lot_closures_disposal
                ON position_lot_closures (disposal_lot_id)
        """)
        # R-IV.447(b): BROKER_VERIFIED becomes reachable, and only on evidence. The value was
        # always in the vocabulary and nothing could write it, because no path matched a broker
        # record. A reconciliation against the confirmations is such a match, so the transition
        # exists and carries what T6d requires: the verifying event and its timestamp, stamped
        # AT the transition. verified_at is the time of the MATCH, never of the fill.
        # Mirrors migrations/041.
        await conn.execute("""
            ALTER TABLE position_lots
            ADD COLUMN IF NOT EXISTS verified_at    TIMESTAMPTZ,
            ADD COLUMN IF NOT EXISTS verified_event TEXT
        """)
        await conn.execute("""
            ALTER TABLE position_legs
            ADD COLUMN IF NOT EXISTS verified_at    TIMESTAMPTZ,
            ADD COLUMN IF NOT EXISTS verified_event TEXT
        """)
        await conn.execute("""
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_constraint
                            WHERE conname = 'position_lots_verified_needs_ref') THEN
                    ALTER TABLE position_lots DROP CONSTRAINT position_lots_verified_needs_ref;
                END IF;
                IF NOT EXISTS (SELECT 1 FROM pg_constraint
                                WHERE conname = 'position_lots_verified_needs_evidence') THEN
                    ALTER TABLE position_lots ADD CONSTRAINT position_lots_verified_needs_evidence
                        CHECK (provenance <> 'BROKER_VERIFIED'
                               OR (broker_ref IS NOT NULL AND verified_event IS NOT NULL
                                   AND verified_at IS NOT NULL));
                END IF;
                IF NOT EXISTS (SELECT 1 FROM pg_constraint
                                WHERE conname = 'position_legs_verified_needs_evidence') THEN
                    ALTER TABLE position_legs ADD CONSTRAINT position_legs_verified_needs_evidence
                        CHECK (provenance <> 'BROKER_VERIFIED'
                               OR (broker_ref IS NOT NULL AND verified_event IS NOT NULL
                                   AND verified_at IS NOT NULL));
                END IF;
            END $$;
        """)

        # A confirmation number is the broker's identity for ONE fill, so the same one arriving
        # twice is the same fill arriving twice. NULL stays unconstrained: one broker issues no
        # references at all, and NULL there is a property of that export, not a gap.
        try:
            await conn.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS uq_position_lots_broker_ref
                    ON position_lots (broker_ref) WHERE broker_ref IS NOT NULL
            """)
        except Exception as e:
            print(f"WARNING: broker_ref uniqueness not applied: {type(e).__name__}: {e}")

        # Brief 05: Committee override tracking on signals and trades
        try:
            await conn.execute("""
                ALTER TABLE signals
                ADD COLUMN IF NOT EXISTS is_committee_override BOOLEAN DEFAULT FALSE,
                ADD COLUMN IF NOT EXISTS override_reason TEXT
            """)
        except Exception as e:
            print(f"WARNING: signals ALTER TABLE 3 skipped: {e}")
        await conn.execute("""
            ALTER TABLE trades
            ADD COLUMN IF NOT EXISTS committee_action VARCHAR(20),
            ADD COLUMN IF NOT EXISTS committee_conviction VARCHAR(20),
            ADD COLUMN IF NOT EXISTS is_committee_override BOOLEAN DEFAULT FALSE
        """)

        # Brief 05b: Fix negative entry_price for options positions
        # Entry price should always be positive; structure determines credit vs debit PnL
        async with conn.transaction():                                # R-IV.462(b)
            await name_actor(conn, BOOT_MIGRATION, "boot: Brief 05b entry_price sign")
            await conn.execute("""
                UPDATE unified_positions
                SET entry_price = ABS(entry_price)
                WHERE entry_price < 0
            """)

        # Brief 07: Cash flow events for accurate P&L calculation
        await conn.execute("""
            -- R-IV.632(c)2: account_name carries NO DEFAULT. It was `DEFAULT 'Robinhood'`,
            -- a display-style spelling the live ledger does not use (it holds ROBINHOOD,
            -- FIDELITY_ROTH, OUT_OF_SCOPE), so an insert omitting the column would have
            -- filed money under a FOURTH spelling that `WHERE account_name = 'ROBINHOOD'`
            -- -- the loss alert's own query -- could never match. All nine inserters name
            -- the column explicitly, so the default was never a convenience, only a trap:
            -- an account is not a thing to guess on a money row. NOT NULL now means the
            -- writer must say which account.
            CREATE TABLE IF NOT EXISTS cash_flows (
                id SERIAL PRIMARY KEY,
                account_name TEXT NOT NULL,
                flow_type TEXT NOT NULL,
                amount NUMERIC(10,2) NOT NULL,
                description TEXT,
                activity_date DATE NOT NULL,
                imported_from TEXT DEFAULT 'csv'
            )
        """)

        # Money integrity (R-IV.493(f) / R-IV.497(c)): `cash_flows` IS the ledger.
        # Not a rival table — a second ledger is the two-authors failure this
        # codebase keeps paying for. What it lacked was a way to say WHICH movement
        # a row is (`source_ref`: the position, the broker reference, the file) and a
        # way to refuse the same movement twice (`dedup_key`), which is what makes a
        # re-import safe and therefore what makes the history completable at all.
        # R-IV.551(d)2: a re-anchor must be able to return its ORIGINAL result on a
        # repeat key -- the derived figure before, the figure entered, the difference.
        # The entered figure is the row's own amount, but the other two are computed
        # at write time and gone by the next read, so the row keeps them. Encoding
        # them into the description and parsing prose back out is the fragility this
        # avoids.
        for _col, _type in (("source_ref", "TEXT"), ("dedup_key", "TEXT"),
                            ("meta", "JSONB")):
            await conn.execute(
                "ALTER TABLE cash_flows ADD COLUMN IF NOT EXISTS %s %s" % (_col, _type))
        # PARTIAL, so the rows already in the table -- which have no key and cannot be
        # given one retroactively without inventing their provenance -- are not forced
        # to collide with each other.
        await conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_cash_flows_dedup
                ON cash_flows (account_name, dedup_key)
             WHERE dedup_key IS NOT NULL
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_cash_flows_account_date
                ON cash_flows (account_name, activity_date)
        """)

        # R-IV.557(c): `occurrence` DEFAULTED TO 1 while every route keys on 0.
        #
        # The column's only job is to tell two identical same-day movements apart,
        # so it has to describe the key that identifies the row -- and a row whose
        # key encodes 0 while the column says 1 describes nothing. Nothing in this
        # book is a second occurrence of anything: a census over all 42 rows found
        # one duplicated (account, type, amount, date) group, and its two rows are
        # distinguished by their idempotency keys rather than by a counter.
        await conn.execute(
            "ALTER TABLE cash_flows ALTER COLUMN occurrence SET DEFAULT 0")

        # Every correction to a ledger row leaves a row of its own. A money table
        # that can be edited without a trace is one nobody can audit, and "we fixed
        # some of them" is not a statement anyone can check afterwards.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS cash_flow_corrections (
                id           BIGSERIAL   PRIMARY KEY,
                cash_flow_id INTEGER     NOT NULL,
                column_name  TEXT        NOT NULL,
                old_value    TEXT,
                new_value    TEXT,
                reason       TEXT        NOT NULL,
                ruling       TEXT        NOT NULL,
                actor        TEXT        NOT NULL,
                created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_cash_flow_corrections_row
                ON cash_flow_corrections (cash_flow_id)
        """)

        # Brief 07: RH trade history imported from CSV exports
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS rh_trade_history (
                id SERIAL PRIMARY KEY,
                activity_date DATE NOT NULL,
                settle_date DATE,
                ticker TEXT NOT NULL,
                description TEXT NOT NULL,
                trans_code TEXT NOT NULL,
                quantity NUMERIC(10,4),
                price NUMERIC(10,4),
                amount NUMERIC(12,2) NOT NULL,
                is_option BOOLEAN NOT NULL DEFAULT FALSE,
                option_type TEXT,
                strike NUMERIC(10,2),
                expiry DATE,
                trade_group_id TEXT,
                signal_id TEXT,
                imported_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                occurrence SMALLINT NOT NULL DEFAULT 0,
                -- occurrence = 0-indexed copy number for identical same-day same-price
                -- fills. Robinhood CSVs carry no fill/order ID, so two genuine identical
                -- fills are indistinguishable by content; the importer stamps occurrence
                -- so both persist while re-imports stay idempotent. See import_rh_csv_cli.
                -- NULLS NOT DISTINCT so OEXP rows (price = NULL) collide correctly and
                -- don't re-insert on every import (NULL would otherwise read as distinct).
                UNIQUE NULLS NOT DISTINCT
                    (activity_date, ticker, description, trans_code, quantity, price, occurrence)
            )
        """)

        # Brief 07: Seed account balances — ONLY on a genuinely empty table (fresh
        # bootstrap). DEF-SEED-RESURRECTION fix (2026-07-24): the prior per-account
        # `WHERE NOT EXISTS (... account_name = X)` guards resurrected deliberately-
        # deleted rows on EVERY deploy (e.g. the 2026-07-23 IBKR delete + 401A/403B ->
        # BROKERAGE_LINK_401K merge came back as seed rows on the next restart). A single
        # truly-empty-table guard, evaluated once before any insert, prevents that. Seed
        # VALUES are unchanged placeholders — on a real fresh bootstrap they carry stale
        # numbers, acceptable for placeholders (flagged in the completion doc).
        if not await conn.fetchval("SELECT EXISTS (SELECT 1 FROM account_balances)"):
            # ── R-IV.632(c)2: the seed speaks the CANONICAL vocabulary ────────────────
            # It used to seed display-style names -- 'Robinhood', 'Fidelity Roth',
            # 'Fidelity 401A', 'Fidelity 403B', 'Interactive Brokers' -- while the live
            # table holds canonical keys. The empty-table guard above (DEF-SEED-
            # RESURRECTION, 2cddf49) means this only ever fires on an empty table, and on
            # that day it would have repopulated the very vocabulary R-IV.394 was written
            # to clean up, INCLUDING a separate 'Fidelity 401A' row that the registry now
            # spells FIDELITY_401A. A seed is a vocabulary writer like any other.
            #
            # The out-of-scope accounts are not seeded at all: the 403(b) and the retired
            # IBKR are not tracked, and seeding a row for an untracked account is how one
            # gets summed by a later reader.
            #
            # BALANCE IS A PLACEHOLDER, NOT A READING. The column is NOT NULL, so a row
            # must carry a number; `cash` is nullable and is left NULL, because unknown
            # cash and zero cash are different claims and only one of them is true here.
            # `updated_by` says so out loud, and the principal's form supplies the real
            # figures (R-IV.632(c)2).
            from models.accounts import CANONICAL_ACCOUNTS as _SEED_ACCOUNTS

            _BROKER = {"ROBINHOOD": "robinhood", "FIDELITY_ROTH": "fidelity",
                       "FIDELITY_401A": "fidelity"}
            for _acct in _SEED_ACCOUNTS:
                await conn.execute("""
                    INSERT INTO account_balances (account_name, broker, balance, updated_by)
                    SELECT $1, $2, 0.00, 'seed: awaiting the first cash entry'
                    WHERE NOT EXISTS (
                        SELECT 1 FROM account_balances WHERE account_name = $1)
                """, _acct, _BROKER.get(_acct, "unknown"))

        # Balance snapshots — daily EOD photo of each account for PnL tracking
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS spy_minute_bars (
                -- R-IV.680(b). Side-measure 3 prices SPY at the finest bar at or before each
                -- fire minute, and the vendor serves 1m for the TRAILING 30 DAYS ONLY -- so the
                -- lens's own inputs expire. This is the system of record; a capture file in one
                -- lane's working directory is evidence, not a record the grader can read.
                bar_at TIMESTAMPTZ PRIMARY KEY,
                -- the ET session the bar belongs to, from zoneinfo and never a fixed offset.
                session_date DATE NOT NULL,
                -- NUMERIC(18,8), wide enough to hold the vendor's value FAITHFULLY. A
                -- NUMERIC(12,4) would silently truncate 770.0900268554688, which is changing a
                -- recorded price to make it fit a column.
                open NUMERIC(18,8),
                high NUMERIC(18,8),
                low NUMERIC(18,8),
                close NUMERIC(18,8),
                volume BIGINT,
                -- ON EVERY ROW, not only the ones needing an excuse: which vendor and basis
                -- produced it, or `ferry:<sha256>` naming the capture it was verified against.
                provenance TEXT NOT NULL,
                fetched_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_spy_minute_bars_session
            ON spy_minute_bars(session_date, bar_at)
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS market_tide_history (
                -- R-IV.675(b). KEYED BY UW'S OWN TICK TIMESTAMP, not the hub's fetch time:
                -- each call returns the session's series so far, so the whole series is
                -- upserted every poll and a re-read of a session converges on the same rows.
                -- A key built from `fetched_at` would mint 81 duplicates an hour instead.
                tick_at TIMESTAMPTZ PRIMARY KEY,
                -- UW's own `date`, kept as sent rather than derived from `tick_at`: a 16:10 ET
                -- tick derived in UTC lands on the following day.
                session_date DATE,
                -- NUMERIC, NOT float. The vendor sends these as STRINGS ("20650902.0000") and
                -- this is the only point the exact value still exists to cast from.
                net_call_premium NUMERIC(20,4),
                net_put_premium NUMERIC(20,4),
                net_volume BIGINT,
                fetched_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                -- which instrument wrote it: the live 5-minute warmer or a dated backfill.
                source TEXT NOT NULL
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_market_tide_history_session
            ON market_tide_history(session_date, tick_at)
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS balance_snapshots (
                id SERIAL PRIMARY KEY,
                snapshot_date DATE NOT NULL,
                account_name TEXT NOT NULL,
                balance NUMERIC(12,2) NOT NULL,
                cash NUMERIC(12,2),
                position_value NUMERIC(12,2),
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE(snapshot_date, account_name)
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_balance_snapshots_date
            ON balance_snapshots(account_name, snapshot_date DESC)
        """)

        # UW Flow events — persistent history for flow velocity analysis
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS flow_events (
                id SERIAL PRIMARY KEY,
                ticker TEXT NOT NULL,
                pc_ratio NUMERIC(5,2),
                call_volume BIGINT,
                put_volume BIGINT,
                total_premium BIGINT,
                call_premium BIGINT,
                put_premium BIGINT,
                flow_sentiment TEXT,
                price NUMERIC(10,2),
                change_pct NUMERIC(6,2),
                volume BIGINT,
                source TEXT DEFAULT 'uw_watcher',
                captured_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_flow_events_ticker_time ON flow_events(ticker, captured_at DESC)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_flow_events_time ON flow_events(captured_at DESC)
        """)
        # R-IV.1638(i)5: which side paid (display only). Nullable, no default -- a metadata-only
        # change; rows written before this stay NULL (unavailable), never 0.
        await conn.execute("""
            ALTER TABLE flow_events
                ADD COLUMN IF NOT EXISTS call_bought BIGINT,
                ADD COLUMN IF NOT EXISTS call_sold BIGINT,
                ADD COLUMN IF NOT EXISTS put_bought BIGINT,
                ADD COLUMN IF NOT EXISTS put_sold BIGINT,
                ADD COLUMN IF NOT EXISTS net_bought BIGINT
        """)
        # Auto-clean old flow events (>90 days) on deploy
        await conn.execute("""
            DELETE FROM flow_events WHERE captured_at < NOW() - INTERVAL '90 days'
        """)

        # Triton Step-0 (migration 021): whale-flow forward-edge shadow logger.
        # SHADOW-ONLY — nothing reads this for scoring/pipeline. Authoritative DDL
        # (mirrors migrations/021_triton_flow_shadow.sql — keep in sync).
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS triton_flow_shadow (
                id                  SERIAL PRIMARY KEY,
                uw_alert_id         TEXT UNIQUE NOT NULL,
                fired_at            TIMESTAMPTZ,
                ticker              TEXT NOT NULL,
                direction           TEXT,
                premium_usd         BIGINT,
                is_sweep            BOOLEAN,
                liquidity_bucket    TEXT,
                spot_at_fire        NUMERIC(12,4),
                chg_pct_day         NUMERIC(8,4),
                prior_5d_ret        NUMERIC(8,4),
                is_liquid20         BOOLEAN,
                is_megacap_ai       BOOLEAN,
                bias_level_at_fire  TEXT,
                gex_regime_at_fire  TEXT,
                fwd_ret_1d          NUMERIC(8,4),
                fwd_ret_3d          NUMERIC(8,4),
                fwd_ret_5d          NUMERIC(8,4),
                graded_at           TIMESTAMPTZ,
                raw                 JSONB,
                created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_triton_flow_shadow_ungraded
                ON triton_flow_shadow (fired_at) WHERE graded_at IS NULL
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_triton_flow_shadow_fired
                ON triton_flow_shadow (fired_at DESC)
        """)

        # R-IV.497(d): the append-only ledger of Triton grades. triton_flow_shadow
        # keeps the LATEST grade, so every existing reader is unchanged; this table
        # keeps EVERY grade ever written, including the one a Friday read consumed.
        # A re-grade lands beside its predecessor instead of replacing it, because a
        # figure a read has already stood on is not ours to rewrite.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS triton_grade_versions (
                id          BIGSERIAL PRIMARY KEY,
                row_id      INTEGER     NOT NULL,
                version     INTEGER     NOT NULL,
                fwd_ret_1d  NUMERIC(8,4),
                fwd_ret_3d  NUMERIC(8,4),
                fwd_ret_5d  NUMERIC(8,4),
                provider    TEXT,
                pinned      BOOLEAN,
                graded_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE (row_id, version)
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_triton_grade_versions_row
                ON triton_grade_versions (row_id, version)
        """)

        # Amendment 4(b) (R-IV.521 / R-IV.522(b)1): EVERY GRADE RECORDS THE SESSION
        # DATE OF THE CLOSE IT USED. A grade is valid only when that date IS its
        # horizon session, and before these columns existed no grade could be shown
        # free of the substitution Amendment 4(a) found. Added, never backfilled:
        # NULL here means "made before provenance was recorded", which is exactly
        # what 4(e) says such grades are — kept, and used by no read.
        for _col in ("entry_session", "session_1d", "session_3d", "session_5d"):
            await conn.execute(
                "ALTER TABLE triton_grade_versions "
                "ADD COLUMN IF NOT EXISTS %s DATE" % _col)
        # The horizons left ungraded under 4(c), as "3d@2026-09-22" pairs, so 4(d)'s
        # face can list ticker, horizon and session without re-deriving them.
        await conn.execute("""
            ALTER TABLE triton_grade_versions
                ADD COLUMN IF NOT EXISTS session_gaps TEXT
        """)

        # Amendment 4(c): "after three separate requests". Three calls inside one
        # pass are not three requests — the vendor served DIFFERENT coverage to
        # identical requests days apart (R-IV.517(b)), so the count has to survive
        # the pass that made it. One row per (ticker, session, provider): the claim
        # is about a vendor's coverage of a session, not about any grade.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS triton_session_bar_attempts (
                ticker           TEXT        NOT NULL,
                session_date     DATE        NOT NULL,
                provider         TEXT        NOT NULL,
                attempts         INTEGER     NOT NULL DEFAULT 0,
                first_attempt_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                last_attempt_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (ticker, session_date, provider)
            )
        """)

        # Migration 031 (S8, R-IV.361): forward option-chain collection.
        # raw_contract_count/truncated exist because UW caps the chain call at
        # 500 and a censored capture is indistinguishable from a thin market.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS option_chain_snapshots (
                id                  BIGSERIAL PRIMARY KEY,
                captured_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                session_date        DATE        NOT NULL,
                ticker              TEXT        NOT NULL,
                expiry              DATE        NOT NULL,
                dte                 INTEGER     NOT NULL,
                contract_type       TEXT        NOT NULL,
                strike              NUMERIC(12,4) NOT NULL,
                bid                 NUMERIC(12,4),
                ask                 NUMERIC(12,4),
                iv                  NUMERIC(10,6),
                open_interest       BIGINT,
                volume              BIGINT,
                raw_contract_count  INTEGER,
                truncated           BOOLEAN     NOT NULL DEFAULT FALSE,
                source              TEXT        NOT NULL DEFAULT 'uw',
                UNIQUE (session_date, ticker, expiry, contract_type, strike)
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_option_chain_snap_session
                ON option_chain_snapshots (session_date DESC, ticker)
        """)

        # R-IV.1082(b): the forward option bid/ask capture. SEPARATE from
        # option_chain_snapshots above, which is one 30-45 DTE capture a day for two
        # tickers; this is 8 names x 0-3 DTE x 12 intraday slots, and the slot IS part
        # of the identity -- the same contract is captured twelve times a session and
        # each row is evidence about its own slot only.
        #
        # atm_method is stored because the +/-5 strike window has to be centred on
        # something, and the three routes are not equally good: a window centred by
        # `delta` is strong, by `parity` acceptable, by `median` weak. A reader that
        # cannot tell which was used cannot weight the row.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS option_quote_capture (
                id                  BIGSERIAL PRIMARY KEY,
                captured_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                session_date        DATE        NOT NULL,
                slot_et             TEXT        NOT NULL,
                ticker              TEXT        NOT NULL,
                expiry              DATE        NOT NULL,
                dte                 INTEGER     NOT NULL,
                contract_type       TEXT        NOT NULL,
                strike              NUMERIC(12,4) NOT NULL,
                bid                 NUMERIC(12,4),
                ask                 NUMERIC(12,4),
                mid                 NUMERIC(12,4),
                iv                  NUMERIC(10,6),
                delta               NUMERIC(10,6),
                volume              BIGINT,
                open_interest       BIGINT,
                atm_strike          NUMERIC(12,4),
                atm_method          TEXT,
                raw_contract_count  INTEGER,
                truncated           BOOLEAN     NOT NULL DEFAULT FALSE,
                caller_tag          TEXT        NOT NULL DEFAULT 'option_quote_capture',
                UNIQUE (session_date, slot_et, ticker, expiry, contract_type, strike)
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_oqc_session_slot
                ON option_quote_capture (session_date DESC, slot_et, ticker)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_oqc_contract
                ON option_quote_capture (ticker, expiry, contract_type, strike, session_date)
        """)

        # R-IV.1398(b)1: the 5-minute ATM-vertical grid. A SEPARATE TABLE from
        # option_quote_capture above, and not a widening of it, for two reasons:
        #
        #   * its identity is (session, slot, ticker, expiry, LEG ROLE), not (..., type,
        #     strike). The grid stores four named legs of a vertical, and the role is what
        #     a reader selects on -- "the short call at 11:25" -- while the strike is the
        #     OUTCOME of the move calculation and varies slot to slot for the same leg.
        #   * mixing a 5-minute series into a 30-minute table would break the other
        #     table's own coverage arithmetic: `option_quote_capture.capture_status`
        #     counts DISTINCT slot_et against its thirteen expected slots, and 75 grid
        #     slots in the same rows would read as a flood of unexpected captures.
        #
        # implied_move and implied_move_method travel together, always: a move of 3.20
        # means nothing without knowing whether it came from the straddle (a price) or
        # from the vendor's IV field (a model, plan-gated and seen absent). The same
        # contract as atm_method beside it.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS option_quote_grid (
                id                   BIGSERIAL PRIMARY KEY,
                captured_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                session_date         DATE        NOT NULL,
                slot_et              TEXT        NOT NULL,
                ticker               TEXT        NOT NULL,
                expiry               DATE        NOT NULL,
                dte                  INTEGER     NOT NULL,
                leg_role             TEXT        NOT NULL,
                contract_type        TEXT        NOT NULL,
                strike               NUMERIC(12,4) NOT NULL,
                bid                  NUMERIC(12,4),
                ask                  NUMERIC(12,4),
                mid                  NUMERIC(12,4),
                iv                   NUMERIC(10,6),
                delta                NUMERIC(10,6),
                volume               BIGINT,
                open_interest        BIGINT,
                atm_strike           NUMERIC(12,4),
                atm_method           TEXT,
                implied_move         NUMERIC(12,4),
                implied_move_method  TEXT,
                short_leg_degenerate BOOLEAN     NOT NULL DEFAULT FALSE,
                raw_contract_count   INTEGER,
                truncated            BOOLEAN     NOT NULL DEFAULT FALSE,
                caller_tag           TEXT        NOT NULL DEFAULT 'option_quote_grid',
                UNIQUE (session_date, slot_et, ticker, expiry, leg_role)
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_oqg_session_slot
                ON option_quote_grid (session_date DESC, slot_et, ticker)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_oqg_leg
                ON option_quote_grid (ticker, leg_role, session_date DESC, slot_et)
        """)

        # R-IV.1469(e)2: the STRIKE BAND beside the grid, for TRITON-R2's money gate.
        # Its own table because its identity is the opposite of the grid's: the band is a
        # SET of listed strikes (every one between two bounds, plus one beyond each end), so
        # (contract_type, strike) IS the key here, while the grid's four rows are keyed by
        # leg role (test_the_grid_tables_identity_is_the_LEG_ROLE). The inputs that set the
        # bounds travel on every row, so a reader can re-derive which strikes should be there.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS option_quote_grid_band (
                id                   BIGSERIAL PRIMARY KEY,
                captured_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                session_date         DATE        NOT NULL,
                slot_et              TEXT        NOT NULL,
                ticker               TEXT        NOT NULL,
                expiry               DATE        NOT NULL,
                dte                  INTEGER     NOT NULL,
                contract_type        TEXT        NOT NULL,
                strike               NUMERIC(12,4) NOT NULL,
                bid                  NUMERIC(12,4),
                ask                  NUMERIC(12,4),
                mid                  NUMERIC(12,4),
                iv                   NUMERIC(10,6),
                delta                NUMERIC(10,6),
                volume               BIGINT,
                open_interest        BIGINT,
                spot                 NUMERIC(12,4) NOT NULL,
                spot_method          TEXT        NOT NULL,
                sigma                NUMERIC(10,6) NOT NULL,
                sigma_session        DATE        NOT NULL,
                tau_minutes          NUMERIC(8,2) NOT NULL,
                implied_move         NUMERIC(12,4) NOT NULL,
                margin               NUMERIC(12,4) NOT NULL,
                band_lo              NUMERIC(12,4) NOT NULL,
                band_hi              NUMERIC(12,4) NOT NULL,
                beyond_lo_listed     BOOLEAN     NOT NULL,
                beyond_hi_listed     BOOLEAN     NOT NULL,
                raw_contract_count   INTEGER,
                truncated            BOOLEAN     NOT NULL DEFAULT FALSE,
                caller_tag           TEXT        NOT NULL DEFAULT 'option_quote_grid',
                UNIQUE (session_date, slot_et, ticker, expiry, contract_type, strike)
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_oqgb_session_ticker
                ON option_quote_grid_band (session_date DESC, ticker, slot_et)
        """)

        # Migration 032 (R-IV.394, T1): the mark guard's verdict column. On any
        # non-OK value unrealized_pnl was NOT written -- never zeroed, because a
        # zero P&L is a CLAIM that the position is flat.
        await conn.execute("""
            ALTER TABLE unified_positions
                ADD COLUMN IF NOT EXISTS mark_status TEXT
        """)
        await conn.execute("""
            ALTER TABLE unified_positions
                ADD COLUMN IF NOT EXISTS mark_checked_at TIMESTAMPTZ
        """)

        # Migration 030 (R-IV.360(2), T5b): stored instrument class. The grader's
        # queue reads it to stop re-selecting rows that can never grade.
        await conn.execute("""
            ALTER TABLE triton_flow_shadow
                ADD COLUMN IF NOT EXISTS instrument_class TEXT
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_triton_shadow_ungraded_gradeable
                ON triton_flow_shadow (fired_at)
                WHERE graded_at IS NULL
                  AND (instrument_class IS NULL OR instrument_class <> 'cash_settled_index')
        """)

        # Migration 029 (R-IV.325(b)): provenance on every graded row.
        # NULL means NOT GRADED -- never "vendor unknown". The backfill that
        # establishes `provider IS NULL <-> graded_at IS NULL` is Phase B,
        # scripts/backfill_029_provider.py, run at the deploy under its seal.
        await conn.execute("""
            ALTER TABLE triton_flow_shadow
                ADD COLUMN IF NOT EXISTS provider TEXT
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_triton_flow_shadow_ticker
                ON triton_flow_shadow (ticker, fired_at DESC)
        """)
        # PURGE FREEZE (R-IV.1195(c)). A 90-day retention DELETE on UNGRADED
        # triton_flow_shadow rows ran here, from init_database(), on EVERY boot.
        #
        # WHY IT IS GONE RATHER THAN NARROWED, which the ruling is explicit about: a
        # 90-day window measured from NOW() is a moving edge, and around 2026-11-14 it
        # reaches rows fired from 2026-08-17 -- the registered forward test's own data,
        # days before the 11-20 TRITON decision. A narrowed window would still be a
        # moving edge; only removing the statement stops it moving.
        #
        # It also explains a figure the record treated as fixed: "id <= 377783 = 7,014"
        # was never an invariant. It DECAYED on every deploy, which is why it measured
        # 6,993 later. Recorded as a decaying figure, not an invariant.
        #
        # The retention policy itself is undecided and belongs to
        # DEF-TRITON-RETENTION-DARK. Nothing is purged until that is ruled.
        #
        # Guarded by test_triton_purge_freeze_r1195.py, which fails if ANY startup path
        # grows a DELETE against this table again.

        # Regime v1 (R-IV.1195(b), mirrors migrations/053). DISPLAY ONLY (#42): these rows
        # drive the Regime Strategy card and nothing else -- no gate, cap, kill-switch,
        # Kairos input or grade reads them, which a CI check enforces. APPEND-ONLY per
        # section 8: one row per (as_of, rules_version), and a re-run that disagrees with an
        # earlier one is refused by the unique key and recorded in regime_audit rather than
        # overwriting the evidence of the disagreement.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS regime_snapshots (
                id              SERIAL PRIMARY KEY,
                as_of           DATE NOT NULL,
                rules_version   TEXT NOT NULL,
                regime          TEXT,
                shown_regime    TEXT,
                label           TEXT,
                tags            TEXT[] NOT NULL DEFAULT '{}',
                basis           TEXT,
                not_evaluable   TEXT[] NOT NULL DEFAULT '{}',
                settled         BOOLEAN NOT NULL,
                pending         TEXT,
                pending_closes  INT,
                held_sessions   INT,
                change          TEXT,
                blocked         TEXT,
                inputs_json     JSONB,
                seeded          BOOLEAN NOT NULL DEFAULT FALSE,
                created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
                UNIQUE (as_of, rules_version)
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_regime_snapshots_as_of
                ON regime_snapshots (as_of DESC)
        """)
        # A refusal is a ROW, not an absence. A nightly job that skipped a session silently is
        # the R-IV.1175 fault, so every run records what it did -- including writing nothing.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS regime_audit (
                id              SERIAL PRIMARY KEY,
                as_of           DATE,
                rules_version   TEXT,
                action          TEXT NOT NULL,
                detail          TEXT NOT NULL,
                rows_written    INT NOT NULL DEFAULT 0,
                created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_regime_audit_created
                ON regime_audit (created_at DESC)
        """)

        # Regime v1 settled-close series + room for two seeds (R-IV.1203(b), mirrors
        # migrations/055).
        #
        # A SECOND BAR TABLE, not a repair of stable_daily_bars, because they answer different
        # questions and R-IV.1203 rules on both separately. stable_daily_bars is FULLY ADJUSTED
        # (splits and dividends) and stays that way -- (c) says that is correct for moving
        # averages and breadth. This series is SPLIT-ADJUSTED AND NOT DIVIDEND-ADJUSTED, which
        # is the basis a settled close has to be on. One table cannot be both bases at once.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS regime_daily_bars (
                ticker        TEXT NOT NULL,
                date          DATE NOT NULL,
                o             DOUBLE PRECISION,
                h             DOUBLE PRECISION,
                l             DOUBLE PRECISION,
                c             DOUBLE PRECISION,
                v             BIGINT,
                close_source  TEXT NOT NULL,
                uw_verified   BOOLEAN NOT NULL DEFAULT FALSE,
                fetched_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY (ticker, date)
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_regime_daily_bars_date
                ON regime_daily_bars (date DESC)
        """)
        # R-IV.1203(b)2: "Keep the old seed rows, marked superseded; do not delete them." The
        # old key (as_of, rules_version) makes a second row for the same session impossible, so
        # re-seeding could only have happened by deleting -- which the ruling forbids. The key
        # gains the source the row was computed from.
        await conn.execute("""
            ALTER TABLE regime_snapshots
                ADD COLUMN IF NOT EXISTS close_source TEXT
        """)
        await conn.execute("""
            ALTER TABLE regime_snapshots
                ADD COLUMN IF NOT EXISTS superseded BOOLEAN NOT NULL DEFAULT FALSE
        """)
        # Guarded on close_source IS NULL, so a re-run cannot re-mark rows written since --
        # which would supersede the NEW seed with its own marker.
        await conn.execute("""
            UPDATE regime_snapshots
               SET close_source = 'stable_daily_bars', superseded = TRUE
             WHERE close_source IS NULL
        """)
        await conn.execute("""
            ALTER TABLE regime_snapshots
                DROP CONSTRAINT IF EXISTS regime_snapshots_as_of_rules_version_key
        """)
        # R-IV.1288(b)2: THE UNIQUE KEY IS NOW PARTIAL, over CURRENT rows only.
        #
        # The table is append-only by design -- "a label is a judgement about a session, and
        # replacing one destroys the evidence that it changed" -- and `superseded` is how a
        # corrected judgement is supposed to sit beside the one it replaces. But the unqualified
        # unique index made that impossible for the SAME (as_of, rules_version, close_source):
        # a superseded row still occupied the key, so the only way to correct a label was to
        # UPDATE it in place, which is exactly what the design forbids. It had never bitten
        # because the one supersession so far was v1 -> v2, and those differ in rules_version.
        #
        # R-IV.1288(b)2 asks for both at once -- "write the two v2-basis rows now (append-only)
        # ... and mark the two nightly-basis rows superseded" -- which only the partial form
        # allows. The invariant it still enforces is the one that matters: AT MOST ONE CURRENT
        # ROW per (session, rules version, close source). Every read on this table already
        # filters `superseded = FALSE`.
        await conn.execute("""
            DROP INDEX IF EXISTS uq_regime_snapshots_asof_rules_source
        """)
        await conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS uq_regime_snapshots_current_asof_rules_source
                ON regime_snapshots (as_of, rules_version, close_source)
             WHERE superseded = FALSE
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_regime_snapshots_current
                ON regime_snapshots (as_of DESC) WHERE superseded = FALSE
        """)

        # UW budget watchdog (Fable 2026-07-09): durable per-day UW-burn snapshot so
        # the 48h Redis counter TTL can never blind us (mirrors migrations/022; the
        # snapshot job also creates this defensively). day='_TOTAL' caller = grand total.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS uw_daily_burn (
                day             DATE NOT NULL,
                caller          TEXT NOT NULL,
                count           INT  NOT NULL,
                snapshotted_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY (day, caller)
            )
        """)

        # Stater Swap v2 S-1 Phase 1 (migration 023): crypto vendor health-state
        # audit trail (LIVE/DEGRADED/DEAD transitions + sanction/replace decisions).
        # Append-only on transitions (mirrors migrations/023_crypto_vendor_health_audit.sql
        # — keep in sync).
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS crypto_vendor_health_audit (
                id                  SERIAL PRIMARY KEY,
                vendor              TEXT NOT NULL,
                feed_type           TEXT NOT NULL,
                symbol              TEXT NOT NULL,
                status              TEXT NOT NULL,
                previous_status     TEXT,
                reason              TEXT,
                as_of               TIMESTAMPTZ,
                data_age_seconds    NUMERIC,
                sanction_decision   TEXT,
                created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_crypto_vendor_health_latest
                ON crypto_vendor_health_audit (vendor, feed_type, symbol, created_at DESC)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_crypto_vendor_health_dead
                ON crypto_vendor_health_audit (created_at DESC)
                WHERE status = 'DEAD'
        """)

        # Stater Swap v2 S-1 Phase 4 (migration 024): crypto dual-write shadow
        # evidence table. NOTHING reads this for scoring/pipeline -- inert
        # evidence data for the F-4 cutover diff report (mirrors
        # migrations/024_crypto_dual_write_shadow.sql -- keep in sync).
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS crypto_dual_write_shadow (
                id                      SERIAL PRIMARY KEY,
                shadow_signal_id        TEXT UNIQUE NOT NULL,
                real_signal_id          TEXT NOT NULL,
                ticker                  TEXT NOT NULL,
                direction               TEXT,
                signal_type             TEXT,
                fired_at                TIMESTAMPTZ NOT NULL,
                real_score              NUMERIC,
                real_status             TEXT,
                shadow_score            NUMERIC,
                shadow_score_v2         NUMERIC,
                shadow_status           TEXT,
                l0_shadow_decision      JSONB,
                l1_shadow_decision      JSONB,
                feed_tier_v1            TEXT,
                feed_tier_v2            TEXT,
                feed_tier_v2_path       TEXT,
                confluence_badge        TEXT,
                would_flag_committee    BOOLEAN,
                raw_shadow_signal_data  JSONB,
                created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_crypto_dual_write_shadow_fired
                ON crypto_dual_write_shadow (fired_at DESC)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_crypto_dual_write_shadow_ticker
                ON crypto_dual_write_shadow (ticker, fired_at DESC)
        """)

        # Stater Swap v2 S-2 (migration 025): regime/session shadow layer.
        # Three additive tables -- crypto_regime_log (hourly heartbeat per
        # symbol), crypto_gate_shadow (one row per shadow gate evaluation),
        # crypto_gate_config (append-only hot-reload config versions). Zero
        # writes to signals/signal_outcomes/unified_positions (mirrors
        # migrations/025_crypto_regime_session.sql -- keep in sync).
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS crypto_regime_log (
                id                      BIGSERIAL PRIMARY KEY,
                computed_at             TIMESTAMPTZ NOT NULL,
                symbol                  TEXT NOT NULL,
                tier                    SMALLINT NOT NULL,
                is_master               BOOLEAN NOT NULL DEFAULT FALSE,
                regime_state            TEXT NOT NULL,
                price                   NUMERIC,
                dma50                   NUMERIC,
                price_vs_dma50_pct      NUMERIC,
                adx14                   NUMERIC,
                dma50_slope_pct         NUMERIC,
                bars_source             TEXT,
                bars_as_of              TIMESTAMPTZ,
                bar_count               INTEGER,
                data_age_seconds        INTEGER,
                degraded                BOOLEAN NOT NULL DEFAULT FALSE,
                degrade_reason          TEXT,
                session_partition       TEXT,
                event_windows           TEXT[],
                weekend_holiday_flag    BOOLEAN NOT NULL DEFAULT FALSE,
                config_version          INTEGER,
                changed                 BOOLEAN NOT NULL DEFAULT FALSE,
                created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_crypto_regime_log_symbol_computed
                ON crypto_regime_log (symbol, computed_at DESC)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_crypto_regime_log_changed
                ON crypto_regime_log (changed) WHERE changed
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS crypto_gate_shadow (
                id                      BIGSERIAL PRIMARY KEY,
                evaluated_at            TIMESTAMPTZ NOT NULL,
                signal_id               TEXT NOT NULL,
                symbol                  TEXT NOT NULL,
                tier                    SMALLINT,
                strategy                TEXT,
                strategy_canonical      TEXT,
                direction               TEXT,
                regime_master           TEXT,
                regime_symbol           TEXT,
                session_partition       TEXT,
                event_windows           TEXT[],
                weekend_holiday_flag    BOOLEAN NOT NULL DEFAULT FALSE,
                alt_gate                TEXT,
                verdict                 TEXT NOT NULL,
                reasons                 TEXT[],
                config_version          INTEGER,
                created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_crypto_gate_shadow_evaluated
                ON crypto_gate_shadow (evaluated_at DESC)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_crypto_gate_shadow_strategy_verdict
                ON crypto_gate_shadow (strategy, verdict)
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS crypto_gate_config (
                id                      SERIAL PRIMARY KEY,
                created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                created_by              TEXT NOT NULL,
                note                    TEXT,
                config                  JSONB NOT NULL
            )
        """)

        # Idempotent seed: version 1, only if the table is empty. Runs every
        # boot, no-ops after the first successful insert. gating_enabled=false
        # (hard rule 1); event_windows carries the real Phase-0 inventory
        # (s2-phase0-findings.md 0.4), not a placeholder.
        existing_gate_config = await conn.fetchval("SELECT COUNT(*) FROM crypto_gate_config")
        if not existing_gate_config:
            from config.crypto_gate_config_seed import SEED_CONFIG_V1
            await conn.execute(
                "INSERT INTO crypto_gate_config (created_by, note, config) VALUES ($1, $2, $3)",
                "SEED_S2",
                "Initial seed, S-2 Phase 1 (gating_enabled=false)",
                dumps_jsonb(SEED_CONFIG_V1),
            )
            logger.info("crypto_gate_config seeded (version 1, gating_enabled=false)")

        # S-3 Phase 2 (R-2): Cycle Extremes + CVD tape-health tables
        # Mirror of migrations/026_crypto_cycle_cvd.sql — keep in sync.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS crypto_cycle_config (
                id          SERIAL      PRIMARY KEY,
                created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                created_by  TEXT        NOT NULL,
                note        TEXT,
                config      JSONB       NOT NULL
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS crypto_cycle_log (
                id               BIGSERIAL   PRIMARY KEY,
                computed_at      TIMESTAMPTZ NOT NULL,
                symbol           TEXT        NOT NULL,
                tier             SMALLINT    NOT NULL,
                composite_score  NUMERIC,
                composite_method TEXT,
                degraded         BOOLEAN     NOT NULL DEFAULT FALSE,
                degrade_reason   TEXT,
                live_cell_count  INTEGER,
                min_live_cells   INTEGER,
                cells            JSONB       NOT NULL,
                config_version   INTEGER,
                created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_crypto_cycle_log_symbol_computed
                ON crypto_cycle_log (symbol, computed_at DESC)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_crypto_cycle_log_degraded
                ON crypto_cycle_log (degraded) WHERE degraded
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS crypto_tape_health_log (
                id                BIGSERIAL   PRIMARY KEY,
                computed_at       TIMESTAMPTZ NOT NULL,
                symbol            TEXT        NOT NULL,
                state             TEXT,
                slope             NUMERIC,
                spot_cvd          NUMERIC,
                perp_cvd          NUMERIC,
                degraded          BOOLEAN     NOT NULL DEFAULT FALSE,
                degrade_reason    TEXT,
                stale             BOOLEAN     NOT NULL DEFAULT FALSE,
                staleness_seconds INTEGER,
                config_version    INTEGER,
                created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_crypto_tape_health_log_symbol_computed
                ON crypto_tape_health_log (symbol, computed_at DESC)
        """)

        # Idempotent seed for crypto_cycle_config
        existing_cycle_config = await conn.fetchval("SELECT COUNT(*) FROM crypto_cycle_config")
        if not existing_cycle_config:
            from config.crypto_cycle_config_seed import SEED_CONFIG_V1
            await conn.execute(
                "INSERT INTO crypto_cycle_config (created_by, note, config) VALUES ($1, $2, $3)",
                "SEED_S3",
                "Initial seed, S-3 Phase 2 (dial writes zero feed rows; shadow observation only)",
                dumps_jsonb(SEED_CONFIG_V1),
            )
            logger.info("crypto_cycle_config seeded (version 1, SEED_S3)")

        # Brief 3A: Ariadne's Thread — outcome resolution columns on signals
        try:
            await conn.execute("""
                ALTER TABLE signals
                ADD COLUMN IF NOT EXISTS outcome VARCHAR(30),
                ADD COLUMN IF NOT EXISTS outcome_pnl_pct FLOAT,
                ADD COLUMN IF NOT EXISTS outcome_pnl_dollars FLOAT,
                ADD COLUMN IF NOT EXISTS outcome_resolved_at TIMESTAMPTZ,
                ADD COLUMN IF NOT EXISTS outcome_options_metrics JSONB
            """)
        except Exception as e:
            print(f"WARNING: signals ALTER TABLE 4 skipped: {e}")

        # Brief 3D: Hermes Dispatch — weekly performance reports
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS weekly_reports (
                id SERIAL PRIMARY KEY,
                week_of DATE NOT NULL,
                report_json JSONB NOT NULL,
                narrative TEXT,
                lessons JSONB,
                total_pnl FLOAT,
                total_trades INT,
                win_rate FLOAT,
                created_at TIMESTAMPTZ DEFAULT NOW()
            )
        """)

        # Phase 4E: pending_trades table (signal-to-position bridge)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS pending_trades (
                id SERIAL PRIMARY KEY,
                signal_id TEXT NOT NULL REFERENCES signals(signal_id),
                trade_type TEXT NOT NULL DEFAULT 'STOCKS',
                status TEXT NOT NULL DEFAULT 'PENDING',
                planned_entry FLOAT,
                planned_stop FLOAT,
                planned_target FLOAT,
                planned_quantity FLOAT,
                options_structure TEXT,
                options_legs JSONB,
                options_net_premium FLOAT,
                options_max_loss FLOAT,
                options_expiry TEXT,
                notes TEXT,
                created_at TIMESTAMPTZ DEFAULT NOW(),
                expires_at TIMESTAMPTZ,
                filled_at TIMESTAMPTZ,
                expired_at TIMESTAMPTZ,
                position_id INTEGER
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_pending_trades_signal ON pending_trades(signal_id);
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_pending_trades_status ON pending_trades(status);
        """)

        # Regime overrides audit table
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS regime_overrides (
                id SERIAL PRIMARY KEY,
                regime_label TEXT NOT NULL,
                direction TEXT NOT NULL DEFAULT 'NEUTRAL',
                dominant_driver TEXT,
                sectors_favored JSONB DEFAULT '[]',
                sectors_avoided JSONB DEFAULT '[]',
                theme_keywords JSONB DEFAULT '[]',
                reversal_mode BOOLEAN DEFAULT FALSE,
                expires_at TIMESTAMPTZ,
                created_at TIMESTAMPTZ DEFAULT NOW()
            )
        """)

        # Sector constituents table (Phase 2 — sector drill-down popup)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS sector_constituents (
                id SERIAL PRIMARY KEY,
                sector_etf VARCHAR(10) NOT NULL,
                sector_name VARCHAR(50) NOT NULL,
                ticker VARCHAR(10) NOT NULL,
                company_name VARCHAR(100) NOT NULL,
                market_cap BIGINT,
                avg_volume_20d BIGINT,
                rank_in_sector INTEGER,
                created_at TIMESTAMPTZ DEFAULT NOW(),
                updated_at TIMESTAMPTZ DEFAULT NOW(),
                UNIQUE(sector_etf, ticker)
            )
        """)

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_sector_constituents_etf
                ON sector_constituents(sector_etf);
        """)

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_sector_constituents_ticker
                ON sector_constituents(ticker);
        """)

        # Ticker profiles cache table (Phase 3 — single ticker analyzer)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS ticker_profiles (
                ticker VARCHAR(10) PRIMARY KEY,
                company_name VARCHAR(200),
                description TEXT,
                sector VARCHAR(50),
                industry VARCHAR(100),
                market_cap BIGINT,
                high_52w NUMERIC(12,2),
                low_52w NUMERIC(12,2),
                pe_ratio NUMERIC(8,2),
                dividend_yield NUMERIC(6,4),
                next_earnings_date DATE,
                analyst_consensus VARCHAR(20),
                analyst_count INTEGER,
                beta_spy NUMERIC(6,3),
                beta_sector NUMERIC(6,3),
                updated_at TIMESTAMPTZ DEFAULT NOW()
            )
        """)

        # Phase 4: Contextual Modifier columns on signals table
        try:
            await conn.execute("""
                ALTER TABLE signals
                ADD COLUMN IF NOT EXISTS context_modifier INTEGER DEFAULT 0,
                ADD COLUMN IF NOT EXISTS context_factors JSONB DEFAULT '{}',
                ADD COLUMN IF NOT EXISTS adjusted_score INTEGER,
                ADD COLUMN IF NOT EXISTS is_contrarian BOOLEAN DEFAULT FALSE,
                ADD COLUMN IF NOT EXISTS context_updated_at TIMESTAMPTZ
            """)
        except Exception as e:
            print(f"WARNING: signals ALTER TABLE 5 skipped: {e}")

        # Pythia Market Profile events table (P4)
        try:
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS pythia_events (
                    id SERIAL PRIMARY KEY,
                    ticker VARCHAR(20) NOT NULL,
                    alert_type VARCHAR(50),
                    price DECIMAL(10, 2),
                    direction VARCHAR(20),
                    vah DECIMAL(10, 2),
                    val DECIMAL(10, 2),
                    poc DECIMAL(10, 2),
                    va_migration VARCHAR(20),
                    poor_high BOOLEAN DEFAULT FALSE,
                    poor_low BOOLEAN DEFAULT FALSE,
                    volume_quality VARCHAR(10),
                    ib_high DECIMAL(10, 2),
                    ib_low DECIMAL(10, 2),
                    interpretation TEXT,
                    raw_payload JSONB,
                    timestamp TIMESTAMPTZ DEFAULT NOW()
                )
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_pythia_events_ticker
                ON pythia_events(ticker, timestamp DESC)
            """)
        except Exception as e:
            print(f"WARNING: pythia_events table creation skipped: {e}")

        # STRIKE-SPEC-01: IB-break shadow converter instrumentation.
        # Mirrors migrations/027_strike_ib_shadow.sql verbatim -- keep the two in sync.
        # DELETION LAW (SPEC-01 addendum s2): no retention or cleanup policy may
        # touch strike_ib_session_counts, or the pythia_events history it
        # summarizes, while the decay-instrument derivation claim is unexercised.
        try:
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS strike_feed_watermarks (
                    ticker              TEXT PRIMARY KEY,
                    baseline_sessions   INTEGER NOT NULL DEFAULT 0,
                    last_event_ts       TIMESTAMPTZ,
                    last_event_session  DATE,
                    last_ib_event_ts    TIMESTAMPTZ,
                    last_signal_ts      TIMESTAMPTZ,
                    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)
        except Exception as e:
            print(f"WARNING: strike_feed_watermarks table creation skipped: {e}")

        try:
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS strike_ib_session_counts (
                    ticker          TEXT NOT NULL,
                    session_date    DATE NOT NULL,
                    pythia_events   INTEGER NOT NULL DEFAULT 0,
                    ib_events       INTEGER NOT NULL DEFAULT 0,
                    signals_emitted INTEGER NOT NULL DEFAULT 0,
                    rejects         INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (ticker, session_date)
                )
            """)
        except Exception as e:
            print(f"WARNING: strike_ib_session_counts table creation skipped: {e}")

        # T2 of the grader-precondition build (R-IV.289).
        # Mirrors migrations/028_job_runs.sql -- keep the two in sync.
        #
        # Generic by schema, wired to ONE job in this build (the Triton grader).
        # A job absent from this table is NOT WIRED; that is never evidence the
        # job did not run.
        try:
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS job_runs (
                    id            BIGSERIAL PRIMARY KEY,
                    job_name      TEXT        NOT NULL,
                    session_date  DATE        NOT NULL,
                    started_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    finished_at   TIMESTAMPTZ,
                    status        TEXT        NOT NULL DEFAULT 'running',
                    rows_touched  INTEGER,
                    skip_reason   TEXT,
                    error         TEXT
                )
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_job_runs_job_session_ok
                    ON job_runs (job_name, session_date DESC)
                    WHERE status = 'ok'
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_job_runs_job_started
                    ON job_runs (job_name, started_at DESC)
            """)
            # R-IV.1443(b)6: a run can carry a structured record (the ARTEMIS snapshot hash).
            await conn.execute("ALTER TABLE job_runs ADD COLUMN IF NOT EXISTS detail JSONB")
        except Exception as e:
            print(f"WARNING: job_runs table creation skipped: {e}")

        # Brief C v1.1: committee_accuracy view for Phase 4 win-rate measurement
        try:
            await conn.execute("""
                CREATE OR REPLACE VIEW committee_accuracy AS
                SELECT
                    s.signal_id,
                    s.ticker,
                    s.strategy,
                    s.direction,
                    s.created_at,
                    s.decided_at                                          AS committee_decided_at,
                    s.decision_source,
                    -- Structured decision (Brief C v1.1 JSON block)
                    s.committee_data -> 'decision' ->> 'recommendation'  AS committee_recommendation,
                    s.committee_data -> 'decision' ->> 'conviction'      AS committee_conviction,
                    s.committee_data -> 'decision' ->> 'key_risk'        AS committee_key_risk,
                    -- Legacy label (pre-Brief C: TAKE/PASS/WATCHING)
                    s.committee_data ->> 'action'                        AS legacy_action,
                    -- Parse failure flag
                    COALESCE(
                        (s.committee_data -> 'decision_parse_failed')::TEXT::BOOLEAN,
                        FALSE
                    )                                                     AS decision_parse_failed,
                    -- Nick's action (set via PATCH /api/signals/{id}/action)
                    s.enrichment_data -> 'nick_decision' ->> 'action'    AS nick_action,
                    (s.enrichment_data -> 'nick_decision' ->> 'price_at_decision')::FLOAT
                                                                          AS nick_entry_price,
                    (s.enrichment_data -> 'nick_decision' ->> 'decided_at')::TIMESTAMPTZ
                                                                          AS nick_decided_at,
                    -- Outcome (resolved by outcome_resolver.py)
                    s.outcome,
                    s.outcome_pnl_pct,
                    s.outcome_resolved_at,
                    -- Computed win flag (NULL = still open)
                    CASE
                        WHEN s.outcome = 'WIN'  THEN 1
                        WHEN s.outcome = 'LOSS' THEN 0
                        ELSE NULL
                    END                                                   AS win_flag
                FROM signals s
                WHERE s.committee_data IS NOT NULL
                  AND s.committee_data != '{}'::jsonb
            """)
        except Exception as e:
            print(f"WARNING: committee_accuracy view creation skipped: {e}")

        # R-IV.423(b): Pass 9 shadow evidence, on the row (migration 033). Written by a
        # SEPARATE statement after the insert, so if this ALTER is ever skipped the signal
        # still persists and only the evidence write fails -- loudly.
        try:
            await conn.execute("""
                ALTER TABLE signals
                    ADD COLUMN IF NOT EXISTS iv_regime_legacy   JSONB,
                    ADD COLUMN IF NOT EXISTS iv_regime_v2       JSONB,
                    ADD COLUMN IF NOT EXISTS iv_regime_diverged BOOLEAN
            """)
        except Exception as e:
            print(f"WARNING: signals iv_regime evidence columns skipped (lock timeout?): {e}")

        # R-IV.422: the enrichment join, on the row (migration 034). CIRCE'S STEW writes it
        # first; every scanner follows. Written by a separate statement after the insert.
        try:
            await conn.execute("""
                ALTER TABLE signals
                    ADD COLUMN IF NOT EXISTS va_location           TEXT,
                    ADD COLUMN IF NOT EXISTS sector_rotation_state TEXT
            """)
        except Exception as e:
            print(f"WARNING: signals enrichment-join columns skipped (lock timeout?): {e}")

        # The backtest module's tables (migration 035; backtest/store.py holds the DDL).
        try:
            from backtest.store import ensure_tables as _ensure_backtest_tables
            await _ensure_backtest_tables(conn)
        except Exception as e:
            print(f"WARNING: backtest tables skipped: {e}")

        # ZEUS Phase 2: Feed tier classification column
        try:
            await conn.execute("""
                ALTER TABLE signals
                ADD COLUMN IF NOT EXISTS feed_tier VARCHAR(20) DEFAULT 'research_log'
            """)
        except Exception as e:
            print(f"WARNING: signals feed_tier column skipped (lock timeout?): {e}")

        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_signals_feed_tier ON signals(feed_tier)
        """)

        # Raschke Phase 1 (migration 012): 3-10 Oscillator shadow-mode infrastructure
        try:
            await conn.execute("""
                ALTER TABLE signals
                ADD COLUMN IF NOT EXISTS gate_type VARCHAR(20)
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_signals_gate_type
                ON signals(gate_type) WHERE gate_type IS NOT NULL
            """)
        except Exception as e:
            print(f"WARNING: signals gate_type column skipped: {e}")

        try:
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS divergence_events (
                    id SERIAL PRIMARY KEY,
                    ticker TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    bar_timestamp TIMESTAMPTZ NOT NULL,
                    div_type TEXT NOT NULL CHECK (div_type IN ('bull', 'bear')),
                    fast_pivot_prev NUMERIC(12, 6),
                    fast_pivot_curr NUMERIC(12, 6),
                    price_pivot_prev NUMERIC(12, 6),
                    price_pivot_curr NUMERIC(12, 6),
                    threshold_used NUMERIC(5, 4),
                    lookback_used INT,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    UNIQUE(ticker, timeframe, bar_timestamp, div_type)
                )
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_divergence_events_ticker_time
                ON divergence_events(ticker, bar_timestamp DESC)
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_divergence_events_type
                ON divergence_events(div_type, bar_timestamp DESC)
            """)
        except Exception as e:
            print(f"WARNING: divergence_events table creation skipped: {e}")

        # R-IV.464(f): the boot's own row gains its completion note here. A row without it is a
        # boot whose schema init did not finish -- the state that hid the 2026-09-20 15:21:32
        # restart, when the record itself sat behind the work it was meant to witness.
        await _mark_schema_ready(conn)
        print("Database schema initialized")

async def log_signal(
    signal_data: Dict[Any, Any],
    market_state: Optional[Dict[Any, Any]] = None,
    factor_snapshot: Optional[Dict[Any, Any]] = None,
) -> bool:
    """
    Log a new signal to the database
    This runs async to avoid blocking the main pipeline

    R-IV.839(b) — THE SWALLOWED-WRITE CLASS. This used to reach in with brackets for eight
    fields, three of which (entry_price, stop_loss, target_1) the schema has always allowed to
    be NULL. An ALERT has no stop and no target -- that is what makes it an alert -- so every
    alert-shaped dict raised KeyError from inside the INSERT, every emitter caught it as
    `except Exception`, and the type simply never appeared. A signal type that never persists
    is indistinguishable from one that never fired.

    Now: the six fields the DATABASE declares NOT NULL are required BY NAME, signal_id is
    generated when absent, the nullable ones bind NULL, and no failure is silent -- every one is
    logged at ERROR, counted in `signal_persist_failures` by type, and re-raised. Re-raising is
    deliberate: the caller's own bookkeeping (STRIKE's record_attempt, the scanners' counters)
    must still see the failure, and swallowing it here would just move the silence.
    """
    from database import persist_failures
    from models.signal_contract import SignalContractError, prepare

    try:
        signal_id, generated = prepare(signal_data)
    except SignalContractError as exc:
        logger.error("Signal REFUSED, not stored: %s", exc)
        await persist_failures.record(signal_data, exc)
        raise
    if generated:
        # Written back so the caller logs the id that was actually stored rather than None.
        signal_data["signal_id"] = signal_id
        logger.info("Signal had no signal_id; generated %s for type %s",
                    signal_id, signal_data.get("signal_type"))

    try:
        return await _log_signal_insert(signal_data, signal_id, market_state, factor_snapshot)
    except Exception as exc:                                        # noqa: BLE001
        # The write itself failed. ERROR + counted + RE-RAISED: the caller's own bookkeeping
        # must still see it, and catching it here would move the silence rather than end it.
        logger.error("Signal INSERT FAILED for %s (type %s): %s: %s",
                     signal_id, signal_data.get("signal_type"), type(exc).__name__, exc)
        await persist_failures.record(signal_data, exc)
        raise


async def _log_signal_insert(
    signal_data: Dict[Any, Any],
    signal_id: str,
    market_state: Optional[Dict[Any, Any]] = None,
    factor_snapshot: Optional[Dict[Any, Any]] = None,
) -> bool:
    """The INSERT. Split out so the wrapper above owns the contract check and the failure ledger
    without re-indenting the statement -- and private, so a future caller cannot reach past the
    ledger by calling the insert directly."""
    pool = await get_postgres_client()

    timestamp = _normalize_timestamp_for_db(signal_data.get("timestamp"))
    calendar_fields = await _build_calendar_metadata(timestamp, signal_data.get("ticker"))
    # Allow explicit overrides from callers while keeping auto-compute as default.
    for key in ("day_of_week", "hour_of_day", "is_opex_week", "days_to_earnings", "market_event"):
        if key in signal_data and signal_data.get(key) is not None:
            calendar_fields[key] = signal_data.get(key)
    
    bias_at_signal = signal_data.get("bias_at_signal")
    if not bias_at_signal:
        try:
            from utils.bias_snapshot import get_bias_snapshot
            bias_at_signal = await get_bias_snapshot()
        except Exception as err:
            logger.warning(f"Failed to capture bias snapshot for signal: {err}")
            bias_at_signal = None

    triggering_factors = signal_data.get("triggering_factors")
    if triggering_factors is None and (market_state is not None or factor_snapshot is not None):
        triggering_factors = {
            "market_state": market_state,
            "factor_snapshot": factor_snapshot,
        }

    async with pool.acquire() as conn:
        result = await conn.execute("""
            INSERT INTO signals (
                signal_id, timestamp, strategy, ticker, asset_class,
                direction, signal_type, entry_price, stop_loss, target_1,
                target_2, risk_reward, timeframe, bias_level, adx, line_separation,
                score, bias_alignment, triggering_factors, bias_at_signal, notes,
                day_of_week, hour_of_day, is_opex_week, days_to_earnings, market_event, signal_category,
                feed_tier, adx_value, feed_tier_ceiling, score_ceiling_reason, gate_type,
                feed_tier_v2, feed_tier_v2_path, feed_tier_diverged, confluence_badge,
                source, status, expires_at, release_at, artemis_mode
            ) VALUES (
                $1, $2, $3, $4, $5, $6, $7, $8, $9, $10,
                $11, $12, $13, $14, $15, $16, $17, $18, $19, $20,
                $21, $22, $23, $24, $25, $26, $27, $28, $29, $30, $31, $32,
                $33, $34, $35, $36, $37, $38, $39, $40, $41
            )
            ON CONFLICT (signal_id) DO NOTHING
        """,
            signal_id,
            timestamp,  # Use converted datetime
            signal_data['strategy'],
            signal_data['ticker'],
            signal_data['asset_class'],
            signal_data['direction'],
            signal_data['signal_type'],
            # NULLABLE in the schema, so .get() -- an alert carries no stop and no target, and
            # demanding them is what kept alert types out of the table entirely. NULL and not
            # 0: a zero stop is a price, an absent one is no stop at all.
            signal_data.get('entry_price'),
            signal_data.get('stop_loss'),
            signal_data.get('target_1'),
            signal_data.get('target_2'),
            signal_data.get('risk_reward'),
            signal_data.get('timeframe'),
            signal_data.get('bias_level'),
            signal_data.get('adx'),
            signal_data.get('line_separation'),
            signal_data.get('score'),
            signal_data.get('bias_alignment'),
            dumps_jsonb(triggering_factors) if triggering_factors is not None else None,
            dumps_jsonb(bias_at_signal) if bias_at_signal is not None else None,
            signal_data.get("notes"),
            calendar_fields.get("day_of_week"),
            calendar_fields.get("hour_of_day"),
            calendar_fields.get("is_opex_week"),
            calendar_fields.get("days_to_earnings"),
            calendar_fields.get("market_event"),
            signal_data.get("signal_category", "TRADE_SETUP"),
            signal_data.get("feed_tier", "research_log"),
            signal_data.get("adx_value"),                          # $29 ZEUS Ph5: float from filter
            signal_data.get("feed_tier_ceiling"),                  # $30 ZEUS Ph5: tier ceiling label
            signal_data.get("_score_ceiling_reason"),              # $31 ZEUS Ph5: why ceiling applied
            signal_data.get("gate_type"),                          # $32 Raschke P1: dual-gate shadow mode
            signal_data.get("feed_tier_v2"),                       # $33 v2 shadow tier
            signal_data.get("feed_tier_v2_path"),                  # $34 v2 qualifying path (A/B/C/D)
            signal_data.get("feed_tier_diverged", False),          # $35 v1 != v2 decision
            signal_data.get("confluence_badge"),                   # $36 UI badge
            # $37 DEF-SIGNAL-METADATA (2026-07-21): persist real provenance.
            # process_signal_unified() sets signal_data["source"] (pipeline.py
            # ~1198) to the true origin ("crypto_engine", "cta_scanner",
            # "footprint", ...); it was silently dropped here before, so the
            # column's DEFAULT 'tradingview' stamped EVERY row regardless of
            # origin. `or "tradingview"` preserves that default only for the
            # (unused) direct log_signal() caller that supplies no source.
            signal_data.get("source") or "tradingview",
            # $38 STRIKE-SPEC-01: explicit status for shadow emission. Never
            # pass NULL — explicit NULL bypasses the column DEFAULT and the
            # boot-time backfill (line ~675) flips NULL→ACTIVE anyway.
            #
            # SCOPED TO 'SHADOW' DELIBERATELY — this is a build-time deviation
            # from the brief's literal `signal_data.get("status") or "ACTIVE"`,
            # reported for ratification. The brief states "No other emitter
            # passes status". Six do. webhooks/tradingview.py:538 sets
            # status="IGNORE" on suppressed Exhaustion BULL and that dict
            # reaches THIS insert via _process_with_market_structure ->
            # process_signal_unified (:1217 preserves it, :1403 inserts it).
            # Because log_signal never passed status before, those rows have
            # always landed on the column DEFAULT 'ACTIVE' and are therefore
            # visible in board_state.py:134 and trade_ideas.py:53/294/489,
            # all of which gate on status = 'ACTIVE'. Honoring IGNORE would
            # silently drop them from those surfaces — a live-surface change
            # inside a shadow-only build, and one D4 cannot catch because D4
            # looks for stray SHADOW rows, not stray IGNORE rows.
            # The discarded-status behavior is ticketed as
            # DEF-SIGNAL-STATUS-DISCARDED, not fixed here (brief Gates:
            # "Defects encountered are ticketed, not fixed").
            "SHADOW" if signal_data.get("status") == "SHADOW" else "ACTIVE",
            # $39 DEF-SHADOW-EXPIRES-AT-DROPPED, both halves (R-IV.430(c), R-IV.432(f)). Every
            # pipeline signal computes an expiry and this INSERT used to discard it, so intraday
            # ideas stayed on the ACTIVE surfaces for the sweep's 24-hour fallback instead of 4.
            # An unreadable value is stored as NULL -- the old behaviour -- never a reason to
            # lose the signal.
            _expiry_for_db(signal_data.get("expires_at"), signal_data.get("signal_id")),
            # $40 R-IV.587(b)2: the hold lives in the row. Through the same reader as the
            # expiry, so a hold and an expiry cannot be stored in two different shapes, and an
            # unreadable value becomes NULL -- which the feed reads as "serve it now". Failing
            # OPEN is right here: a bad value should show a signal early, never hide it forever.
            _expiry_for_db(signal_data.get("release_at"), signal_data.get("signal_id")),
            # $41 R-IV.1198(b), salvage fix-first #4. The webhook has set this since Artemis
            # shipped and this INSERT discarded it -- the same swallowed-write class the
            # docstring above describes, except silent rather than raising: a key in the dict
            # that no column received. Stored as it fired; NULL for every non-Artemis signal,
            # which is what "this strategy has no mode" looks like.
            signal_data.get("artemis_mode"),
        )
        inserted = str(result).strip().endswith("1")
        if not inserted:
            logger.warning("Signal insert skipped (duplicate signal_id=%s)", signal_data.get("signal_id"))
        else:
            await _write_iv_regime_evidence(conn, signal_data)
        return inserted


def _expiry_for_db(value, signal_id=None):
    """signals.expires_at is TIMESTAMP (naive UTC). None stays None; anything unreadable is
    logged and stored as None rather than failing the INSERT."""
    if value in (None, ""):
        return None
    if not isinstance(value, (str, datetime)):
        logger.warning("expires_at of type %s not stored for %s", type(value).__name__, signal_id)
        return None
    try:
        return _normalize_timestamp_for_db(value)
    except (TypeError, ValueError) as exc:
        logger.warning("expires_at %r not stored for %s: %s", value, signal_id, exc)
        return None


async def _write_iv_regime_evidence(conn, signal_data) -> None:
    """R-IV.423(a)/(b) -- a shadow decision is persisted on the signal row, or it is not a
    shadow. Pass 9's three records are built in pipeline.apply_scoring into the in-memory
    `committee_data`, which the INSERT above never wrote: zero signals carried them.

    Own columns rather than committee_data, because committee_bridge REPLACES committee_data
    wholesale when a committee run lands -- evidence stored there would be erased later.

    A separate statement, so a failure here can never lose the signal itself. It is logged
    at ERROR: evidence that does not land is the defect this exists to close.
    """
    cd = signal_data.get("committee_data") or {}
    legacy, v2, diverged = cd.get("iv_regime_legacy"), cd.get("iv_regime_v2"), cd.get("iv_regime_diverged")
    if legacy is None and v2 is None and diverged is None:
        return                                   # the gate did not evaluate this signal
    try:
        await conn.execute(
            "UPDATE signals SET iv_regime_legacy = $2, iv_regime_v2 = $3, iv_regime_diverged = $4 "
            "WHERE signal_id = $1",
            signal_data["signal_id"],
            dumps_jsonb(legacy) if legacy is not None else None,
            dumps_jsonb(v2) if v2 is not None else None,
            diverged,
        )
    except Exception as exc:
        logger.error("iv_regime shadow evidence NOT persisted for %s: %s",
                     signal_data.get("signal_id"), exc)

async def update_signal_action(signal_id: str, action: str):
    """The principal acted on a signal. R-IV.584(e): through the one lifecycle author.

    THIS FUNCTION IS WHY 697 ROWS SAT AT COMMITTEE_REVIEW FOR UP TO 147 DAYS. It wrote
    `user_action` and left `status` exactly as it found it, so a row the principal had dismissed
    still read as awaiting a review that was never coming -- and the only writer that could have
    healed it refused to touch anything that was not ACTIVE.

    `dismissed_at` / `selected_at` are still stamped here: they are timestamps, not state, and
    nothing else writes them.

    `action` says WHICH acceptance, because the two call sites in api/positions.py are the stocks
    path and the options path and both used to send the same "SELECTED" -- so an options
    acceptance and a stock acceptance became one word, and the status they landed on was
    whichever the reader assumed.
    """
    from models.signal_lifecycle import ACCEPTED_OPTIONS, ACCEPTED_STOCKS, DISMISSED
    from services.signal_lifecycle import ACTOR_PRINCIPAL, set_state

    states = {
        "DISMISSED": (DISMISSED, "the principal dismissed it", "dismissed_at"),
        "SELECTED": (ACCEPTED_STOCKS, "the principal accepted it as stock", "selected_at"),
        "SELECTED_OPTIONS": (ACCEPTED_OPTIONS, "the principal accepted it as options",
                             "selected_at"),
    }
    if action not in states:
        logger.warning("update_signal_action: unknown action %r for %s", action, signal_id)
        return
    state, reason, stamp = states[action]

    pool = await get_postgres_client()
    async with pool.acquire() as conn:
        await set_state(conn, signal_id, state, reason=reason,
                        actor=ACTOR_PRINCIPAL, ruling="R-IV.584(e)")
        await conn.execute(
            "UPDATE signals SET " + stamp + " = NOW() WHERE signal_id = $1", signal_id)

async def create_position(signal_id: str, position_data: Dict[Any, Any]) -> Optional[int]:
    """Create a new position when user selects a trade. Returns position id if available."""
    pool = await get_postgres_client()
    
    async with pool.acquire() as conn:
        row = await conn.fetchrow("""
            INSERT INTO positions (
                signal_id, ticker, direction, entry_price, entry_time,
                stop_loss, target_1, quantity, strategy, asset_class, 
                signal_type, status, broker, target_2, bias_at_open,
                actual_entry_price
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16)
            RETURNING id
        """,
            signal_id,
            position_data['ticker'],
            position_data['direction'],
            position_data.get('entry_price'),
            position_data.get('entry_time'),
            position_data.get('stop_loss'),
            position_data.get('target_1'),
            position_data.get('quantity'),           # ADD QUANTITY
            position_data.get('strategy'),           # ADD STRATEGY
            position_data.get('asset_class'),        # ADD ASSET CLASS
            position_data.get('signal_type'),        # ADD SIGNAL TYPE
            'OPEN',
            position_data.get('broker', 'MANUAL'),
            position_data.get('target_2'),
            dumps_jsonb(position_data.get('bias_at_open')) if position_data.get('bias_at_open') is not None else None,
            position_data.get('actual_entry_price') or position_data.get('entry_price')
        )
        return row["id"] if row and "id" in row else None

async def get_open_positions() -> List[Dict[Any, Any]]:
    """Retrieve all open positions"""
    pool = await get_postgres_client()
    
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT * FROM unified_positions
            WHERE status = 'OPEN'
            ORDER BY created_at DESC
        """)
        
        logger.info(f"📊 get_open_positions query returned {len(rows)} rows")
        if rows:
            for row in rows:
                logger.info(f"  - Position: {dict(row).get('ticker')} status={dict(row).get('status')}")
        
        return [serialize_db_row(dict(row)) for row in rows]

async def log_tick_data(date: str, tick_high: int, tick_low: int, range_type: str):
    """Log daily TICK data for bias calculation"""
    pool = await get_postgres_client()
    
    async with pool.acquire() as conn:
        await conn.execute("""
            INSERT INTO tick_history (date, tick_high, tick_low, range_type)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (date) DO UPDATE 
            SET tick_high = $2, tick_low = $3, range_type = $4
        """, date, tick_high, tick_low, range_type)


# =========================================================================
# TRADE IDEAS QUERY FUNCTIONS
# =========================================================================

async def get_active_trade_ideas(limit: int = 10) -> List[Dict[Any, Any]]:
    """
    Get active trade ideas (not dismissed/selected) ordered by score.
    Returns the top N signals for the Trade Ideas feed.
    Excludes tickers that were dismissed in the last 24 hours or have open positions.
    """
    pool = await get_postgres_client()

    # L0.1a ENFORCE (2026-07-13): legacy read surface — exclude gate-suppressed rows.
    from config.l0_routing import l0_enforce_where_clause
    _l0 = l0_enforce_where_clause()
    _l0_and = f" AND {_l0}" if _l0 else ""

    async with pool.acquire() as conn:
        # Use SELECT * to be resilient to schema changes
        # Order by created_at if score column doesn't exist
        try:
            rows = await conn.fetch(f"""
                SELECT *
                FROM signals
                WHERE user_action IS NULL
                AND ticker NOT IN (
                    SELECT DISTINCT ticker FROM signals
                    WHERE user_action = 'DISMISSED'
                    AND dismissed_at > NOW() - INTERVAL '24 hours'
                )
                AND ticker NOT IN (
                    SELECT DISTINCT ticker FROM unified_positions
                    WHERE status = 'OPEN'
                ){_l0_and}
                ORDER BY COALESCE(score, 0) DESC, created_at DESC
                LIMIT $1
            """, limit)
        except Exception as e:
            # Fallback query without score ordering if that column doesn't exist
            logger.warning(f"Score-based query failed, using fallback: {e}")
            rows = await conn.fetch(f"""
                SELECT signal_id, timestamp, strategy, ticker, asset_class,
                    direction, signal_type, entry_price, stop_loss, target_1,
                    risk_reward, timeframe, bias_level, adx, line_separation,
                    created_at
                FROM signals
                WHERE user_action IS NULL
                AND ticker NOT IN (
                    SELECT DISTINCT ticker FROM signals
                    WHERE user_action = 'DISMISSED'
                    AND dismissed_at > NOW() - INTERVAL '24 hours'
                ){_l0_and}
                ORDER BY created_at DESC
                LIMIT $1
            """, limit)
        
        # Convert to dicts and handle datetime/Decimal serialization
        return [serialize_db_row(dict(row)) for row in rows]


async def has_recent_active_signal(
    ticker: str,
    max_age_hours: int = 24,
    strategy: Optional[str] = None,
    signal_type: Optional[str] = None
) -> bool:
    """
    Check if a ticker already has a recent active signal.
    Useful for de-duplicating CTA signals within a cooldown window.
    """
    pool = await get_postgres_client()
    ticker = ticker.upper()

    conditions = ["ticker = $1", "user_action IS NULL", "timestamp > NOW() - ($2 * INTERVAL '1 hour')"]
    params = [ticker, max_age_hours]

    if strategy:
        conditions.append("strategy = $3")
        params.append(strategy)

    if signal_type:
        param_num = len(params) + 1
        conditions.append(f"signal_type = ${param_num}")
        params.append(signal_type)

    where_clause = " AND ".join(conditions)

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            f"SELECT 1 FROM signals WHERE {where_clause} LIMIT 1",
            *params
        )
        return row is not None


async def get_active_trade_ideas_paginated(
    limit: int = 10,
    offset: int = 0,
    asset_class: Optional[str] = None
) -> Dict[str, Any]:
    """
    Get active trade ideas with pagination for the Trade Ideas feed.
    """
    pool = await get_postgres_client()
    filters = ["user_action IS NULL"]
    params = []
    param_idx = 1

    if asset_class:
        filters.append(f"asset_class = ${param_idx}")
        params.append(asset_class.upper())
        param_idx += 1

    # Exclude tickers recently dismissed and those with open positions
    filters.append("""
        ticker NOT IN (
            SELECT DISTINCT ticker FROM signals
            WHERE user_action = 'DISMISSED'
            AND dismissed_at > NOW() - INTERVAL '24 hours'
        )
    """)
    filters.append("""
        ticker NOT IN (
            SELECT DISTINCT ticker FROM unified_positions
            WHERE status = 'OPEN'
        )
    """)

    # L0.1a ENFORCE (2026-07-13): legacy read surface — exclude gate-suppressed rows.
    from config.l0_routing import l0_enforce_where_clause
    _l0 = l0_enforce_where_clause()
    if _l0:
        filters.append(_l0)

    where_clause = " AND ".join(filters)

    async with pool.acquire() as conn:
        total = await conn.fetchval(
            f"SELECT COUNT(*) FROM signals WHERE {where_clause}",
            *params
        )

        params.extend([limit, offset])
        query = f"""
            SELECT *
            FROM signals
            WHERE {where_clause}
            ORDER BY created_at DESC
            LIMIT ${param_idx} OFFSET ${param_idx + 1}
        """
        rows = await conn.fetch(query, *params)

    return {
        "signals": [serialize_db_row(dict(row)) for row in rows],
        "total": total or 0,
        "limit": limit,
        "offset": offset
    }


async def get_signal_queue(limit: int = 50) -> List[Dict[Any, Any]]:
    """
    Get the full queue of active signals (for refilling top 10).
    Returns more signals than displayed to have a buffer for refills.
    """
    pool = await get_postgres_client()

    # L0.1a ENFORCE (2026-07-13): legacy read surface — exclude gate-suppressed rows.
    from config.l0_routing import l0_enforce_where_clause
    _l0 = l0_enforce_where_clause()
    _l0_and = f" AND {_l0}" if _l0 else ""

    async with pool.acquire() as conn:
        # Use SELECT * to be resilient to schema changes
        try:
            rows = await conn.fetch(f"""
                SELECT *
                FROM signals
                WHERE user_action IS NULL{_l0_and}
                ORDER BY COALESCE(score, 0) DESC, created_at DESC
                LIMIT $1
            """, limit)
        except Exception as e:
            logger.warning(f"Signal queue query failed, using fallback: {e}")
            rows = await conn.fetch(f"""
                SELECT signal_id, timestamp, strategy, ticker, asset_class,
                    direction, signal_type, entry_price, stop_loss, target_1,
                    risk_reward, timeframe, bias_level, adx, line_separation,
                    created_at
                FROM signals
                WHERE user_action IS NULL{_l0_and}
                ORDER BY created_at DESC
                LIMIT $1
            """, limit)
        
        # Convert to dicts and handle datetime/Decimal serialization
        return [serialize_db_row(dict(row)) for row in rows]


async def get_archived_signals(
    filters: Optional[Dict[str, Any]] = None,
    limit: int = 100,
    offset: int = 0
) -> Dict[str, Any]:
    """
    Get archived signals for backtesting analysis.
    
    Filters can include:
    - ticker: Filter by specific ticker
    - strategy: Filter by strategy name
    - user_action: Filter by DISMISSED, SELECTED, or all
    - trade_outcome: Filter by WIN, LOSS, BREAKEVEN
    - start_date: Filter by date range (start)
    - end_date: Filter by date range (end)
    - bias_alignment: Filter by ALIGNED or COUNTER_BIAS
    """
    pool = await get_postgres_client()
    filters = filters or {}
    
    # Build dynamic WHERE clause
    conditions = ["user_action IS NOT NULL"]  # Only archived signals
    params = []
    param_idx = 1
    
    if filters.get('ticker'):
        conditions.append(f"ticker = ${param_idx}")
        params.append(filters['ticker'].upper())
        param_idx += 1
    
    if filters.get('strategy'):
        conditions.append(f"strategy = ${param_idx}")
        params.append(filters['strategy'])
        param_idx += 1
    
    if filters.get('user_action'):
        conditions.append(f"user_action = ${param_idx}")
        params.append(filters['user_action'])
        param_idx += 1
    
    if filters.get('trade_outcome'):
        conditions.append(f"trade_outcome = ${param_idx}")
        params.append(filters['trade_outcome'])
        param_idx += 1
    
    if filters.get('bias_alignment'):
        conditions.append(f"bias_alignment = ${param_idx}")
        params.append(filters['bias_alignment'])
        param_idx += 1
    
    if filters.get('start_date'):
        conditions.append(f"created_at >= ${param_idx}")
        params.append(filters['start_date'])
        param_idx += 1
    
    if filters.get('end_date'):
        conditions.append(f"created_at <= ${param_idx}")
        params.append(filters['end_date'])
        param_idx += 1
    
    where_clause = " AND ".join(conditions)
    
    async with pool.acquire() as conn:
        # Get total count for pagination
        count_query = f"SELECT COUNT(*) FROM signals WHERE {where_clause}"
        total_count = await conn.fetchval(count_query, *params)
        
        # Get paginated results
        params.extend([limit, offset])
        query = f"""
            SELECT 
                signal_id, timestamp, strategy, ticker, asset_class,
                direction, signal_type, entry_price, stop_loss, target_1,
                target_2, risk_reward, timeframe, bias_level, adx,
                line_separation, score, bias_alignment, triggering_factors,
                bias_at_signal,
                user_action, dismissed_at, selected_at,
                actual_entry_price, actual_exit_price, actual_stop_hit,
                trade_outcome, loss_reason, notes, created_at
            FROM signals 
            WHERE {where_clause}
            ORDER BY created_at DESC
            LIMIT ${param_idx} OFFSET ${param_idx + 1}
        """
        
        rows = await conn.fetch(query, *params)
        
        return {
            "signals": [serialize_db_row(dict(row)) for row in rows],
            "total": total_count,
            "limit": limit,
            "offset": offset
        }


async def get_signal_by_id(signal_id: str) -> Optional[Dict[Any, Any]]:
    """Get a single signal by its ID"""
    pool = await get_postgres_client()
    
    async with pool.acquire() as conn:
        row = await conn.fetchrow("""
            SELECT * FROM signals WHERE signal_id = $1
        """, signal_id)
        
        return serialize_db_row(dict(row)) if row else None


async def update_signal_with_score(signal_id: str, score: float, bias_alignment: str, triggering_factors: Dict):
    """Update a signal with its calculated score and bias alignment.

    Never a SHADOW row. Shadow emissions are not scored (R-IV.421(c)), and this statement
    REPLACES triggering_factors -- where a shadow row keeps its full payload and its L0
    suppress tag. Today the L0 filter keeps shadow rows away from the legacy re-scorer, but
    L0_ENFORCE=false is the documented rollback, so the row's integrity must not depend on it.
    """
    pool = await get_postgres_client()
    
    async with pool.acquire() as conn:
        await conn.execute("""
            UPDATE signals 
            SET score = $2, bias_alignment = $3, triggering_factors = $4
            WHERE signal_id = $1
              AND COALESCE(status, 'ACTIVE') <> 'SHADOW'
        """, signal_id, score, bias_alignment, dumps_jsonb(triggering_factors))


async def update_signal_outcome(
    signal_id: str,
    actual_entry_price: Optional[float] = None,
    actual_exit_price: Optional[float] = None,
    actual_stop_hit: Optional[bool] = None,
    trade_outcome: Optional[str] = None,
    loss_reason: Optional[str] = None,
    notes: Optional[str] = None
):
    """
    Update signal with actual trade outcome for backtesting.
    Called when position is closed.
    """
    pool = await get_postgres_client()
    
    # Build dynamic UPDATE
    updates = []
    params = [signal_id]
    param_idx = 2
    
    if actual_entry_price is not None:
        updates.append(f"actual_entry_price = ${param_idx}")
        params.append(actual_entry_price)
        param_idx += 1
    
    if actual_exit_price is not None:
        updates.append(f"actual_exit_price = ${param_idx}")
        params.append(actual_exit_price)
        param_idx += 1
    
    if actual_stop_hit is not None:
        updates.append(f"actual_stop_hit = ${param_idx}")
        params.append(actual_stop_hit)
        param_idx += 1
    
    if trade_outcome is not None:
        updates.append(f"trade_outcome = ${param_idx}")
        params.append(trade_outcome)
        param_idx += 1
    
    if loss_reason is not None:
        updates.append(f"loss_reason = ${param_idx}")
        params.append(loss_reason)
        param_idx += 1
    
    if notes is not None:
        updates.append(f"notes = ${param_idx}")
        params.append(notes)
        param_idx += 1
    
    if not updates:
        return
    
    async with pool.acquire() as conn:
        query = f"UPDATE signals SET {', '.join(updates)} WHERE signal_id = $1"
        await conn.execute(query, *params)


async def get_backtest_statistics(filters: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Get aggregate statistics for backtesting analysis.
    """
    pool = await get_postgres_client()
    filters = filters or {}
    
    # Build WHERE clause
    conditions = ["user_action = 'SELECTED'"]  # Only trades that were taken
    params = []
    param_idx = 1
    
    if filters.get('ticker'):
        conditions.append(f"ticker = ${param_idx}")
        params.append(filters['ticker'].upper())
        param_idx += 1
    
    if filters.get('strategy'):
        conditions.append(f"strategy = ${param_idx}")
        params.append(filters['strategy'])
        param_idx += 1
    
    if filters.get('start_date'):
        conditions.append(f"created_at >= ${param_idx}")
        params.append(filters['start_date'])
        param_idx += 1
    
    if filters.get('end_date'):
        conditions.append(f"created_at <= ${param_idx}")
        params.append(filters['end_date'])
        param_idx += 1
    
    where_clause = " AND ".join(conditions)
    
    async with pool.acquire() as conn:
        stats = await conn.fetchrow(f"""
            SELECT 
                COUNT(*) as total_trades,
                COUNT(CASE WHEN trade_outcome = 'WIN' THEN 1 END) as wins,
                COUNT(CASE WHEN trade_outcome = 'LOSS' THEN 1 END) as losses,
                COUNT(CASE WHEN trade_outcome = 'BREAKEVEN' THEN 1 END) as breakeven,
                COUNT(CASE WHEN bias_alignment = 'ALIGNED' THEN 1 END) as aligned_trades,
                COUNT(CASE WHEN bias_alignment = 'COUNTER_BIAS' THEN 1 END) as counter_bias_trades,
                COUNT(CASE WHEN loss_reason = 'SETUP_FAILED' THEN 1 END) as setup_failures,
                COUNT(CASE WHEN loss_reason = 'EXECUTION_ERROR' THEN 1 END) as execution_errors,
                AVG(score) as avg_score
            FROM signals
            WHERE {where_clause}
        """, *params)
        
        result = dict(stats) if stats else {}
        
        # Calculate win rate
        total = result.get('total_trades', 0)
        wins = result.get('wins', 0)
        result['win_rate'] = round((wins / total * 100), 1) if total > 0 else 0
        
        # Calculate aligned win rate
        aligned_stats = await conn.fetchrow(f"""
            SELECT 
                COUNT(*) as total,
                COUNT(CASE WHEN trade_outcome = 'WIN' THEN 1 END) as wins
            FROM signals
            WHERE {where_clause} AND bias_alignment = 'ALIGNED'
        """, *params)
        
        if aligned_stats:
            aligned_total = aligned_stats['total'] or 0
            aligned_wins = aligned_stats['wins'] or 0
            result['aligned_win_rate'] = round((aligned_wins / aligned_total * 100), 1) if aligned_total > 0 else 0
        
        return result


async def close_position_in_db(
    position_id: int,
    exit_price: float,
    exit_time: datetime,
    realized_pnl: float,
    trade_outcome: str,
    quantity_closed: Optional[float] = None,
    bias_at_close: Optional[Dict[str, Any]] = None,
    loss_reason: Optional[str] = None,
    notes: Optional[str] = None
) -> Optional[Dict[Any, Any]]:
    """
    Close a position in the database and log the outcome.
    Returns the closed position data.
    """
    pool = await get_postgres_client()
    
    async with pool.acquire() as conn:
        # Update position
        row = await conn.fetchrow("""
            UPDATE positions 
            SET 
                exit_price = $2,
                exit_time = $3,
                realized_pnl = $4,
                status = 'CLOSED',
                actual_exit_price = $2,
                trade_outcome = $5,
                loss_reason = $6,
                notes = $7,
                quantity_closed = COALESCE($8, quantity_closed),
                bias_at_close = $9
            WHERE id = $1
            RETURNING *
        """,
            position_id,
            exit_price,
            exit_time,
            realized_pnl,
            trade_outcome,
            loss_reason,
            notes,
            quantity_closed,
            dumps_jsonb(bias_at_close) if bias_at_close is not None else None
        )
        
        if row:
            # Also update the linked signal
            signal_id = row['signal_id']
            await conn.execute("""
                UPDATE signals
                SET 
                    actual_exit_price = $2,
                    trade_outcome = $3,
                    loss_reason = $4,
                    notes = $5
                WHERE signal_id = $1
            """, signal_id, exit_price, trade_outcome, loss_reason, notes)
        
        return serialize_db_row(dict(row)) if row else None


async def update_position_quantity(position_id: int, remaining_qty: float, quantity_closed: float) -> None:
    """Update open position quantity after a partial close."""
    pool = await get_postgres_client()
    async with pool.acquire() as conn:
        await conn.execute("""
            UPDATE positions
            SET quantity = $2,
                quantity_closed = COALESCE(quantity_closed, 0) + $3
            WHERE id = $1
        """, position_id, remaining_qty, quantity_closed)


async def delete_open_position(position_id: int, signal_id: Optional[str] = None) -> int:
    """Delete an open position without archiving (manual cleanup)."""
    pool = await get_postgres_client()
    deleted = 0

    async with pool.acquire() as conn:
        result = await conn.execute(
            "DELETE FROM positions WHERE id = $1",
            position_id
        )
        if result:
            deleted = int(result.split()[-1]) if result.split()[-1].isdigit() else 0

        if deleted == 0 and signal_id:
            result = await conn.execute(
                "DELETE FROM positions WHERE signal_id = $1 AND status = 'OPEN'",
                signal_id
            )
            deleted = int(result.split()[-1]) if result.split()[-1].isdigit() else 0

    return deleted


async def get_position_by_id(position_id: int) -> Optional[Dict[Any, Any]]:
    """Get a single position by ID"""
    pool = await get_postgres_client()

    async with pool.acquire() as conn:
        row = await conn.fetchrow("""
            SELECT * FROM positions WHERE id = $1
        """, position_id)

        return serialize_db_row(dict(row)) if row else None


# =========================================================================
# OPTIONS POSITION LOGGING
# =========================================================================

async def log_options_position(position: Dict[Any, Any]):
    """Log a new options position to the database"""
    pool = await get_postgres_client()

    async with pool.acquire() as conn:
        # Check if options_positions table exists, create if not
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS options_positions (
                id SERIAL PRIMARY KEY,
                position_id VARCHAR(100) UNIQUE NOT NULL,
                underlying VARCHAR(20) NOT NULL,
                strategy_type VARCHAR(50) NOT NULL,
                direction VARCHAR(20),
                legs JSONB,
                entry_date DATE,
                net_premium DECIMAL(12,2),
                max_profit DECIMAL(12,2),
                max_loss DECIMAL(12,2),
                breakeven JSONB,
                notes TEXT,
                thesis TEXT,
                status VARCHAR(20) DEFAULT 'OPEN',
                exit_premium DECIMAL(12,2),
                exit_date DATE,
                exit_notes TEXT,
                outcome VARCHAR(30),
                realized_pnl DECIMAL(12,2),
                created_at TIMESTAMP DEFAULT NOW(),
                updated_at TIMESTAMP,
                closed_at TIMESTAMP
            )
        """)

        # Catalyst events table — Hermes Flash velocity breach detection
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS catalyst_events (
                id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
                event_type TEXT NOT NULL DEFAULT 'velocity_breach',
                tier INTEGER NOT NULL DEFAULT 1 CHECK (tier BETWEEN 1 AND 3),
                trigger_ticker TEXT NOT NULL,
                trigger_move_pct NUMERIC(6,2),
                trigger_timeframe TEXT DEFAULT '30min',
                correlated_tickers JSONB DEFAULT '[]'::jsonb,
                headline_summary TEXT,
                catalyst_category TEXT,
                pivot_analysis TEXT,
                sector_velocity JSONB DEFAULT '{}'::jsonb,
                trip_wire_status JSONB DEFAULT '{}'::jsonb,
                dismissed BOOLEAN DEFAULT FALSE,
                dismissed_at TIMESTAMPTZ,
                created_at TIMESTAMPTZ DEFAULT NOW(),
                updated_at TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_catalyst_events_created ON catalyst_events (created_at DESC)")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_catalyst_events_tier ON catalyst_events (tier)")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_catalyst_events_dismissed ON catalyst_events (dismissed)")

        # Committee recommendations table — stores VPS committee review output
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS committee_recommendations (
                id SERIAL PRIMARY KEY,
                signal_id VARCHAR(100) UNIQUE NOT NULL,
                ticker VARCHAR(20) NOT NULL,
                action VARCHAR(20),
                conviction VARCHAR(20),
                synthesis TEXT,
                invalidation TEXT,
                structure TEXT,
                levels TEXT,
                size TEXT,
                raw_json JSONB,
                timestamp TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_committee_recs_ticker ON committee_recommendations(ticker)")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_committee_recs_timestamp ON committee_recommendations(timestamp DESC)")

        # Source score comparison table — parallel scoring for Great Consolidation
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS source_score_comparisons (
                id SERIAL PRIMARY KEY,
                factor_id TEXT NOT NULL,
                old_source TEXT NOT NULL,
                old_score NUMERIC(8,4),
                new_source TEXT NOT NULL,
                new_score NUMERIC(8,4),
                directional_agreement BOOLEAN,
                magnitude_diff NUMERIC(8,4),
                old_detail TEXT,
                new_detail TEXT,
                created_at TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_source_comparisons_factor ON source_score_comparisons(factor_id, created_at DESC)")

        # Pythia Market Profile events table
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS pythia_events (
                id SERIAL PRIMARY KEY,
                ticker TEXT NOT NULL,
                alert_type TEXT NOT NULL DEFAULT 'unknown',
                price NUMERIC(12,2),
                direction TEXT,
                vah NUMERIC(12,2),
                val NUMERIC(12,2),
                poc NUMERIC(12,2),
                raw_payload JSONB,
                created_at TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_pythia_events_ticker ON pythia_events (ticker, created_at DESC)")

        # System config table — key-value store for runtime configuration
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS system_config (
                key TEXT PRIMARY KEY,
                value JSONB NOT NULL,
                created_at TIMESTAMPTZ DEFAULT NOW(),
                updated_at TIMESTAMPTZ DEFAULT NOW()
            )
        """)

        # Seed hermes_watchlist config if not present
        await conn.execute("""
            INSERT INTO system_config (key, value) VALUES (
                'hermes_watchlist',
                $1::jsonb
            ) ON CONFLICT (key) DO NOTHING
        """, dumps_jsonb({
            "tickers": {
                "SPY":  {"threshold_pct": 1.0, "timeframe_min": 30, "category": "broad_market"},
                "QQQ":  {"threshold_pct": 1.0, "timeframe_min": 30, "category": "tech"},
                "SMH":  {"threshold_pct": 1.5, "timeframe_min": 30, "category": "semis"},
                "XLF":  {"threshold_pct": 1.0, "timeframe_min": 30, "category": "financials"},
                "HYG":  {"threshold_pct": 0.5, "timeframe_min": 30, "category": "credit"},
                "IYR":  {"threshold_pct": 1.0, "timeframe_min": 30, "category": "real_estate"},
                "TLT":  {"threshold_pct": 1.0, "timeframe_min": 30, "category": "bonds"},
                "USO":  {"threshold_pct": 2.0, "timeframe_min": 30, "category": "oil"},
                "GLD":  {"threshold_pct": 1.0, "timeframe_min": 30, "category": "safe_haven"},
                "IBIT": {"threshold_pct": 2.0, "timeframe_min": 30, "category": "crypto"},
            },
            "correlation_groups": {
                "credit_event":  ["XLF", "HYG", "IYR"],
                "risk_off":      ["SPY", "QQQ", "SMH"],
                "deescalation":  ["USO", "GLD", "TLT"],
                "full_reversal": ["SPY", "QQQ", "SMH", "XLF", "HYG"],
            },
            "correlation_window_minutes": 5,
            "correlation_min_tickers": 2,
            "vps_trigger_url": "http://188.245.250.2:8000/api/hermes/trigger",
            # R-IV.498(a)1: no `vps_api_key` here. This seed put the live credential into
            # system_config, so the leak had a THIRD home besides git history and Railway
            # (found in the DB at rotation time, length 43, equal to the live value). A
            # credential does not belong in a config row; secrets stay in the environment.
            "cooldown_minutes": 15,
        }))

        # R-IV.839(b): the signal-persistence failure ledger. Created here as well as lazily in
        # persist_failures.ensure_table() so /health can report an honest zero on a fresh
        # database rather than an error -- and so the first thing that ever writes to it is not
        # also the first thing that has to create it, on an error path.
        from database.persist_failures import DDL as _PF_DDL
        from database.persist_failures import DDL_INDEX as _PF_IDX
        await conn.execute(_PF_DDL)
        await conn.execute(_PF_IDX)

        # Hydra squeeze scores table
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS squeeze_scores (
                id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
                ticker TEXT NOT NULL,
                short_pct_float NUMERIC(8,2) DEFAULT 0,
                days_to_cover NUMERIC(8,2) DEFAULT 0,
                shares_short BIGINT DEFAULT 0,
                short_trend TEXT DEFAULT 'stable',
                price_vs_short_entry_pct NUMERIC(8,2) DEFAULT 0,
                uw_call_flow_score NUMERIC(8,2) DEFAULT 0,
                uw_put_call_ratio NUMERIC(8,2) DEFAULT 0,
                sector TEXT,
                sector_velocity NUMERIC(8,2) DEFAULT 0,
                composite_score NUMERIC(8,2) DEFAULT 0,
                squeeze_tier TEXT DEFAULT 'low',
                nick_has_position BOOLEAN DEFAULT FALSE,
                nick_position_direction TEXT,
                nick_position_id TEXT,
                data_source TEXT DEFAULT 'yfinance',
                created_at TIMESTAMPTZ DEFAULT NOW(),
                updated_at TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        await conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_squeeze_scores_ticker ON squeeze_scores (ticker)")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_squeeze_scores_composite ON squeeze_scores (composite_score DESC)")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_squeeze_scores_exposure ON squeeze_scores (nick_has_position) WHERE nick_has_position = TRUE")

        # Trade watchlist table
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS trade_watchlist (
                id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
                ticker TEXT NOT NULL,
                direction TEXT NOT NULL CHECK (direction IN ('LONG', 'SHORT')),
                entry_target NUMERIC(10,2),
                current_price NUMERIC(10,2),
                distance_to_target_pct NUMERIC(6,2),
                thesis_note TEXT,
                committee_grade TEXT CHECK (committee_grade IN ('A', 'A-', 'B+', 'B', 'B-', 'C', NULL)),
                source TEXT DEFAULT 'MANUAL' CHECK (source IN ('MANUAL', 'UW_FLOW', 'SCANNER', 'COMMITTEE')),
                bucket TEXT CHECK (bucket IN ('THESIS', 'TACTICAL', NULL)),
                next_earnings_date DATE,
                earnings_timing TEXT CHECK (earnings_timing IN ('BMO', 'AMC', 'TNS', NULL)),
                alert_fired BOOLEAN DEFAULT FALSE,
                alert_fired_at TIMESTAMPTZ,
                is_active BOOLEAN DEFAULT TRUE,
                added_at TIMESTAMPTZ DEFAULT NOW(),
                updated_at TIMESTAMPTZ DEFAULT NOW(),
                CONSTRAINT uq_watchlist_ticker UNIQUE (ticker)
            )
        """)
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_watchlist_active ON trade_watchlist (is_active) WHERE is_active = TRUE")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_watchlist_direction ON trade_watchlist (direction)")

        # ── Chronos: earnings_calendar ──
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS earnings_calendar (
                id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
                ticker TEXT NOT NULL,
                company_name TEXT,
                report_date DATE NOT NULL,
                fiscal_period TEXT,
                fiscal_year INTEGER,
                timing TEXT CHECK (timing IN ('BMO', 'AMC', 'TNS', NULL)),
                eps_estimate NUMERIC(10,4),
                eps_actual NUMERIC(10,4),
                revenue_estimate BIGINT,
                revenue_actual BIGINT,
                market_cap BIGINT,
                in_position_book BOOLEAN DEFAULT FALSE,
                in_watchlist BOOLEAN DEFAULT FALSE,
                position_overlap_details JSONB,
                last_updated TIMESTAMPTZ DEFAULT NOW(),
                CONSTRAINT uq_earnings_ticker_date UNIQUE (ticker, report_date)
            )
        """)
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_earnings_date ON earnings_calendar (report_date)")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_earnings_book ON earnings_calendar (in_position_book) WHERE in_position_book = TRUE")

        await conn.execute("""
            INSERT INTO options_positions (
                position_id, underlying, strategy_type, direction, legs,
                entry_date, net_premium, max_profit, max_loss, breakeven,
                notes, thesis, status, created_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
        """,
            position['position_id'],
            position['underlying'],
            position['strategy_type'],
            position.get('direction'),
            dumps_jsonb(position.get('legs', [])),
            position.get('entry_date'),
            position.get('net_premium'),
            position.get('max_profit'),
            position.get('max_loss'),
            dumps_jsonb(position.get('breakeven', [])),
            position.get('notes'),
            position.get('thesis'),
            position.get('status', 'OPEN'),
            datetime.now()
        )

        logger.info(f"Logged options position {position['position_id']} to database")


async def link_options_position_to_signal(
    position_id: str,
    signal_id: str,
    bias_at_open: Optional[Dict] = None,
    signal_data: Optional[Dict] = None
):
    """
    Link an options position back to its originating signal for backtesting.
    Adds signal_id, bias_at_open, and signal context to the options_positions record.
    """
    pool = await get_postgres_client()

    async with pool.acquire() as conn:
        # Add columns if they don't exist yet
        await conn.execute("""
            ALTER TABLE options_positions
            ADD COLUMN IF NOT EXISTS signal_id VARCHAR(255),
            ADD COLUMN IF NOT EXISTS bias_at_open JSONB,
            ADD COLUMN IF NOT EXISTS signal_score DECIMAL(6,2),
            ADD COLUMN IF NOT EXISTS signal_entry_price DECIMAL(10,2)
        """)

        await conn.execute("""
            UPDATE options_positions SET
                signal_id = $2,
                bias_at_open = $3,
                signal_score = $4,
                signal_entry_price = $5
            WHERE position_id = $1
        """,
            position_id,
            signal_id,
            dumps_jsonb(bias_at_open) if bias_at_open else None,
            signal_data.get('score') if signal_data else None,
            signal_data.get('entry_price') if signal_data else None
        )

        logger.info(f"Linked options position {position_id} to signal {signal_id}")


async def update_options_position_outcome(position_id: str, position: Dict[Any, Any]):
    """Update options position with close details"""
    pool = await get_postgres_client()

    async with pool.acquire() as conn:
        await conn.execute("""
            UPDATE options_positions SET
                status = $2,
                exit_premium = $3,
                exit_date = $4,
                exit_notes = $5,
                outcome = $6,
                realized_pnl = $7,
                updated_at = NOW(),
                closed_at = NOW()
            WHERE position_id = $1
        """,
            position_id,
            position.get('status'),
            position.get('exit_premium'),
            position.get('exit_date'),
            position.get('exit_notes'),
            position.get('outcome'),
            position.get('realized_pnl')
        )


async def get_open_options_positions() -> List[Dict[Any, Any]]:
    """Get all open options positions from database"""
    pool = await get_postgres_client()

    async with pool.acquire() as conn:
        # Check if table exists first
        table_exists = await conn.fetchval("""
            SELECT EXISTS (
                SELECT FROM information_schema.tables
                WHERE table_name = 'options_positions'
            )
        """)

        if not table_exists:
            return []

        rows = await conn.fetch("""
            SELECT * FROM options_positions
            WHERE status = 'OPEN'
            ORDER BY entry_date DESC
        """)

        positions = []
        for row in rows:
            pos = dict(row)
            # Parse JSON fields
            if pos.get('legs'):
                pos['legs'] = json.loads(pos['legs']) if isinstance(pos['legs'], str) else pos['legs']
            if pos.get('breakeven'):
                pos['breakeven'] = json.loads(pos['breakeven']) if isinstance(pos['breakeven'], str) else pos['breakeven']
            positions.append(serialize_db_row(pos))

        return positions


async def get_options_archive(
    underlying: Optional[str] = None,
    strategy_type: Optional[str] = None,
    outcome: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    limit: int = 100
) -> List[Dict[Any, Any]]:
    """Get archived (closed) options positions for backtesting analysis"""
    pool = await get_postgres_client()

    # Check if table exists first
    async with pool.acquire() as conn:
        table_exists = await conn.fetchval("""
            SELECT EXISTS (
                SELECT FROM information_schema.tables
                WHERE table_name = 'options_positions'
            )
        """)

        if not table_exists:
            return []

    query = "SELECT * FROM options_positions WHERE status != 'OPEN'"
    params = []
    param_count = 0

    if underlying:
        param_count += 1
        query += f" AND underlying = ${param_count}"
        params.append(underlying.upper())

    if strategy_type:
        param_count += 1
        query += f" AND strategy_type = ${param_count}"
        params.append(strategy_type)

    if outcome:
        param_count += 1
        query += f" AND outcome = ${param_count}"
        params.append(outcome)

    if start_date:
        param_count += 1
        query += f" AND entry_date >= ${param_count}"
        params.append(start_date)

    if end_date:
        param_count += 1
        query += f" AND entry_date <= ${param_count}"
        params.append(end_date)

    query += f" ORDER BY closed_at DESC LIMIT {limit}"

    async with pool.acquire() as conn:
        rows = await conn.fetch(query, *params)
        return [serialize_db_row(dict(row)) for row in rows]


# =========================================================================
# Pending Trades (Phase 4E)
# =========================================================================

async def create_pending_trade(signal_id: str, trade_type: str, params: dict) -> int:
    """Create a pending trade and return its ID."""
    pool = await get_postgres_client()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO pending_trades
            (signal_id, trade_type, planned_entry, planned_stop, planned_target,
             planned_quantity, options_structure, options_legs, options_net_premium,
             options_max_loss, options_expiry, notes, expires_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, NOW() + INTERVAL '5 days')
            RETURNING id
            """,
            signal_id,
            trade_type,
            params.get("planned_entry"),
            params.get("planned_stop"),
            params.get("planned_target"),
            params.get("planned_quantity"),
            params.get("options_structure"),
            dumps_jsonb(params.get("options_legs")) if params.get("options_legs") else None,
            params.get("options_net_premium"),
            params.get("options_max_loss"),
            params.get("options_expiry"),
            params.get("notes"),
        )
        return row["id"]


async def get_pending_trades(status: str = "PENDING") -> list:
    """Get pending trades by status."""
    pool = await get_postgres_client()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT * FROM pending_trades WHERE status = $1 ORDER BY created_at DESC",
            status,
        )
        return [serialize_db_row(dict(row)) for row in rows]


async def fill_pending_trade(pending_id: int, position_id: int) -> None:
    """Mark a pending trade as filled with the resulting position ID."""
    pool = await get_postgres_client()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE pending_trades SET status = 'FILLED', filled_at = NOW(), position_id = $2 WHERE id = $1",
            pending_id,
            position_id,
        )


async def expire_pending_trades() -> int:
    """Expire pending trades past their expiry window. Returns count expired."""
    pool = await get_postgres_client()
    async with pool.acquire() as conn:
        result = await conn.execute("""
            UPDATE pending_trades
            SET status = 'EXPIRED', expired_at = NOW()
            WHERE status = 'PENDING'
            AND expires_at IS NOT NULL
            AND expires_at < NOW()
        """)
        count = 0
        if result:
            parts = result.split()
            if len(parts) >= 2 and parts[-1].isdigit():
                count = int(parts[-1])
        return count
