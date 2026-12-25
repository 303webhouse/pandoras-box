"""
Pandora's Box - Main FastAPI Application
High-performance trading signal processor with sub-100ms latency
"""

from fastapi import Depends, FastAPI, WebSocket, WebSocketDisconnect, HTTPException
from utils.pivot_auth import require_api_key
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, Response
from contextlib import asynccontextmanager
import asyncio
from typing import Set
import logging
import os
import sys

# Import our modules (will create these next)
from database.redis_client import get_redis_client

# T1 (R-IV.287(3)): the grader call is bounded. DERIVED, not chosen -- the measured
# pass is ~20s, the >=10x floor is 200s, and 300s is 15x for a slow bar-fetch day.
# The multiple carries the uncertainty a single sample cannot: there is no p99 here.
TRITON_GRADER_TIMEOUT_S = 300
TRITON_GRADER_TIMEOUTS = {"count": 0, "last_session": None}
from database.postgres_client import get_postgres_client
from websocket.broadcaster import manager

# Configure logging
logging.basicConfig(level=logging.INFO, stream=sys.stdout)
logger = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)

# WebSocket connection manager (imported from broadcaster.py for shared instance)

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown events"""
    # Startup
    logger.info("🚀 Pandora's Box backend starting...")
    
    # Initialize database connections
    redis_client = await get_redis_client()
    postgres_client = await get_postgres_client()
    
    # Initialize/update database schema (adds new columns if they don't exist)
    try:
        from database.postgres_client import init_database
        await init_database()
    except Exception as e:
        logger.warning(f"⚠️ Could not initialize database schema: {e}")

    # Regime v1 seed (R-IV.1195(b)): "Report the seed count actually executed at deploy."
    #
    # THE EMPTY-TABLE GUARD IS LOAD-BEARING. A startup seed with no guard is
    # DEF-SEED-RESURRECTION: init_database()'s account_balances seed re-created rows that had
    # been deliberately deleted, on every single deploy. This one writes only when the table
    # holds nothing, so a re-deploy is a no-op and a row removed on purpose stays removed.
    #
    # It runs here rather than waiting for the nightly because the nightly only fires on
    # weekdays at 21:30 ET: seeded at the nightly alone, a Friday deploy would leave the card
    # saying "cannot confirm" until Monday night. Never raises -- a failed seed leaves the card
    # unavailable with a reason, which is the correct state, not a reason to fail startup.
    # SCHEDULED, NOT AWAITED (R-IV.1203(b)). Since the seed backfills the designated series
    # first, it makes three throttled Polygon calls and sleeps between them -- so awaiting it
    # here would hold the lifespan open for half a minute before the app starts serving, and
    # Railway's health check would be waiting on a vendor. The task owns its own connection and
    # swallows its own failures, so a seed that cannot run leaves the card unavailable with a
    # reason, which is the correct state and not a reason to fail startup.
    async def _regime_seed_task():
        try:
            from database.postgres_client import get_postgres_client as _gpc
            from jobs.regime_job import (record_interim_families, record_known_gap, run_seed)
            _pool = await _gpc()
            async with _pool.acquire() as _conn:
                # COUNTS THE CURRENT SEED ONLY. R-IV.1203(b)2 keeps the 321 stable_daily_bars
                # rows, marked superseded -- so an unfiltered COUNT(*) reads them as "the seed
                # has run" and the new Polygon seed never happens. The marker has to be
                # honoured by the guard that decides whether to seed, not only by the reads.
                # R-IV.1260(c): THE GUARD IS NOW VERSION-AWARE. It counted any
                # non-superseded row, so with v1's 302 rows present the v2 seed would have
                # been skipped and the card would have kept reading v1 while claiming v2 --
                # the same shape as the bug this ruling is fixing. A version bump has to be
                # able to seed itself.
                from models.regime_classifier import RULES_VERSION as _RV
                from jobs.regime_job import supersede_other_versions as _sup

                # R-IV.1354(b)1: THE version_live MARKER, BEFORE ANY BRANCH BELOW.
                #
                # It records WHEN this rules version went live, which is what the report
                # card scopes on -- so it must be written on every path, not only on the
                # cutover one. A version that seeded, a version that inherited and a version
                # that found rows already present all went live at the same moment, and the
                # card has no business caring which branch ran.
                #
                # IDEMPOTENT PER VERSION, so this costs one guarded INSERT per boot and
                # writes nothing after the first. The instant for v2.1 is the STATED fact
                # from R-IV.1354(b)1 and is never re-derived from /health; a FUTURE version
                # records this process's own start time, because its first boot IS the
                # moment it went live.
                try:
                    from build_identity import PROCESS_STARTED_AT as _PSA
                    from jobs.regime_job import ensure_version_live as _evl
                    _vl = await _evl(_conn, _RV, _PSA.isoformat())
                    logger.info("📌 Regime %s version_live marker: %s", _RV, _vl)
                except Exception as _vle:                       # noqa: BLE001
                    # A missing marker makes the report card say so and show nothing; it must
                    # not take startup down with it.
                    logger.error("⚠ Regime %s version_live marker failed: %s", _RV,
                                 type(_vle).__name__)

                _have = await _conn.fetchval(
                    "SELECT COUNT(*) FROM regime_snapshots "
                    " WHERE superseded = FALSE AND rules_version = $1", _RV)
                # R-IV.1303(c): A CUTOVER IS NOT A FIRST BOOT, and this block could not tell
                # them apart. With `RULES_VERSION` flipped to v2.1 and no v2.1 rows yet,
                # `_have` is 0, so the old code would have (1) marked ALL 304 CURRENT v2 ROWS
                # SUPERSEDED and (2) run `run_seed`, which is an unconditional backfill of
                # every classifiable session -- a full REPLAY of the era that registration
                # section 1 / R-IV.1277(b) item 7 forbids outright: "no replay or re-seed of
                # any era", and "if the job cannot start without a seeded history, STOP and
                # ask SPINE. Do not backfill."
                #
                # The gate I built for this lives in `run_nightly`, which is the wrong place on
                # its own: the startup task runs FIRST, on the deploy that carries the flip, and
                # would have re-seeded before any nightly ran. The cutover commit is unsafe to
                # deploy without this, which is why it is in the same commit as the flip.
                #
                # THE RULE: a version with a DECLARED PREDECESSOR is a cutover and never seeds.
                # One with none keeps the old first-boot behaviour exactly, so v1 and v2 on a
                # fresh database are untouched by this.
                from jobs.regime_job import CUTOVER_PREDECESSOR as _PRED

                if _have:
                    logger.info("✅ Regime %s: %s current snapshot(s) stored, seed skipped",
                                _RV, _have)
                elif _RV in _PRED:
                    from jobs.regime_job import cutover_state as _cut

                    _cs = await _cut(_conn, _RV)
                    if _cs.get("inherited"):
                        # VERIFIED, NOT COPIED, and nothing is written here. The first v2.1 row
                        # is the nightly's. The old generation is NOT superseded yet either:
                        # until a v2.1 row exists, superseding v2 would leave every
                        # `superseded = FALSE` read with nothing to return and the card blank.
                        logger.info(
                            "📌 Regime %s CUTOVER from %s verified at %s "
                            "(shown=%s held=%s pending=%s closes=%s) — no seed, no replay",
                            _RV, _cs.get("from_version"), _cs.get("anchor"),
                            (_cs.get("stored") or {}).get("shown_regime"),
                            (_cs.get("stored") or {}).get("held_sessions"),
                            (_cs.get("stored") or {}).get("pending"),
                            (_cs.get("stored") or {}).get("pending_closes"))
                    else:
                        # REFUSES rather than seeding. A disputed or unavailable predecessor
                        # state is exactly the case the ruling says to stop on.
                        logger.error(
                            "⛔ Regime %s CUTOVER BLOCKED — no seed run, asking SPINE: %s",
                            _RV, _cs.get("reason"))
                else:
                    # No declared predecessor: a genuine first boot for this version. Old
                    # generations are marked superseded BEFORE the new rows land, so no read
                    # ever sees two generations at once.
                    _s = await _sup(_conn, _RV)
                    logger.info("📌 Regime %s: superseded other versions %s", _RV, _s)
                    _out = await run_seed(_conn)
                    logger.info("✅ Regime %s seeded %s session(s) of %s classifiable (%s)",
                                _RV, _out.get("written"), _out.get("sessions"),
                                _out.get("reason"))
                # R-IV.1198(c) and (e): put the flip-rate gap and the INTERIM family status on
                # the record, not only in a ruling. Both are idempotent on their action, so a
                # redeploy does not bury the finding under its own restatements.
                _gap = await record_known_gap(_conn)
                if _gap:
                    logger.info("📌 Regime v1 KNOWN GAP recorded: %s", _gap)
                _int = await record_interim_families(_conn)
                if _int:
                    logger.info("📌 Regime v1 families recorded INTERIM (R-IV.1198(e))")
        except Exception as e:
            logger.warning(f"⚠️ Regime v1 seed skipped: {type(e).__name__}: {e}")

    asyncio.ensure_future(_regime_seed_task())

    # Initialize watchlist config table
    try:
        from api.watchlist import init_watchlist_table
        await init_watchlist_table()
        logger.info("✅ Watchlist table ready")
    except Exception as e:
        logger.warning(f"⚠️ Could not initialize watchlist table: {e}")

    # Initialize trade watchlist table
    try:
        from api.trade_watchlist import init_trade_watchlist_table
        await init_trade_watchlist_table()
        logger.info("✅ Trade watchlist table ready")
    except Exception as e:
        logger.warning(f"⚠️ Could not initialize trade watchlist table: {e}")

    # Initialize earnings calendar table
    try:
        from api.chronos import init_chronos_table
        await init_chronos_table()
        # R-IV.1461(f)2: additive only -- the market's own numbers as UW sends them, and UW's
        # S&P 500 flag (the Event Strip's stand-in for SPY weight, with market cap). At boot,
        # in this file, so a first-boot database has every column a reader selects (R-IV.1052).
        from database.postgres_client import get_postgres_client as _gpc
        _pool = await _gpc()
        async with _pool.acquire() as _conn:
            await _conn.execute("ALTER TABLE earnings_calendar ADD COLUMN IF NOT EXISTS expected_move NUMERIC")
            await _conn.execute("ALTER TABLE earnings_calendar ADD COLUMN IF NOT EXISTS expected_move_perc NUMERIC")
            await _conn.execute("ALTER TABLE earnings_calendar ADD COLUMN IF NOT EXISTS reaction NUMERIC")
            await _conn.execute("ALTER TABLE earnings_calendar ADD COLUMN IF NOT EXISTS is_sp500 BOOLEAN")
        logger.info("✅ Chronos earnings table ready")
    except Exception as e:
        logger.warning(f"⚠️ Could not initialize Chronos table: {e}")

    # Add confirmations column to lightning_cards if missing
    try:
        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            await conn.execute("ALTER TABLE lightning_cards ADD COLUMN IF NOT EXISTS confirmations JSONB DEFAULT '[]'")
            # R-IV.1024(c): migrations belong at STARTUP, not in a writer's hot path. Putting
            # this ALTER only in the PYTHIA webhook's INSERT meant the column was created just
            # when an event was ACCEPTED -- and with v2.6 rejecting every alert, nothing was.
            # The read path no longer needs it, but a migration that depends on traffic is
            # wrong whatever reads it.
            await conn.execute("ALTER TABLE pythia_events ADD COLUMN IF NOT EXISTS script_version TEXT")
            # R-IV.1037(c)2: the rejections table, created at STARTUP.
            #
            # SECOND INSTANCE OF THE SAME FAULT IN ONE SESSION. I created it inside the
            # rejection handler, so `feed_health` -- a READ -- depended on a table only a
            # WRITER creates, and it returned `unknown` until the next 401 happened to arrive.
            # That is precisely the dependency that took hub_get_market_profile down earlier
            # today with `column "script_version" does not exist`. A read must never wait on a
            # writer having run, and the fix is the same: migrate at startup.
            # R-IV.1052(b): the B2 mark trio and the cut flag. Added by jobs/b2_cut_alert_job
            # at its own first run, and SELECTed by api/b2_cut_status -- a read depending on a
            # writer, the fourth instance of that fault found in this session, this time by
            # the guard rather than by an outage.
            # R-IV.1052(e)(c)4: leverage_factor. NULLABLE NUMERIC, and this lane does not
            # write a single value -- POSITIONS owns the figures (TSLQ -2, SRTY -3, SOXS -3).
            # Negative means inverse. A NULL is therefore "not recorded", NOT "1x unlevered",
            # and the payload says which, because reading an unrecorded -3x row as 1x
            # understates its risk threefold.
            await conn.execute(
                "ALTER TABLE unified_positions"
                "  ADD COLUMN IF NOT EXISTS leverage_factor NUMERIC")
            await conn.execute(
                "ALTER TABLE unified_positions"
                "  ADD COLUMN IF NOT EXISTS mark NUMERIC,"
                "  ADD COLUMN IF NOT EXISTS mark_as_of TIMESTAMPTZ,"
                "  ADD COLUMN IF NOT EXISTS mark_integrity TEXT,"
                "  ADD COLUMN IF NOT EXISTS mark_integrity_reason TEXT,"
                "  ADD COLUMN IF NOT EXISTS b2_cut_alerted_at TIMESTAMPTZ")
            # R-IV.1043(e) + R-IV.1048(c): THE MIGRATION. One statement, five columns, all
            # nullable, none written by this lane.
            #   sleeve_reason         the third axis's basis. models/position_taxonomy.py said
            #                         a sleeve reason would be "a field with nothing to put in
            #                         it"; R-IV.1041(e) overrules that, so the comment there is
            #                         corrected in the same change rather than left to
            #                         contradict the schema.
            #   orientation_at_entry  +1 / -1, SMALLINT. R-IV.1043(f): the B2 cut reads THIS
            #                         when recorded, and a stock row is evaluated ONLY with it
            #                         recorded -- the debit whitelist stays the fallback for
            #                         options rows.
            #   x4_result             X4's outcome, as text.
            #   cut_due               a DATE, because cut_session() returns a date.
            #   cut_status            text, from b2_cut_alert's verdict set.
            # R-IV.1059(c): the UW spend ledger's table, migrated AT STARTUP because
            # `GET /api/uw/spend` now READS it. Until this route existed the table had only a
            # writer, which created it on first spend; a read path cannot depend on that.
            #
            # CAUGHT BY MY OWN GUARD, not by an outage: R-IV.1052(b)'s first-boot test failed
            # with "a READ path queries a table the startup migrations do not create" the
            # moment the route landed. The DDL is the ledger's own constant, so there is still
            # exactly one author of this schema.
            try:
                from integrations.uw_spend_ledger import DDL as _UW_SPEND_DDL
                from integrations.uw_spend_ledger import DDL_INDEX as _UW_SPEND_IDX
                await conn.execute(_UW_SPEND_DDL)
                await conn.execute(_UW_SPEND_IDX)
            except Exception as _uw_ddl_err:
                logger.warning("uw_caller_spend_daily migration failed: %s", _uw_ddl_err)
            await conn.execute(
                "ALTER TABLE unified_positions"
                "  ADD COLUMN IF NOT EXISTS sleeve_reason TEXT,"
                "  ADD COLUMN IF NOT EXISTS orientation_at_entry SMALLINT,"
                "  ADD COLUMN IF NOT EXISTS x4_result TEXT,"
                "  ADD COLUMN IF NOT EXISTS cut_due DATE,"
                "  ADD COLUMN IF NOT EXISTS cut_status TEXT")
            # R-IV.1260(d): position_lot_closures.trade_date. NULLABLE, because the broker
            # action date is not known for every historical closure and a NULL that says "not
            # recorded" is the honest state -- a default of created_at would bake the very
            # confusion this column exists to remove.
            #
            # WHY IT IS NEEDED: Abacus windows realized P&L on `created_at`, the row's WRITE
            # time. The R-IV.760(c) backfill wrote old closures recently, so "since 2026-09-01"
            # reported +3,535.22 where the trades that actually closed in that window sum to
            # about -30. A write timestamp is not a trade date, and for a backfilled ledger it
            # is not even close.
            await conn.execute(
                "ALTER TABLE position_lot_closures "
                "  ADD COLUMN IF NOT EXISTS trade_date DATE")
            # ── R-IV.1272(b): THE DECAY, AND WHY A CODE FIX COULD NOT HAVE STOPPED IT ──────
            #
            # Closures 1971 and 1972 were written 2026-10-21 12:22:44Z (06:22 MT) with
            # trade_date NULL, on a production carrying 863fae8d's writer. Their disposal lot
            # 3947 has fill_time 2026-10-19T06:00:00Z -- Mountain midnight on a Monday -- so
            # the app's derivation would have produced 2026-10-19. It did not run, because
            # THE WRITER IS NOT IN THIS REPO: `source` MANUAL, `provenance` UNKNOWN, no
            # broker_ref, two closures sharing one disposal lot, on POS_IWM_20261016_R1268.
            # A lane's own script wrote them directly.
            #
            # There are exactly three `INSERT INTO position_lot_closures` statements in the
            # tree and all three set trade_date. So patching app paths cannot close this, and
            # neither can a suite guard: the suite cannot see a script that is not here. The
            # only thing that covers EVERY writer is the database.
            #
            # Same reasoning, and the same house pattern, as R-IV.517(c)'s legs trigger and
            # R-IV.454(d)'s terminal-status trigger: "the app routes are closed in code; this
            # trigger closes the door for direct writes."
            #
            # THE TRIGGER FILLS, THE CHECK REFUSES. A check alone would have REJECTED those two
            # inserts, which turns a missing label into a failed write for a lane doing
            # legitimate work. The trigger derives the date first and the check only catches a
            # row that could not be derived at all. NOT VALID so it binds new rows only --
            # 840-odd historical closures predate the column and are history, not violations.
            #
            # AND THE DISCRIMINATOR IS KEPT, measured on the two closures that still carry no
            # date (1942, 1943, written 2026-10-13 before the column existed):
            #
            #   lot 3900  2026-10-09 00:00:00 UTC   as written 10-09 Fri   ET 10-08 Thu
            #   lot 3901  2026-10-12 00:00:00 UTC   as written 10-12 Mon   ET 10-11 SUNDAY
            #
            # A BLANKET ET CONVERSION WOULD HAVE DATED LOT 3901'S TRADE TO A SUNDAY. A
            # midnight-UTC stamp is a DAY WRITTEN DOWN, not a moment, and converting it moves
            # it backwards -- R-IV.726's finding over 557 rows, which does not stop being true
            # because the target column changed. So the ruling's ET rule applies to a real fill
            # time and a written-down day is taken as written, with the basis label saying
            # which branch ran.
            try:
                from models.session_day import session_basis_sql as _TD_BASIS_SQL
                from models.session_day import session_date_sql as _TD_DATE_SQL

                await conn.execute(
                    "ALTER TABLE position_lot_closures "
                    "  ADD COLUMN IF NOT EXISTS trade_date_basis TEXT,"
                    "  ADD COLUMN IF NOT EXISTS trade_date_reason TEXT")
                for _lbl, _sql in (
                    ("closure trade_date function", """
                        CREATE OR REPLACE FUNCTION position_lot_closures_trade_date()
                        RETURNS trigger AS $$
                        DECLARE
                            v_fill timestamptz;
                        BEGIN
                            -- A row that states a REASON is left alone: R-IV.1272(b)2's one
                            -- exemption is a MANUAL lot whose date is genuinely unknown, and
                            -- the reason is what makes that a decision rather than an omission.
                            IF NEW.trade_date IS NOT NULL OR NEW.trade_date_reason IS NOT NULL THEN
                                RETURN NEW;
                            END IF;
                            SELECT fill_time INTO v_fill
                              FROM position_lots WHERE id = NEW.disposal_lot_id;
                            IF v_fill IS NOT NULL THEN
                                NEW.trade_date := %s;
                                NEW.trade_date_basis := %s;
                            END IF;
                            RETURN NEW;
                        END $$ LANGUAGE plpgsql
                    """ % (_TD_DATE_SQL("v_fill"), _TD_BASIS_SQL("v_fill"))),
                    ("closure trade_date trigger drop", """
                        DROP TRIGGER IF EXISTS trg_position_lot_closures_trade_date
                            ON position_lot_closures
                    """),
                    ("closure trade_date trigger", """
                        CREATE TRIGGER trg_position_lot_closures_trade_date
                            BEFORE INSERT ON position_lot_closures
                            FOR EACH ROW EXECUTE FUNCTION position_lot_closures_trade_date()
                    """),
                    ("closure trade_date check", """
                        ALTER TABLE position_lot_closures
                            ADD CONSTRAINT position_lot_closures_trade_date_known
                            CHECK (trade_date IS NOT NULL OR trade_date_reason IS NOT NULL)
                            NOT VALID
                    """),
                ):
                    try:
                        await conn.execute(_sql)
                    except Exception as _one:
                        name = type(_one).__name__
                        # A second run re-adds the constraint and raises DuplicateObject. Caught
                        # BY NAME so a different failure here is still reported, which is the
                        # fault the R-IV.449 pattern above exists to avoid.
                        if "Duplicate" not in name:
                            logger.warning("closure trade_date: %s failed: %s: %s",
                                           _lbl, name, _one)
                # ONE AUTHOR FOR THE EXPRESSION: the trigger's body is BUILT FROM the same
                # helpers the app paths use, so the two cannot drift to different zones or to
                # different discriminators. Interpolated, not retyped.
                assert "America/New_York" in _TD_DATE_SQL("v_fill")
                assert "FILL_TIME_DAY" in _TD_BASIS_SQL("v_fill")
                logger.info("✅ closure trade_date trigger + check ready")
            except Exception as _td_err:
                logger.warning("closure trade_date migration failed: %s: %s",
                               type(_td_err).__name__, _td_err)
            # R-IV.1233(b): position_watch_events, created AT STARTUP because
            # api/position_watch SELECTs it. Fifth instance of the same guard: a READ must
            # never wait on a writer having run. The DDL is the model's own constant, so
            # there is exactly one author of this schema.
            try:
                from models.position_watch_events import DDL as _PW_DDL
                from models.position_watch_events import DDL_INDEX as _PW_IDX
                await conn.execute(_PW_DDL)
                await conn.execute(_PW_IDX)
            except Exception as _pw_ddl_err:
                logger.warning("position_watch_events migration failed: %s", _pw_ddl_err)
            # R-IV.1641(d), (g): iv_snapshots and phone_calls_daily (with its put_markup column),
            # AT STARTUP because the phone's VOL screen SELECTs them. Until now only their writers
            # made them: the 16:45 ET snapshot, and the row written after the close. Sixth instance
            # of the same guard. Each DDL is its writer's own constant: one author of each schema.
            try:
                from jobs.iv_snapshot import DDL as _IV_DDL
                from stable_engine.phone_calls_daily import ADD_MARKUP as _PCD_MARKUP
                from stable_engine.phone_calls_daily import DDL as _PCD_DDL
                from jobs.book_daily_job import DDL as _BD_DDL     # R-IV.1662: BOOK reads it
                # R-IV.1674: NEXT and BOOK read the first, BOOK the second, the alarm the third.
                from jobs.report_moves_job import DDL as _RM_DDL
                from models.phone_plan import DDL as _PP_DDL
                from stable_engine.rare_moves import DDL as _RA_DDL
                for _ph_sql in (_IV_DDL, _PCD_DDL, _PCD_MARKUP, _BD_DDL, _RM_DDL, _PP_DDL, _RA_DDL):
                    await conn.execute(_ph_sql)
            except Exception as _ph_ddl_err:
                logger.warning("phone VOL tables migration failed: %s: %s",
                               type(_ph_ddl_err).__name__, _ph_ddl_err)
            # R-IV.1259(h), wired under R-IV.1265(g)2: notables_log + notables_outcomes,
            # created in THE DEPLOY THAT WRITES THEM and not before -- an empty table that
            # predates its writer is the state a later reader mistakes for a quiet day. The DDL
            # is the model's own constant, so there is exactly one author of this schema.
            #
            # ITS OWN try, AT WARNING. The block this sits in ends in `except Exception` logged
            # at DEBUG, so a failure anywhere in it is invisible and every statement after the
            # failure silently never runs. That is how a migration comes to be "shipped" and
            # absent at once.
            try:
                from models.notables_log import migrate as _nb_migrate
                _nb_out = await _nb_migrate(conn)
                logger.info("✅ notables tables ready: %s", _nb_out.get("tables"))
            except Exception as _nb_err:
                logger.warning("notables_log migration failed: %s: %s",
                               type(_nb_err).__name__, _nb_err)
            await conn.execute(
                "CREATE TABLE IF NOT EXISTS pythia_webhook_rejections ("
                "  id SERIAL PRIMARY KEY,"
                "  rejected_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),"
                "  ticker TEXT,"
                "  reason TEXT NOT NULL,"
                "  secret_len INT NOT NULL)")
        logger.info("✅ Lightning cards confirmations column ready")
    except Exception as e:
        logger.debug("Lightning cards column check: %s", e)

    logger.info("✅ Database connections established")
    # One-time cleanup of cached anomalous prices before schedulers consume data.
    try:
        from bias_engine.factor_utils import purge_suspicious_cache_entries

        purge_result = await purge_suspicious_cache_entries()
        logger.info(
            "Price cache purge complete (scanned=%s purged=%s)",
            purge_result.get("scanned", 0),
            purge_result.get("purged", 0),
        )
    except Exception as e:
        logger.warning(f"Could not purge suspicious cache entries: {e}")

    # Restore circuit-breaker state so protective caps/floors survive restarts.
    try:
        from webhooks.circuit_breaker import restore_circuit_breaker_state

        restored = await restore_circuit_breaker_state()
        if restored:
            logger.info("Circuit breaker state restored from Redis")
    except Exception as e:
        logger.warning(f"Could not restore circuit breaker state: {e}")
    
    # Start the bias scheduler
    try:
        from scheduler.bias_scheduler import start_scheduler
        await start_scheduler()
        logger.info("✅ Bias scheduler started")
    except Exception as e:
        logger.warning(f"⚠️ Could not start scheduler: {e}")
    
    # Start signal expiry background task
    async def signal_expiry_loop():
        """Expire stale signals every 5 minutes."""
        while True:
            try:
                from api.trade_ideas import expire_stale_signals
                await expire_stale_signals()
            except Exception as e:
                logger.warning(f"Signal expiry loop error: {e}")
            try:
                from database.postgres_client import expire_pending_trades
                expired = await expire_pending_trades()
                if expired > 0:
                    logger.info(f"🕐 Expired {expired} stale pending trades")
            except Exception as e:
                logger.warning(f"Pending trade expiry error: {e}")
            await asyncio.sleep(300)  # 5 minutes

    # Universe enrichment cache refresh (every 30 min during market hours)
    async def universe_cache_loop():
        """Refresh universe enrichment cache during market hours."""
        import pytz
        from datetime import datetime as dt_cls

        while True:
            try:
                et = dt_cls.now(pytz.timezone("America/New_York"))
                # Only refresh during extended market hours (8 AM - 5 PM ET, weekdays)
                if et.weekday() < 5 and 8 <= et.hour < 17:
                    from enrichment.universe_cache import refresh_universe
                    await refresh_universe()
                else:
                    logger.debug("Universe cache: outside market hours, skipping")
            except Exception as e:
                logger.warning(f"Universe cache loop error: {e}")
            await asyncio.sleep(1800)  # 30 minutes

    # Mark-to-market: refresh position prices at :02, :17, :32, :47 past each hour
    # during market hours (offset 2 min from quarter-hour boundaries to allow data settle)
    async def mark_to_market_loop():
        """Fetch live UW API prices for open positions during market hours.
        Clock-aware: fires at :02, :17, :32, :47 past each hour (9 AM - 5 PM ET weekdays).
        Forces a closing bell run at 4:17 PM ET to capture near-close prices.
        """
        import pytz
        from datetime import datetime as dt_cls

        MTM_MINUTES = [2, 17, 32, 47]  # 2 min offset from :00/:15/:30/:45 quarter-hours
        closing_bell_fired_today = None  # Track date to fire once per day

        while True:
            try:
                et = dt_cls.now(pytz.timezone("America/New_York"))
                today_date = et.date()
                is_weekday = et.weekday() < 5
                in_market_window = is_weekday and 9 <= et.hour < 17

                # Closing bell run: 4:17 PM ET, once per day
                is_closing_bell = (
                    is_weekday
                    and et.hour == 16 and et.minute >= 17 and et.minute < 30
                    and closing_bell_fired_today != today_date
                )

                should_run = False
                if in_market_window or is_closing_bell:
                    # Check if we're at one of the target minutes
                    if et.minute in MTM_MINUTES or is_closing_bell:
                        should_run = True

                if should_run:
                    from api.unified_positions import run_mark_to_market
                    result = await run_mark_to_market()
                    updated = result.get("updated", 0)
                    errors = result.get("errors", [])

                    # R-IV.1381(d)1: THE GREEKS REFRESH HERE, not on the request path.
                    #
                    # They used to be pinned by a 24-hour stale key, so the BOOK tile's leg
                    # fraction could not move for a day. Recomputing per request would have
                    # fixed that and put a vendor-backed computation behind every page load.
                    #
                    # IMMEDIATELY AFTER THE MARK JOB IS THE CHEAP PLACE TO DO IT, and that is
                    # the whole point: the mark job has just pulled each ticker's option chain,
                    # `get_options_snapshot` caches under `option_contracts` with a 300s TTL,
                    # and this loop runs at MTM_MINUTES = [2, 17, 32, 47]. So the recompute
                    # reads chains that are seconds old and already paid for -- NO ADDITIONAL
                    # VENDOR CALLS, at a 15-minute cadence rather than a daily one.
                    #
                    # It never fails the mark run: the greeks are display-only (#42).
                    try:
                        from api.unified_positions import _portfolio_greeks_inner
                        _g = await _portfolio_greeks_inner(force=True)
                        _cov = (_g or {}).get("coverage") or {}
                        logger.info("Greeks refreshed with the mark run: %s/%s legs",
                                    _cov.get("legs_priced"), _cov.get("legs_expected"))
                    except Exception as _ge:
                        logger.warning("Greeks refresh failed (%s); the stale copy stands "
                                       "with its own as-of", type(_ge).__name__)
                    if is_closing_bell:
                        closing_bell_fired_today = today_date
                        logger.info("🔔 Closing bell MTM: updated %d positions", updated)
                    elif updated > 0:
                        logger.info("📊 Mark-to-market: updated %d positions (%02d:%02d ET)", updated, et.hour, et.minute)
                    # Snapshot balances after MTM for PnL tracking
                    try:
                        from api.portfolio import snapshot_account_balances
                        await snapshot_account_balances()
                    except Exception as snap_err:
                        logger.warning("Balance snapshot after MTM failed: %s", snap_err)
                    # R-IV.1033(e): the 20% tactical reminder, HERE rather than on the write.
                    # There is no single write choke point (35 INSERT/UPDATEs across 30
                    # endpoints), so hooking "any write" would be thirty chances to miss one
                    # -- and a reminder that silently fails to fire is the failure nobody
                    # notices. Here it cannot miss, the marks are freshest, and the cap is on
                    # MARKET value so it must be computed after the refresh, not before.
                    try:
                        from jobs.roth_cap_reminder import run as _roth_cap
                        await _roth_cap()
                    except Exception as cap_err:
                        logger.warning("Roth tactical reminder failed: %s", cap_err)
                    if errors:
                        logger.warning("📊 Mark-to-market: %d errors", len(errors))

                # Sleep until next target minute
                # Calculate seconds until next :02/:17/:32/:47
                now_min = et.minute
                now_sec = et.second
                next_targets = [m for m in MTM_MINUTES if m > now_min]
                if next_targets:
                    next_min = next_targets[0]
                else:
                    next_min = MTM_MINUTES[0] + 60  # wrap to next hour
                sleep_secs = (next_min - now_min) * 60 - now_sec
                if sleep_secs <= 0:
                    sleep_secs = 60  # safety floor
                sleep_secs = min(sleep_secs, 900)  # cap at 15 min
            except Exception as e:
                logger.warning("Mark-to-market loop error: %s", e)
                sleep_secs = 60  # retry in 1 min on error
            await asyncio.sleep(sleep_secs)

    # Confluence engine: group signals by ticker+direction every 15 min
    async def confluence_engine_loop():
        """Run confluence scan during market hours."""
        import pytz
        from datetime import datetime as dt_cls

        # Initial delay to let other systems start first
        await asyncio.sleep(60)

        while True:
            try:
                et = dt_cls.now(pytz.timezone("America/New_York"))
                # Market hours: 9:30 AM - 4:30 PM ET, weekdays
                if et.weekday() < 5 and 9 <= et.hour < 17:
                    from confluence.engine import run_confluence_scan
                    await run_confluence_scan()
                else:
                    logger.debug("Confluence engine: outside market hours, skipping")
            except Exception as e:
                logger.warning("Confluence engine error: %s", e)
            await asyncio.sleep(900)  # 15 minutes

    # Holy Grail scanner: scan for ADX+EMA pullback setups every 15 min
    async def holy_grail_scan_loop():
        """Run Holy Grail scanner during market hours."""
        import pytz
        from datetime import datetime as dt_cls

        # Offset from other scanners to spread load
        await asyncio.sleep(180)  # 3 min after startup

        while True:
            try:
                et = dt_cls.now(pytz.timezone("America/New_York"))
                # Market hours: 9:30 AM - 4:00 PM ET, weekdays
                if et.weekday() < 5 and 9 <= et.hour < 16:
                    from scanners.holy_grail_scanner import run_holy_grail_scan, HG_SCANNER_AVAILABLE
                    if HG_SCANNER_AVAILABLE:
                        await run_holy_grail_scan()
                else:
                    logger.debug("Holy Grail scanner: outside market hours, skipping")
            except Exception as e:
                logger.warning("Holy Grail scan loop error: %s", e)
            await asyncio.sleep(900)  # 15 minutes

    # R-IV.1515(d)1: the Scout Sniper loop is OFF, not repaired. It asked for 5 days of
    # 15-minute bars (~130) and a 200-bar average, so every ticker raised, ~5,200 Yahoo
    # requests a day for nothing; its last signal is 2026-03-11. The module stays.

    # Sector RS: compute daily pre-market, then check every hour
    async def sector_rs_loop():
        """Compute sector relative strength daily at 8:00 AM ET, recheck hourly."""
        import pytz
        from datetime import datetime as dt_cls

        await asyncio.sleep(30)  # Brief startup delay

        while True:
            try:
                et = dt_cls.now(pytz.timezone("America/New_York"))
                # Run at 8:00 AM ET on weekdays, or if data is stale
                if et.weekday() < 5 and (
                    (7 <= et.hour <= 8) or et.hour == 0  # Pre-market window or midnight catch-up
                ):
                    from scanners.sector_rs import compute_sector_rs, is_sector_rs_stale
                    if await is_sector_rs_stale():
                        await compute_sector_rs()
            except Exception as e:
                logger.warning("Sector RS loop error: %s", e)
            await asyncio.sleep(3600)  # Check hourly

    # Sell the Rip scanner: fade relief rallies every 5 min during market hours
    async def sell_the_rip_scan_loop():
        """Run Sell the Rip scanner during market hours."""
        import pytz
        from datetime import datetime as dt_cls

        # Offset from other scanners
        await asyncio.sleep(480)  # 8 min after startup

        while True:
            try:
                et = dt_cls.now(pytz.timezone("America/New_York"))
                # Market hours: 9:35 AM - 3:55 PM ET, weekdays
                if et.weekday() < 5 and 9 <= et.hour < 16:
                    time_decimal = et.hour + et.minute / 60.0
                    if time_decimal >= 9.583:  # 9:35 AM
                        from scanners.sell_the_rip_scanner import run_sell_the_rip_scan, STR_SCANNER_AVAILABLE
                        if STR_SCANNER_AVAILABLE:
                            await run_sell_the_rip_scan()
                else:
                    logger.debug("Sell the Rip scanner: outside market hours, skipping")
            except Exception as e:
                logger.warning("Sell the Rip scan loop error: %s", e)
            await asyncio.sleep(14400)  # 4 hours (daily bars don't change intraday)

    # VWAP validation: compute server-side VWAP every 15 min (4-min offset) during market hours
    async def vwap_validation_loop():
        """Compute VWAP bands and log for TradingView comparison."""
        import pytz
        from datetime import datetime as dt_cls

        # 4-minute offset from other 15-min loops
        await asyncio.sleep(240)

        while True:
            try:
                et = dt_cls.now(pytz.timezone("America/New_York"))
                # Market hours: 9:30 AM - 4:15 PM ET, weekdays
                if et.weekday() < 5 and 9 <= et.hour < 17:
                    time_decimal = et.hour + et.minute / 60.0
                    if time_decimal >= 9.5:  # After 9:30 AM
                        from scanners.vwap_validator import run_vwap_validation, VALIDATOR_AVAILABLE
                        if VALIDATOR_AVAILABLE:
                            await run_vwap_validation()
                else:
                    logger.debug("VWAP validation: outside market hours, skipping")
            except Exception as e:
                logger.warning("VWAP validation loop error: %s", e)
            await asyncio.sleep(900)  # 15 minutes

    # Factor staleness monitor — check every 60 min
    async def factor_staleness_loop():
        """Check factor freshness and alert on stale readings."""
        await asyncio.sleep(120)  # 2 min after startup
        while True:
            try:
                from monitoring.factor_staleness import run_staleness_check
                result = await run_staleness_check(alert=True)
                stale_count = len(result.get("stale_factors", []))
                missing_count = len(result.get("missing_factors", []))
                if stale_count or missing_count:
                    logger.warning(
                        "Factor staleness: %d stale, %d missing", stale_count, missing_count
                    )
            except Exception as e:
                logger.warning("Factor staleness loop error: %s", e)
            await asyncio.sleep(3600)  # 60 minutes

    async def _close_crypto_engine_run(run_id, status: str, rows: int, error=None):
        """Close the crypto engine's job_runs record. Never raises into the loop.

        A failure to RECORD the run must not fail the run -- but it must not look like success
        either, because the freshness check reads this row and a silent write failure would
        leave a live engine looking dead. Logged loudly instead (R-IV.617(b)'s reasoning).
        """
        if run_id is None:
            return
        try:
            from jobs.job_runs import finish_run
            await finish_run(run_id, status, rows_touched=rows, error=error)
        except Exception as exc:                                # noqa: BLE001
            logger.error("Crypto scan: could not close its job_runs record (%s): %s",
                         status, exc)

    # Crypto setup engine: scan for BTC funding/session/liquidation setups
    async def crypto_scan_loop():
        """Run crypto setup engine every 5 minutes (24/7 — crypto never sleeps)."""
        await asyncio.sleep(90)  # 1.5 min after startup

        while True:
            # R-IV.800(b): THE ENGINE RECORDS THAT IT RAN, exactly as R-IV.617(b) made the
            # crypto SCANNER do. `crypto_engine` emits a signal only when a funding/session/
            # liquidation setup fires, so judging it on signal age makes a quiet regime
            # indistinguishable from a dead engine -- which is precisely the false flatline
            # that tripped tonight after 12.6 quiet hours.
            run_id = None
            try:
                from datetime import date as _date

                from jobs.job_runs import start_run
                run_id = await start_run("crypto_engine", _date.today())
            except Exception as e:                              # noqa: BLE001
                logger.warning("Crypto scan: could not open a job_runs record: %s", e)
            try:
                from strategies.crypto_setups import run_crypto_scan
                signals = await run_crypto_scan()
                if signals:
                    logger.info("₿ Crypto scan: %d signal(s) generated", len(signals))
                # A zero here is "nothing qualified", not a fault, and never degrades.
                await _close_crypto_engine_run(run_id, "ok", len(signals or []))
            except Exception as e:
                logger.warning("Crypto scan loop error: %s", e)
                await _close_crypto_engine_run(run_id, "error", 0, error=str(e)[:400])
            await asyncio.sleep(300)  # 5 minutes

    # UW flow poller: populate flow_events every 5 min during market hours (ZEUS 1A.0)
    async def uw_flow_poller_loop():
        """Poll UW per-ticker flow and write to flow_events every 5 min."""
        from datetime import datetime as dt_cls
        from zoneinfo import ZoneInfo
        from stable_engine.market_calendar import in_market_hours

        await asyncio.sleep(120)  # 2 min after startup (let DB connections settle)

        while True:
            try:
                et = dt_cls.now(ZoneInfo("America/New_York"))
                if in_market_hours(et):
                    from jobs.uw_flow_poller import run_flow_poller
                    await run_flow_poller()
                else:
                    logger.debug("UW flow poller: outside market hours, skipping")
            except Exception as e:
                logger.warning("UW flow poller loop error: %s", e)
            await asyncio.sleep(300)  # 5 minutes

    async def flow_deadfeed_watchdog_loop():
        """L1.0 Chunk 3: RTH-gated, debounced dead-feed alarm for the uw:flow:* feed.

        Independent of run_flow_poller on purpose — a stopped poller must still trip
        this (dead-man's-switch). Evaluates uw:flow:* freshness directly each cycle;
        fires ONCE per episode (Redis latch) and sends a recovery alert on heal.
        """
        import json as _json
        from datetime import datetime as _dt, timezone as _tz
        from zoneinfo import ZoneInfo
        from stable_engine.market_calendar import in_market_hours as _in_market_hours

        STALE_S = 900            # matches the uw:flow TTL that governs flow_data_available
        LATCH_KEY = "alarm:flow_dead:active"
        LATCH_TTL = 7200         # ~2h — one alarm per dead episode, not per cycle

        def _in_rth() -> bool:
            # Shared session condition with the flow poller (R-IV.1536(h)):
            # respects holidays and early closes — no post-13:00 false alarms on half-days.
            return _in_market_hours(_dt.now(ZoneInfo("America/New_York")))

        await asyncio.sleep(180)  # let the poller seed uw:flow:* first

        while True:
            try:
                if _in_rth():
                    redis = await get_redis_client()
                    if redis:
                        cursor = b"0"
                        keys = []
                        while True:
                            cursor, batch = await redis.scan(cursor, match="uw:flow:*", count=200)
                            keys.extend(batch)
                            if cursor in (b"0", 0):
                                break
                        now_utc = _dt.now(_tz.utc)
                        summaries = 0
                        fresh = 0
                        oldest_age = None
                        newest_iso = None
                        for k in keys:
                            ks = k.decode() if isinstance(k, bytes) else k
                            if ks.endswith(":recent"):
                                continue  # the recent-alerts list, not a summary
                            val = await redis.get(k)
                            if not val:
                                continue
                            try:
                                summ = _json.loads(val)
                            except Exception:
                                continue
                            if not isinstance(summ, dict):
                                continue
                            dua = summ.get("updated_at")
                            if not dua:
                                continue
                            try:
                                age = (now_utc - _dt.fromisoformat(dua)).total_seconds()
                            except Exception:
                                continue
                            summaries += 1
                            if age <= STALE_S:
                                fresh += 1
                            if oldest_age is None or age > oldest_age:
                                oldest_age = int(age)
                            if newest_iso is None or dua > newest_iso:
                                newest_iso = dua

                        feed_dead = (fresh == 0)
                        latched = bool(await redis.get(LATCH_KEY))
                        if feed_dead and not latched:
                            from bias_engine.anomaly_alerts import send_alert
                            status = (f"No fresh uw:flow within {STALE_S}s during RTH. "
                                      f"summaries={summaries} fresh=0 "
                                      f"oldest_age={oldest_age}s last_write={newest_iso}")
                            await send_alert("🚨 Flow feed dead", status, severity="warning")
                            await redis.set(LATCH_KEY, "1", ex=LATCH_TTL)
                            logger.warning("Flow dead-feed alarm FIRED: %s", status)
                        elif (not feed_dead) and latched:
                            from bias_engine.anomaly_alerts import send_alert
                            status = (f"Flow feed healthy: {fresh} fresh tickers, "
                                      f"oldest_age={oldest_age}s last_write={newest_iso}")
                            await send_alert("✅ Flow feed restored", status, severity="info")
                            await redis.delete(LATCH_KEY)
                            logger.info("Flow dead-feed alarm CLEARED: %s", status)
            except Exception as e:
                logger.warning("Flow dead-feed watchdog error: %s", e)
            await asyncio.sleep(300)  # 5-min cadence

    async def signals_freshness_watchdog_loop():
        """DEF-SIGNAL-PERSISTENCE-COLLAPSE dead-man's switch for signal persistence.

        /health is the RECORD; this is the ALARM. The enumeration found ZERO clients
        of /health in the repo, so a freshness block alone would sit on a page nobody
        reads -- fake-healthy reproduced inside the fix for fake-healthy.

        Alarms on NEW rejections (delta since last check), never on the cumulative
        count: a cumulative gap never returns to zero within a process lifetime, so it
        would re-fire every latch-TTL forever and make recovery unreachable. A
        permanently-crying alarm gets muted, which restores fake-healthy by another
        route (R-IV.46(c)).

        Deliberately NOT RTH-gated: RTH gates EXPECTATIONS (staleness); a rejection is
        EVIDENCE and alerts at any hour, any day -- the overnight webhook path is live.
        """
        LATCH_KEY = "alarm:signals_persistence:active"
        LATCH_TTL = 7200
        CLEAN_CYCLES_TO_HEAL = 3      # ~15 min of no new rejections

        last_rejected: dict[str, int] = {}
        clean_streak = 0
        episode_open = False
        # Classes already dark when this process first looks are a STANDING CONDITION,
        # not a new event -- e.g. crypto_engine (last row 07-22) and crypto_cvd_engine
        # (07-24) are correctly flatline at boot. Paging on them would page on history
        # every restart. /health still carries the truth; only a TRANSITION to dark
        # pages. A baseline-dark class that recovers leaves the baseline, so if it
        # later goes dark again that IS a transition and does page.
        baseline_dark: set[str] | None = None

        await asyncio.sleep(240)  # let the pipeline seed counters after boot

        while True:
            try:
                from stable_engine.signals_freshness import signals_freshness_summary
                summary = await signals_freshness_summary()
                classes = summary.get("classes", {}) or {}

                new_rejections = {}
                for cls, d in classes.items():
                    cur = int(d.get("rejected") or 0)
                    delta = cur - last_rejected.get(cls, cur if not episode_open else 0)
                    last_rejected[cls] = cur
                    if delta > 0:
                        new_rejections[cls] = (delta, d)

                dark_now = {c for c, d in classes.items()
                            if d.get("status") in ("flatline", "no_data")
                            and not int(d.get("rejected") or 0)}
                if baseline_dark is None:
                    baseline_dark = set(dark_now)   # first look: adopt, never page
                    if baseline_dark:
                        logger.info(
                            "Signals watchdog baseline-dark at boot (not paged): %s",
                            ", ".join(sorted(baseline_dark)))
                baseline_dark -= (set(classes) - dark_now)  # recovered -> leaves baseline
                stale_bad = {c: classes[c] for c in sorted(dark_now - baseline_dark)}

                redis = await get_redis_client()
                latched = bool(await redis.get(LATCH_KEY)) if redis else False

                if new_rejections or stale_bad:
                    clean_streak = 0
                    if not latched:
                        from bias_engine.anomaly_alerts import send_alert
                        parts = [
                            f"{c}: +{n} NEW rejections (total={d.get('rejected')}, "
                            f"persisted={d.get('persisted')}, age={d.get('last_persist_age_s')}s)"
                            for c, (n, d) in sorted(new_rejections.items())
                        ] + [
                            f"{c}: no data (age={d.get('last_persist_age_s')}s)"
                            for c, d in sorted(stale_bad.items())
                        ]
                        status = "; ".join(parts)
                        await send_alert("🚨 Signal persistence degraded", status, severity="warning")
                        if redis:
                            await redis.set(LATCH_KEY, "1", ex=LATCH_TTL)
                        episode_open = True
                        logger.error("Signal persistence alarm FIRED: %s", status)
                elif episode_open or latched:
                    clean_streak += 1
                    if clean_streak >= CLEAN_CYCLES_TO_HEAL:
                        from bias_engine.anomaly_alerts import send_alert
                        status = (f"No new rejections for {CLEAN_CYCLES_TO_HEAL} cycles "
                                  f"(worst={summary.get('worst_status')}, "
                                  f"oldest_age={summary.get('oldest_persist_age_s')}s)")
                        await send_alert("✅ Signal persistence restored", status, severity="info")
                        if redis:
                            await redis.delete(LATCH_KEY)
                        episode_open = False
                        clean_streak = 0
                        logger.info("Signal persistence alarm CLEARED: %s", status)
            except asyncio.CancelledError:
                raise  # shutdown must not be swallowed by the catch-all below
            except Exception as e:
                logger.warning("Signals freshness watchdog error: %s", e)
            await asyncio.sleep(300)  # 5-min cadence

    async def pythia_staleness_watchdog_loop():
        """Per-name PYTHIA MP-feed staleness alarm -- durable fix, full liquid-20 roster.

        docs/codex-briefs/2026-06-29-pythia-mp-feed-reliability-titans-brief.md
        Part 1, BUILT 2026-07-17 (10-min ATLAS freshness re-check passed --
        config.liquid_universe.LIQUID_UNIVERSE unchanged, still the 20-ticker
        doc-exhaustive/provisional-ratified set). Part 2 (feed-shed root-cause)
        was already answered by Fable's 2026-07-15 TV log export (one ~240-symbol
        watchlist alert, ~39 calc slots, survivor set reshuffles on watchlist
        edits) -- confirms the brief's own leading hypothesis almost exactly
        (~40-64 guessed, ~39 found). No separate Part 2 build needed.

        The existing `_maybe_mp_feed_down_alarm` (config/l1_gate.py) checks GLOBAL
        MAX(timestamp) across ALL of pythia_events -- any surviving liquid ticker
        keeps that timestamp fresh and masks individual dead names. This is the
        third time that exact blind spot caused an undetected outage (B4 6/10:
        decay to 3 tickers; 6/29 review: decay to 23, SPY dark 12 days; 7/1-7/16:
        SPY+QQQ dark 14 days). Live proof the blind spot is still active right
        now (2026-07-17, checked before shipping this): 14 of the 20 liquid-20
        tickers are stale by 7-95+ days (HYG since April) while SPY/QQQ/SMH/
        TSLA/IWM/NVDA stay fresh and keep the global alarm quiet throughout.

        Started as a same-evening STOPGAP (2026-07-16, SPY/QQQ only, Fable GO) --
        promoted in-place to the full liquid-20 roster rather than standing up a
        second parallel watchdog; same task/latch infrastructure, just the
        roster and framing changed. The "stopgap retires" by becoming this.

        Per-ticker Redis latch (mirrors flow_deadfeed_watchdog_loop exactly) --
        each roster ticker alarms/recovers independently, not conflated.

        Threshold is SESSION-aware, not a raw hour count: "no event for more than
        1 full session" means the last event predates the previous COMPLETE
        trading session, not "no event in the last 24-26h" -- a raw-hours
        threshold would false-alarm every Monday morning across the weekend gap
        (exactly the class of bug already found and fixed once this week for a
        different feed's staleness math). Reuses the session-date helpers already
        built and vetted for pythia_events in services/read_only/market_profile.py
        rather than reimplementing weekday-session arithmetic a second time.

        AEGIS (brief guardrail): alarm bodies carry ticker + timestamp + session-
        gap count only -- no secrets/DSN/payloads.
        """
        from datetime import datetime as _dt, timezone as _tz
        from zoneinfo import ZoneInfo
        from config.liquid_universe import LIQUID_UNIVERSE

        ROSTER = sorted(LIQUID_UNIVERSE)  # full liquid-20, per the 6/29 brief's Part 1
        LATCH_TTL = 7200  # ~2h -- one alarm per dead episode, not per cycle

        def _in_rth() -> bool:
            from datetime import time as _t
            now = _dt.now(ZoneInfo("America/New_York"))
            if now.weekday() >= 5:
                return False
            return _t(9, 30) <= now.time() <= _t(16, 0)

        await asyncio.sleep(210)  # after the flow watchdog's 180s settle

        while True:
            try:
                if _in_rth():
                    from services.read_only.market_profile import _current_session_date, _prev_weekday

                    redis = await get_redis_client()
                    pool = await get_postgres_client()
                    if redis and pool:
                        now_et = _dt.now(ZoneInfo("America/New_York"))
                        current_session = _current_session_date(now_et)

                        for ticker in ROSTER:
                            async with pool.acquire() as conn:
                                ts = await conn.fetchval(
                                    "SELECT MAX(timestamp) FROM pythia_events WHERE ticker = $1", ticker
                                )

                            latch_key = f"alarm:pythia_stale:{ticker}"
                            latched = bool(await redis.get(latch_key))

                            if ts is None:
                                gap = None  # never fired at all -- treat as stale
                                stale = True
                            else:
                                if ts.tzinfo is None:
                                    ts = ts.replace(tzinfo=_tz.utc)
                                event_session = ts.astimezone(ZoneInfo("America/New_York")).date()
                                gap = 0
                                d = current_session
                                while d > event_session:
                                    d = _prev_weekday(d)
                                    gap += 1
                                stale = gap > 1  # missed MORE than 1 full session

                            if stale and not latched:
                                from bias_engine.anomaly_alerts import send_alert
                                age_desc = "no pythia_events row ever" if ts is None else f"last event {ts.isoformat()} ({gap} sessions ago)"
                                status = f"{ticker}: {age_desc}. Per-name liquid-20 roster alarm (6/29 brief Part 1)."
                                await send_alert(f"🚨 PYTHIA feed dead: {ticker}", status, severity="warning")
                                await redis.set(latch_key, "1", ex=LATCH_TTL)
                                logger.warning("PYTHIA staleness alarm FIRED for %s: %s", ticker, status)
                            elif (not stale) and latched:
                                from bias_engine.anomaly_alerts import send_alert
                                status = f"{ticker}: fresh again, last event {ts.isoformat() if ts else 'unknown'} ({gap} sessions ago)."
                                await send_alert(f"✅ PYTHIA feed restored: {ticker}", status, severity="info")
                                await redis.delete(latch_key)
                                logger.info("PYTHIA staleness alarm CLEARED for %s: %s", ticker, status)
            except Exception as e:
                logger.warning("PYTHIA staleness watchdog error: %s", e)
            await asyncio.sleep(1800)  # 30-min cadence -- session-day-granularity condition, no need for tighter polling

    # WH-ACCUMULATION scanner: detect institutional accumulation hourly (ZEUS 1A.3)
    async def wh_accumulation_loop():
        """Run WH-ACCUMULATION scanner every hour during market hours."""
        import pytz
        from datetime import datetime as dt_cls
        from jobs.poller_pause import check_paused

        await asyncio.sleep(600)  # 10 min after startup (let flow_events seed first)

        while True:
            try:
                et = dt_cls.now(pytz.timezone("America/New_York"))
                # R-IV.273(c) spend pause, checked before the market-hours gate.
                if check_paused("darkpool"):
                    pass
                elif et.weekday() < 5 and 9 <= et.hour < 16:
                    from scanners.wh_accumulation import run_wh_accumulation_scan
                    await run_wh_accumulation_scan()
                else:
                    logger.debug("WH-ACCUMULATION scanner: outside market hours, skipping")
            except Exception as e:
                logger.warning("WH-ACCUMULATION loop error: %s", e)
            await asyncio.sleep(3600)  # 1 hour

    # WH-REVERSAL scanner: detect pullbacks to VAL after accumulation (ZEUS 1B.1)
    async def wh_reversal_loop():
        """Run WH-REVERSAL scanner every 15 min during market hours."""
        import pytz
        from datetime import datetime as dt_cls

        await asyncio.sleep(750)  # 12.5 min after startup (after wh_accumulation first run)

        while True:
            try:
                et = dt_cls.now(pytz.timezone("America/New_York"))
                if et.weekday() < 5 and 9 <= et.hour < 16:
                    from scanners.wh_reversal import run_wh_reversal_scan
                    await run_wh_reversal_scan()
                else:
                    logger.debug("WH-REVERSAL scanner: outside market hours, skipping")
            except Exception as e:
                logger.warning("WH-REVERSAL loop error: %s", e)
            await asyncio.sleep(900)  # 15 minutes

    # Sector constituent refresh (Phase A — 2026-05-22)
    # Populates sector:constituent:{ticker}:{field} envelope cache that the
    # sector heatmap popup + ticker profile popup read for WK%, MO%, RSI(14).
    async def sector_refresh_fast_loop():
        """Refresh WK% + RSI for every sector constituent.

        60s cadence during market hours; 300s off-hours (the underlying values
        only move during the regular session). The UW token-bucket limiter
        inside `uw_api._consume_token` paces calls; if a tick takes longer
        than the cadence the next tick fires back-to-back.
        """
        import pytz
        from datetime import datetime as dt_cls

        await asyncio.sleep(150)  # 2.5 min after startup — DB pool + sector seed must be live

        while True:
            tick_started = asyncio.get_event_loop().time()
            try:
                from jobs.sector_constituent_refresh import refresh_fast
                await refresh_fast()
            except Exception as e:
                logger.warning("[sector_refresh] fast loop error: %s", e)

            et = dt_cls.now(pytz.timezone("America/New_York"))
            in_market = et.weekday() < 5 and 9 <= et.hour < 16
            base_interval = 180 if in_market else 300  # was 60 - UW 429 incident 2026-06-16
            # UW 429 incident 2026-06-16: sleep a FULL interval AFTER the tick completes.
            # Never let a 429-throttled slow tick collapse to the old 5s floor and fire
            # the next ~66-call burst back-to-back (the self-amplification that blew the cap).
            await asyncio.sleep(base_interval)

    async def sector_refresh_slow_loop():
        """Refresh MO% for sector constituents.

        3600s (1 h) cadence; the refresh function itself no-ops during
        market-closed hours via Phase A.3's market-hours guard.
        """
        await asyncio.sleep(300)  # 5 min after startup — let fast loop's first pass land

        while True:
            tick_started = asyncio.get_event_loop().time()
            try:
                from jobs.sector_constituent_refresh import refresh_slow
                await refresh_slow()
            except Exception as e:
                logger.warning("[sector_refresh] slow loop error: %s", e)
            elapsed = asyncio.get_event_loop().time() - tick_started
            await asyncio.sleep(max(5, 3600 - elapsed))

    # Phase A.3 (2026-05-22): single weekday run at 16:05 ET captures the
    # official 4 PM close into the cache. The refresh_fast / refresh_slow
    # loops above no-op during market-closed hours, so this is the only
    # path that populates the cache once the regular session ends.
    async def sector_refresh_close_snapshot_loop():
        """Fire refresh_close_snapshot() once per weekday at 16:05 ET."""
        import pytz
        from datetime import datetime as dt_cls, timedelta as td_cls

        await asyncio.sleep(60)  # startup delay — let other init settle

        ny_tz = pytz.timezone("America/New_York")
        while True:
            try:
                now_et = dt_cls.now(ny_tz)
                target = now_et.replace(hour=16, minute=5, second=0, microsecond=0)
                if now_et >= target:
                    target = target + td_cls(days=1)
                while target.weekday() >= 5:
                    target = target + td_cls(days=1)
                wait_s = max(5.0, (target - now_et).total_seconds())
                logger.info(
                    "[sector_refresh] close-snapshot scheduled in %.0fs (target %s ET)",
                    wait_s, target.strftime("%Y-%m-%d %H:%M %Z"),
                )
                await asyncio.sleep(wait_s)
                from jobs.sector_constituent_refresh import refresh_close_snapshot
                await refresh_close_snapshot()
            except Exception as e:
                logger.warning("[sector_refresh] close-snapshot loop error: %s", e)
                # Sleep a defensive minute before retrying scheduling math
                await asyncio.sleep(60)

    async def adx_regime_loop():
        """sub-brief 3 Chunk 3: SPY ADX(14) → regime:spy_adx_shadow (RTH, 15-min)."""
        import pytz
        from datetime import datetime as dt_cls

        await asyncio.sleep(150)  # startup offset
        while True:
            try:
                et = dt_cls.now(pytz.timezone("America/New_York"))
                # RTH only (9:30 AM – 4:00 PM ET, weekdays); 90-min TTL lets the
                # shadow key expire overnight → 'unknown' by design.
                if et.weekday() < 5 and 9 <= et.hour < 16:
                    if et.hour + et.minute / 60.0 >= 9.5:
                        from jobs.adx_regime_job import compute_and_store_spy_adx
                        await compute_and_store_spy_adx()
            except Exception as e:
                logger.warning("[adx_regime] loop error: %s", e)
            await asyncio.sleep(900)  # 15 minutes

    expiry_task = asyncio.create_task(signal_expiry_loop())
    universe_task = asyncio.create_task(universe_cache_loop())
    mtm_task = asyncio.create_task(mark_to_market_loop())
    confluence_task = asyncio.create_task(confluence_engine_loop())
    holy_grail_task = asyncio.create_task(holy_grail_scan_loop())
    sector_rs_task = asyncio.create_task(sector_rs_loop())
    sell_the_rip_task = asyncio.create_task(sell_the_rip_scan_loop())
    staleness_task = asyncio.create_task(factor_staleness_loop())
    signals_freshness_task = asyncio.create_task(signals_freshness_watchdog_loop())
    # Build 30 (R-IV.1635(d)): the phone's Home read, rebuilt every 15 s into process memory.
    from stable_engine import phone_home as _phone_home
    phone_home_task = asyncio.create_task(_phone_home.loop())
    vwap_task = asyncio.create_task(vwap_validation_loop())
    crypto_scan_task = asyncio.create_task(crypto_scan_loop())
    # RE-ENABLED 2026-06-18 (L1.0 Chunk 4): trimmed to the L0.2 liquid universe
    # (20 tickers) and flow-only (snapshot call dropped) → ~1,680 UW calls/day
    # (~1 call/ticker @ 5-min over the session), down from the ~6,720 that caused
    # the 06-16 budget incident. Self-gates to 09:00–16:00 ET. Restores the
    # flow_events feed for pipeline P2C / wh_confluence / committee briefings.
    uw_flow_poller_task = asyncio.create_task(uw_flow_poller_loop())
    flow_deadfeed_watchdog_task = asyncio.create_task(flow_deadfeed_watchdog_loop())  # L1.0 Chunk 3
    pythia_staleness_watchdog_task = asyncio.create_task(pythia_staleness_watchdog_loop())  # 6/29 brief Part 1, full liquid-20 as of 2026-07-17
    adx_regime_task = asyncio.create_task(adx_regime_loop())
    # B2's Position Watch: one batched yfinance call per 15-minute bar during RTH, plus one
    # after the close. Quiet outside RTH, and quiet when the calendar cannot answer.
    from jobs.position_watch_job import position_watch_loop
    position_watch_task = asyncio.create_task(position_watch_loop())
    from jobs.strike_ib_converter import strike_ib_converter_loop
    strike_ib_task = asyncio.create_task(strike_ib_converter_loop())  # STRIKE-SPEC-01 shadow converter + per-ticker watermarks
    from jobs.qqq_sma_watch import qqq_sma_watch_loop
    qqq_sma_task = asyncio.create_task(qqq_sma_watch_loop())  # R-IV.193 D1 pause rule: QQQ vs computed 200-SMA

    # Dark-pool BACKFILL for the TRITON census (R-IV.950(c)). Nightly at 20:30 ET, half an hour
    # after the vendor's own day rolls at 20:00 so the fresh allowance is certainly there.
    # Logged at ERROR on failure, like Hermes below and for the same reason: the vendor drops
    # its oldest session every trading day, so a collector that silently failed to START is the
    # one failure nobody would notice until the data was already gone.
    try:
        from jobs.darkpool_backfill import darkpool_backfill_loop
        darkpool_backfill_task = asyncio.create_task(darkpool_backfill_loop())
        logger.info("✅ dark-pool backfill nightly armed (20:30 ET)")
    except Exception as e:
        logger.error("❌ dark-pool backfill nightly did NOT start: %s", e, exc_info=True)

    # R-IV.1398(b)3: the FORWARD dark-pool walk, a separate instrument from the census
    # above.
    #
    # The census loop RETURNS once `today > ALLOWANCE_THROUGH` (2026-10-23), which passed
    # at 00:00 UTC on 2026-10-24 -- so it is permanently quiet, correctly, its 312 of 312
    # ticker-sessions done. That allowance was written for a census of PAST sessions; a
    # forward collection has no end date to write, so this one carries no expiry and has
    # its own tag and quota.
    #
    # Started unconditionally and gated INSIDE, like the quote grid, so
    # /health.darkpool_forward.blocked carries the reason it is not collecting and "the
    # funding ruling has not landed" stays distinguishable from "it failed to start".
    try:
        from jobs import darkpool_forward as _dpf
        asyncio.create_task(_dpf.run_forever())
        _dpf_block = _dpf.preflight()
        if _dpf_block:
            logger.info("darkpool_forward: loop armed but NOT collecting - %s", _dpf_block)
        else:
            logger.info("✅ darkpool_forward collecting (tag=%s, %d names, ceiling=%d/night)",
                        _dpf.CALLER_TAG, len(_dpf.census_names()), _dpf.night_ceiling())
    except Exception as e:
        logger.error("❌ darkpool_forward did NOT start: %s", e)

    # Stable Engine: nightly close recompute + provisional snapshots + index/rates
    # strip (yfinance, zero UW).
    try:
        from jobs.stable_jobs import (
            stable_engine_loop, stable_strip_loop, stable_movers_loop, stable_tide_warmer_loop,
            stable_ext_hours_loop, stable_overnight_line_loop,
        )
        stable_engine_task = asyncio.create_task(stable_engine_loop())
        stable_strip_task = asyncio.create_task(stable_strip_loop())
        stable_ext_hours_task = asyncio.create_task(stable_ext_hours_loop())  # overnight futures
        stable_overnight_line_task = asyncio.create_task(stable_overnight_line_loop())  # build 23
        stable_movers_task = asyncio.create_task(stable_movers_loop())
        stable_tide_task = asyncio.create_task(stable_tide_warmer_loop())
        logger.info("✅ Stable Engine scheduler started")
    except Exception as e:
        logger.warning(f"⚠️ Could not start Stable Engine scheduler: {e}")

    # Build 5 (R-IV.1620(b)5, R-IV.1622(c)2): the silence push. It reads /health through the
    # route's own function, so "degraded" has one author. Its own try, logged at ERROR: an alarm
    # that failed to start is the failure nobody would otherwise notice.
    try:
        from stable_engine import silence_push as _silence
        if _silence.ENABLED:
            asyncio.create_task(_silence.run_forever(health_check))
            logger.info("✅ silence push started (08:30 ET pre-open, 10:30 ET silent class, 30 min degraded)")
        else:
            logger.info("silence push disabled in code (silence_push.ENABLED)")
    except Exception as e:
        logger.error("❌ silence push did NOT start: %s", e)

    # Hermes phase 2: the session-displacement alarm (R-IV.864(d) go-live). RTH, 60s cadence.
    # `HERMES_SESSION_ALERT_ENABLED` gates the PUSH, not the evaluation, so the loop logs every
    # decision either way and the thresholds stay watchable. Started in its own try because an
    # import failure here must not take the whole app down with it — but logged at ERROR, not
    # warning: an alarm that failed to start is the one failure nobody would otherwise notice,
    # and it is also visible on /health, where `hermes_session_poll` simply never records.
    try:
        from jobs import hermes_session_poll as _hermes_poll
        hermes_session_task = asyncio.create_task(_hermes_poll.run_forever())
        _hermes_poll.set_task(hermes_session_task)   # so /health can report ARMED
        logger.info("✅ Hermes phase 2 session alarm started (push gated by %s)",
                    "HERMES_SESSION_ALERT_ENABLED")
    except Exception as e:
        logger.error("❌ Hermes phase 2 session alarm did NOT start: %s", e)

    # R-IV.1082(b): forward option bid/ask capture. 8 names, 0-3 DTE, 12 slots 10:00-15:30 ET.
    # Logged at ERROR if it fails to start, for the same reason as the alarm above: this is a
    # FORWARD collection under the collector law, so a session it misses is permanently absent
    # and there is no retroactive fix. /health.option_quote_capture reports slots_missed.
    try:
        from jobs import option_quote_capture as _oqc
        if (os.getenv("OPTION_QUOTE_CAPTURE_ENABLED") or "true").lower() == "false":
            logger.info("option_quote_capture: disabled via OPTION_QUOTE_CAPTURE_ENABLED")
        else:
            asyncio.create_task(_oqc.run_forever())
            logger.info("✅ option_quote_capture started (tag=%s, ceiling=%d/session)",
                        _oqc.CALLER_TAG, _oqc.session_ceiling())  # renamed in 864c4f16
    except Exception as e:
        logger.error("❌ option_quote_capture did NOT start: %s", e)

    # R-IV.1398(b)1: the 5-minute ATM-vertical grid. 8 names, nearest expiry, 75 slots
    # 09:45-15:55 ET.
    #
    # STARTED UNCONDITIONALLY AND GATED INSIDE, which is the opposite of the pattern
    # above and deliberate. `option_quote_capture` is gated HERE by an env var, so when it
    # is off there is no task at all and /health reports whatever a cold module says. The
    # grid instead always runs its loop and the loop refuses on `preflight()` -- so
    # /health.option_quote_grid.blocked carries the REASON it is not collecting, and the
    # two reasons (the funding ruling has not landed; the operator has not switched it on)
    # are distinguishable from outside. A job that is deliberately off and a job that
    # failed to start must not look the same -- and this one is deliberately off until
    # R-IV.1398(b)1's calls/day report is ruled on.
    try:
        from jobs import option_quote_grid as _oqg
        asyncio.create_task(_oqg.run_forever())
        _oqg_block = _oqg.preflight()
        if _oqg_block:
            logger.info("option_quote_grid: loop armed but NOT collecting - %s", _oqg_block)
        else:
            logger.info("✅ option_quote_grid collecting (tag=%s, %d slots, ceiling=%d)",
                        _oqg.CALLER_TAG, len(_oqg.SLOT_TIMES_ET), _oqg.session_ceiling())
    except Exception as e:
        logger.error("❌ option_quote_grid did NOT start: %s", e)

    # Triton Step-0: whale-flow shadow poller (RTH 09:30-16:00 ET, 120s cadence).
    # SHADOW-ONLY — writes triton_flow_shadow; nothing reads it for scoring.
    async def triton_shadow_poller_loop():
        import os, pytz
        from datetime import datetime as _dt, time as _t
        if os.getenv("TRITON_SHADOW_ENABLED", "true").lower() == "false":
            logger.info("triton_shadow: disabled via TRITON_SHADOW_ENABLED=false")
            return
        await asyncio.sleep(150)  # let DB connections settle
        while True:
            try:
                et = _dt.now(pytz.timezone("America/New_York"))
                if et.weekday() < 5 and _t(9, 30) <= et.time() <= _t(16, 0):
                    from jobs.triton_shadow_poller import run_triton_shadow_poller
                    await run_triton_shadow_poller()
            except Exception as e:
                logger.warning("triton_shadow poller loop error: %s", e)
            await asyncio.sleep(120)
    triton_shadow_task = asyncio.create_task(triton_shadow_poller_loop())

    # Triton Step-0 grader: daily post-close direction-adjusted forward returns.
    #
    # T1 (timeout) + T2 (durable last_run) of the grader-precondition build,
    # R-IV.289. They ship together deliberately: durable state removes the
    # accidental re-arm that deploys used to provide, so shipping T2 alone would
    # make grading LESS frequent, not more.
    async def triton_grader_loop():
        import os, pytz
        from datetime import datetime as _dt, time as _t
        from jobs.job_runs import (JOB_TRITON_GRADER, STATUS_OK, STATUS_ERROR,
                                   STATUS_TIMEOUT, start_run, finish_run,
                                   has_completed)
        # Railway returns '' for an unset reference, so `or` is the required idiom
        # (CLAUDE.md); getenv(name, default) would hand back '' rather than the default.
        if (os.getenv("TRITON_SHADOW_ENABLED") or "true").strip().lower() == "false":
            return
        await asyncio.sleep(180)
        while True:
            try:
                et = _dt.now(pytz.timezone("America/New_York"))
                session = et.date()
                # T7: the grader's own session gate. A holiday is not a session,
                # so a pass is not DUE on one -- and job_runs would otherwise
                # record a holiday as a missed day.
                from stable_engine.market_calendar import is_trading_day_or_none
                _td = is_trading_day_or_none(session)
                if _td is None:
                    logger.error(
                        "triton grader: market calendar cannot answer for %s -- "
                        "treating as NOT a session. Extend MARKET_HOLIDAYS.", session)
                if _td is True and et.time() >= _t(16, 15):
                    # TRI-STATE. None means job_runs could not be read, and it is
                    # NOT the same as False -- but for this job both lead to a run.
                    done = await has_completed(JOB_TRITON_GRADER, session)
                    if done is None:
                        logger.warning(
                            "triton grader: job_runs unreadable for %s -- RUNNING ANYWAY. "
                            "The pass is idempotent (it only touches graded_at IS NULL), "
                            "so a duplicate converges; a SKIPPED pass is the defect this "
                            "build exists to remove.", session)
                    if not done:
                        run_id = await start_run(JOB_TRITON_GRADER, session)
                        from jobs.triton_shadow_grader import run_triton_shadow_grader
                        try:
                            result = await asyncio.wait_for(
                                run_triton_shadow_grader(),
                                timeout=TRITON_GRADER_TIMEOUT_S,
                            )
                            rows = (result or {}).get("graded") if isinstance(result, dict) else None
                            # T4: the pass RAN, so status is ok even when it graded
                            # nothing. The reasons ride in skip_reason -- "ran and
                            # skipped for a stated reason" is a run, not a failure.
                            _sk = (result or {}).get("skips") if isinstance(result, dict) else None
                            _reason = ", ".join("%s=%d" % kv for kv in sorted(_sk.items())) if _sk else None
                            await finish_run(run_id, STATUS_OK, rows_touched=rows,
                                             skip_reason=_reason)
                        except asyncio.TimeoutError:
                            # T1's per-fire metric. A timeout with no counter is
                            # indistinguishable from a timeout that never fires.
                            TRITON_GRADER_TIMEOUTS["count"] += 1
                            TRITON_GRADER_TIMEOUTS["last_session"] = str(session)
                            logger.error(
                                "triton grader TIMEOUT after %ss (fire #%d, session %s) -- "
                                "logging and leaving the day UNMARKED so the next cycle retries",
                                TRITON_GRADER_TIMEOUT_S,
                                TRITON_GRADER_TIMEOUTS["count"], session)
                            await finish_run(run_id, STATUS_TIMEOUT,
                                             skip_reason="timeout after %ss" % TRITON_GRADER_TIMEOUT_S)
                        except Exception as e:
                            await finish_run(run_id, STATUS_ERROR, error=str(e))
                            raise
            except Exception as e:
                logger.warning("triton_shadow grader loop error: %s", e)
            await asyncio.sleep(1800)  # 30-min check
    triton_grader_task = asyncio.create_task(triton_grader_loop())

    # UW budget watchdog (Fable 2026-07-09): in-hub runtime circuit breaker. 24/7 as of
    # 2026-07-13 (7/10 lesson: first real 17K crossing landed AFTER the close; the counter
    # accumulates on the UTC day). Formerly RTH-gated
    # ~5-min tick; daily UW total >= 17K -> set the runtime shed flag (Triton poller
    # skips) + ONE Discord alert; >= 18K -> human-call escalation. No env var, no
    # redeploy. Replaces the TRITON_SHADOW_ENABLED env shed (which forced a mid-session
    # redeploy = RTH-blackout violation); env remains manual fallback only.
    async def uw_budget_watchdog_loop():
        await asyncio.sleep(160)
        while True:
            try:
                from jobs.uw_budget_watchdog import run_budget_watchdog
                await run_budget_watchdog()
            except Exception as e:
                logger.warning("uw_budget_watchdog loop error: %s", e)
            await asyncio.sleep(300)  # 5 min
    uw_budget_watchdog_task = asyncio.create_task(uw_budget_watchdog_loop())

    # Position loss alert (R-IV.517(d), scope corrected by R-IV.526(c)): unstopped
    # FIDELITY_ROTH losses at 2% of the account, written daily-close stops breached at
    # the close, and long premium at 2x cost. Every figure comes from the position's
    # LOTS and a live mark -- never from the stored money columns, whose contract scope
    # Trade Analysis found wrong. One tick reads one query; the pass is self-gating on
    # the hour, is deduped per session, and never raises.
    async def loss_alert_loop():
        if (os.getenv("LOSS_ALERT_ENABLED") or "true").strip().lower() == "false":
            return
        from jobs.loss_alert import TICK_SECONDS
        await asyncio.sleep(200)
        while True:
            try:
                from jobs.loss_alert import run_loss_alert
                await run_loss_alert()
            except Exception as e:
                logger.warning("loss_alert loop error: %s", e)
            await asyncio.sleep(TICK_SECONDS)
    loss_alert_task = asyncio.create_task(loss_alert_loop())

    # UW daily-burn snapshot: persist each completed UTC day's per-caller + grand total
    # to uw_daily_burn so the 48h Redis counter TTL can never blind us again. Runs 24/7
    # (not RTH-gated — the UTC rollover is at 20:00 ET); snapshots the prior day once.
    async def uw_daily_burn_snapshot_loop():
        from datetime import datetime as _dt, timezone as _tz
        await asyncio.sleep(200)
        last_snap = None
        while True:
            try:
                today_utc = _dt.now(_tz.utc).date()
                if last_snap != today_utc:
                    from jobs.uw_budget_watchdog import run_daily_burn_snapshot
                    await run_daily_burn_snapshot()  # snapshots yesterday
                    last_snap = today_utc
            except Exception as e:
                logger.warning("uw_daily_burn snapshot loop error: %s", e)
            await asyncio.sleep(1800)  # 30-min check
    uw_daily_burn_snapshot_task = asyncio.create_task(uw_daily_burn_snapshot_loop())

    wh_accumulation_task = asyncio.create_task(wh_accumulation_loop())
    wh_reversal_task = asyncio.create_task(wh_reversal_loop())
    sector_refresh_fast_task = asyncio.create_task(sector_refresh_fast_loop())
    sector_refresh_slow_task = asyncio.create_task(sector_refresh_slow_loop())
    sector_refresh_close_snapshot_task = asyncio.create_task(sector_refresh_close_snapshot_loop())

    # Oracle insights: pre-compute analytics payload hourly
    async def oracle_refresh_loop():
        """Refresh Oracle insights cache every hour."""
        await asyncio.sleep(120)  # 2 min after startup

        while True:
            try:
                from analytics.oracle_engine import compute_oracle_payload
                import json as _json

                for asset_class in [None, "EQUITY", "CRYPTO"]:
                    for days in [7, 30, 90]:
                        payload = await compute_oracle_payload(
                            days=days, asset_class=asset_class
                        )
                        cache_key = f"oracle:insights:{days}:ALL:{asset_class or 'ALL'}"
                        await redis_client.set(
                            cache_key,
                            _json.dumps(payload, default=str),
                            ex=3600,
                        )
                logger.info("🔮 Oracle insights refreshed (9 variants)")
            except Exception as e:
                logger.warning("Oracle refresh error: %s", e)
            await asyncio.sleep(3600)  # 1 hour

    oracle_task = asyncio.create_task(oracle_refresh_loop())

    # R-IV.1515(d)2: the price collector is OFF. It refused every insert because the database
    # is past its own 300 MB guard, so `price_history` holds 0 rows. Its readers are left
    # reading the empty table, as ruled. The scheduler's copy was already off
    # (ENABLE_PRICE_HISTORY_COLLECTION is unset, default False).

    # Build 26 (R-IV.1614(c)2): the watchlist price-alert loop is STOPPED. It woke every 30 min in
    # market hours and priced each entry with trade_watchlist._fetch_polygon_price, a live Polygon
    # snapshot with no fallback; after the Polygon plan ended it priced nothing. Measured
    # 2026-12-10: trade_watchlist last updated 2026-04-24, its last alert 2026-04-01. The check
    # itself (api/trade_watchlist.check_watchlist_price_alerts) is left in place, unscheduled.

    # Chronos: the earnings calendar (R-IV.1461(f)1) -- once on deploy, then nightly at
    # 20:15 ET Sunday-Thursday, every page of the last session and the next 10.
    async def chronos_earnings_loop():
        """Earnings calendar refresh from UW, by date."""
        import pytz
        from datetime import datetime as dt_cls
        from jobs.chronos_ingest import run_chronos_earnings_ingest, nightly_due
        from jobs.report_moves_job import run as run_report_moves    # R-IV.1674, after each ingest

        tz = pytz.timezone("America/New_York")
        await asyncio.sleep(60)  # 1 min startup delay

        last_nightly = None
        etf_refreshed = None
        try:
            await run_chronos_earnings_ingest()          # once on deploy
            et = dt_cls.now(tz)
            if nightly_due(et, None):
                last_nightly = et.date()                 # a deploy after 20:15 is tonight's run
            await run_report_moves()
        except Exception as e:
            logger.warning("Chronos earnings startup run error: %s", e)

        while True:
            try:
                et = dt_cls.now(tz)
                if nightly_due(et, last_nightly):
                    last_nightly = et.date()
                    await run_chronos_earnings_ingest()
                    await run_report_moves()
                # Weekly ETF component refresh (Mondays, 5-6 AM ET), unchanged
                if et.weekday() == 0 and 5 <= et.hour <= 6 and etf_refreshed != et.date():
                    etf_refreshed = et.date()
                    from utils.position_overlap import refresh_etf_components
                    await refresh_etf_components()
            except Exception as e:
                logger.warning("Chronos earnings loop error: %s", e)
            await asyncio.sleep(300)

    chronos_task = asyncio.create_task(chronos_earnings_loop())

    # R-IV.1461(h)/R-IV.1472(b): the evening earnings push, 15:00 MT, by ntfy, once a night.
    try:
        from jobs.earnings_evening_push import earnings_push_loop
        asyncio.create_task(earnings_push_loop())
    except Exception as e:
        logger.error("earnings push did NOT start: %s", e)

    # R-IV.1638(j): the one-shot vendor probe. Seven calls through the governor, status code and
    # row count recorded in job_runs, once ever (a job_runs row is the guard). Returns when done.
    try:
        from jobs.uw_probe_r1638 import run_once_after_boot as _uw_probe_once
        asyncio.create_task(_uw_probe_once())
    except Exception as e:
        logger.error("uw probe did NOT start: %s", e)

    # Outcome resolver: walk 15m bars for accepted signals every 15 min (market hours)
    # S-1 Phase 2 (F-2, 2026-07-13): scoped to EQUITY only -- crypto now has its
    # own 24/7 loop below (crypto_outcome_resolver_loop), since crypto trades
    # around the clock and this equity-hours gate would otherwise delay a
    # Saturday-night BTC signal's resolution until Monday morning.
    async def outcome_resolver_loop():
        """Resolve WIN/LOSS for accepted EQUITY signals via intraday bar walk-forward."""
        import pytz
        from datetime import datetime as dt_cls
        from jobs.outcome_resolver import resolve_signal_outcomes

        await asyncio.sleep(120)  # 2 min startup delay

        while True:
            try:
                et = dt_cls.now(pytz.timezone("America/New_York"))
                if et.weekday() < 5 and 9 <= et.hour < 16:
                    await resolve_signal_outcomes(asset_class_filter="EQUITY")
                else:
                    logger.debug("Outcome resolver: outside market hours, skipping")
            except Exception as e:
                logger.warning("Outcome resolver loop error: %s", e)
            await asyncio.sleep(900)  # 15 minutes

    outcome_resolver_task = asyncio.create_task(outcome_resolver_loop())

    # Crypto outcome resolver: same 15-min bar-walk, but 24/7 -- no market-hours
    # gate. S-1 Phase 2 (F-2, 2026-07-13). Separate task from the equity loop
    # above so neither is blocked by the other's cadence/gating, and so the
    # two never double-process the same signal (each filters to one
    # asset_class).
    async def crypto_outcome_resolver_loop():
        """Resolve WIN/LOSS for accepted CRYPTO signals via intraday bar walk-forward, 24/7."""
        from jobs.outcome_resolver import resolve_signal_outcomes

        await asyncio.sleep(135)  # offset 15s from the equity loop's 120s startup delay

        while True:
            try:
                await resolve_signal_outcomes(asset_class_filter="CRYPTO")
            except Exception as e:
                logger.warning("Crypto outcome resolver loop error: %s", e)
            await asyncio.sleep(900)  # 15 minutes, 24/7

    crypto_outcome_resolver_task = asyncio.create_task(crypto_outcome_resolver_loop())

    # R-IV.1582(e) build 8: the UW spend ledger's writer. UW calls now only COUNT their spend; this
    # writes the counts on its own connection, so no caller holding a connection waits for a
    # second one. Flushed once more at shutdown, below, before the pool closes.
    from integrations import uw_spend_ledger as _uw_ledger
    uw_ledger_task = asyncio.create_task(_uw_ledger.run_drainer())

    # R-IV.1554(e) build 3: the read guard's writer (log mode). Reads without a credential are
    # only COUNTED on the request path; this writes the counts every 30 s, and once more at
    # shutdown, below, before the pool closes.
    from utils import read_guard as _read_guard
    read_guard_task = asyncio.create_task(_read_guard.run_drainer())

    # B2 options-P&L resolver: capture entry/exit marks for signal_options_expressions
    async def b2_options_resolver_loop():
        """Capture entry/exit marks for B2 expression rows (15 min, market hours)."""
        import pytz
        from datetime import datetime as dt_cls
        from jobs.b2_options_resolver import run_b2_resolver_tick, B2_SHADOW_MODE

        if B2_SHADOW_MODE:
            logger.info("B2 options resolver: shadow mode ON (data collection, no live decisions)")

        await asyncio.sleep(150)  # offset 30s from outcome_resolver's 120s startup delay

        while True:
            try:
                et = dt_cls.now(pytz.timezone("America/New_York"))
                in_market = (
                    et.weekday() < 5
                    and (
                        (et.hour == 9 and et.minute >= 30)
                        or (10 <= et.hour < 16)
                    )
                )
                if in_market:
                    pool = await get_postgres_client()
                    await run_b2_resolver_tick(pool)
                else:
                    logger.debug("B2 resolver: outside market hours, skipping")
            except Exception as e:
                logger.warning("B2 options resolver loop error: %s", e)
            await asyncio.sleep(900)  # 15 minutes

    b2_resolver_task = asyncio.create_task(b2_options_resolver_loop())

    # Ensure proximity attribution columns exist
    try:
        from analytics.proximity_attribution import ensure_attribution_columns
        await ensure_attribution_columns()
    except Exception as e:
        logger.warning("Attribution columns setup: %s", e)

    # ZEUS Phase 3: verify feed_tier schema after startup
    asyncio.create_task(verify_zeus_schema())

    # MCP server lifespan — must wrap the parent yield so FastMCP's
    # StreamableHTTPSessionManager task group is live for the duration
    # of the parent app. Imported lazily here to keep startup tolerant
    # if hub_mcp fails to load (yield still runs).
    try:
        from hub_mcp.router import mcp_lifespan as _mcp_lifespan
    except Exception as exc:
        logger.error("MCP lifespan import failed; running without MCP: %s", exc)
        _mcp_lifespan = None

    logger.info("✅ Pandora's Box is live")

    if _mcp_lifespan is None:
        yield
    else:
        async with _mcp_lifespan(app):
            yield

    # Shutdown
    expiry_task.cancel()
    universe_task.cancel()
    mtm_task.cancel()
    confluence_task.cancel()
    holy_grail_task.cancel()
    sector_rs_task.cancel()
    sell_the_rip_task.cancel()
    staleness_task.cancel()
    signals_freshness_task.cancel()  # DEF-SIGNAL-PERSISTENCE-COLLAPSE watchdog
    phone_home_task.cancel()  # build 30
    strike_ib_task.cancel()  # STRIKE-SPEC-01 converter
    qqq_sma_task.cancel()  # R-IV.193 QQQ 200-SMA watch
    vwap_task.cancel()
    crypto_scan_task.cancel()
    uw_flow_poller_task.cancel()  # RE-ENABLED 2026-06-18 (L1.0 Chunk 4) — see creation site
    flow_deadfeed_watchdog_task.cancel()  # L1.0 Chunk 3 dead-feed watchdog
    pythia_staleness_watchdog_task.cancel()  # PYTHIA per-name liquid-20 staleness alarm (6/29 brief Part 1)
    triton_shadow_task.cancel()  # Triton Step-0 shadow poller
    triton_grader_task.cancel()  # Triton Step-0 grader
    loss_alert_task.cancel()  # position loss alert (R-IV.517(d)/R-IV.526(c))
    wh_accumulation_task.cancel()
    wh_reversal_task.cancel()
    oracle_task.cancel()
    chronos_task.cancel()
    outcome_resolver_task.cancel()
    crypto_outcome_resolver_task.cancel()
    uw_ledger_task.cancel()
    await _uw_ledger.flush_at_shutdown()   # before the pool closes; what it cannot write is counted
    read_guard_task.cancel()
    await _read_guard.flush_at_shutdown()  # the same rule for the read guard's counts
    logger.info("🛑 Shutting down Pandora's Box...")
    await redis_client.close()
    await postgres_client.close()
    logger.info("👋 Goodbye")

# Initialize FastAPI app
app = FastAPI(
    title="Pandora's Box API",
    description="Real-time trading signal processor",
    version="1.0.0",
    lifespan=lifespan,
    # R-IV.1656(b)2: the list of every route is not published, so /openapi.json, /docs and /redoc are
    # 404. On 12-18 a stranger fetched it and 96 addresses then tried our real route names.
    openapi_url=None,
    docs_url=None,
    redoc_url=None,
)

# CORS — restrict to known frontend origins.
# SECURITY (2026-06-11, cookie auth): never combine "*" with allow_credentials — Starlette
# reflects ANY origin for credentialed (cookie-bearing) requests, which would defeat the
# session cookie. The dashboard is same-origin (CORS doesn't apply to it), so no cross-origin
# credentialed access is needed by default. Set ALLOWED_ORIGINS to a real comma-separated
# list ONLY if a genuine cross-origin browser caller is ever added.
_cors_origins = (os.getenv("ALLOWED_ORIGINS") or "").strip()
if _cors_origins in ("", "*"):
    _allowed_origins: list[str] = []
    _allow_credentials = False
else:
    _allowed_origins = [o.strip() for o in _cors_origins.split(",") if o.strip()]
    _allow_credentials = True

app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=_allow_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Compress responses >1KB. AEGIS: minimum_size=1000 is the BREACH/CRIME floor — do not lower.
app.add_middleware(GZipMiddleware, minimum_size=1000)


@app.middleware("http")
async def _revalidate_html(request, call_next):
    """R-IV.1178(c) — THE PAGE THAT AUTHORS THE `?v=` PINS MUST NOT BE SERVED STALE.

    Measured on production 2026-10-16: the HTML documents carry `etag` and `last-modified`
    and **no Cache-Control whatsoever**. With no explicit directive a browser falls back to
    HEURISTIC freshness and may reuse the document on a navigation without revalidating. The
    HTML is where every `?v=` number is written, so a stale copy of it keeps pinning the old
    asset — the cache-busting scheme does nothing, and it fails silently, which is the worst
    way for it to fail.

    `no-cache` does NOT mean "do not store". It means "revalidate before use", and the etag
    is already there, so the common case is a 304 with no body. The fingerprinted assets are
    left alone: their URL changes when their content does, which is the whole point of a pin.
    """
    response = await call_next(request)
    ctype = response.headers.get("content-type", "")
    if ctype.startswith("text/html") and "cache-control" not in response.headers:
        response.headers["Cache-Control"] = "no-cache"
    return response


# R-IV.1605(c): A PHONE THAT NEVER FETCHES THE PAGE IS TOLD, ONCE, TO DROP WHAT IT STORED.
# On 12-07 Nick's installed phone app still ran the page of Thu 12-03 (phone script pin 4): it
# resumes or restores that page without asking the server, and pin 4 has no pin check, so nothing
# in it can learn it is old. Build 15's no-store only helps after one real fetch of /app. What that
# old page DOES still do is call two stored reads every 60 s, so their response carries
# `Clear-Site-Data: "cache"` the first time a browser calls them. "cache" only: never "cookies",
# "storage" or "*", which would sign him out. The pv2_fresh cookie is a marker that this browser
# was told (or has just fetched the page itself, which needs no telling); it is not a session and
# carries nothing. Status and body are untouched. From 2026-12-21 (UTC) this does nothing at all;
# removing it is a later build.
from datetime import date as _pv2_date, datetime as _pv2_datetime, timezone as _pv2_tz  # noqa: E402
from starlette.responses import PlainTextResponse  # noqa: E402

_PV2_CLEAR_PATHS = frozenset({"/api/stable/regime-strategy", "/api/stable/index-strip"})
_PV2_PAGE_PATHS = frozenset({"/app", "/app/v2"})
_PV2_COOKIE = "pv2_fresh"
_PV2_UNTIL = _pv2_date(2026, 12, 21)


def _pv2_today():
    """The UTC date; a seam so the tests can move the clock past the cut-off."""
    return _pv2_datetime.now(_pv2_tz.utc).date()


def _pv2_mark(response) -> None:
    response.set_cookie(_PV2_COOKIE, "1", max_age=365 * 24 * 3600, path="/",
                        secure=True, httponly=True, samesite="lax")


@app.middleware("http")
async def _pv2_clear_stale_cache(request, call_next):
    try:
        response = await call_next(request)
    except Exception:
        # R-IV.1605(c)6: the header goes on whatever the status. A crash in one of the two routes
        # would otherwise be answered OUTSIDE this middleware (Starlette's ServerErrorMiddleware)
        # and miss it, so on those two paths only it is answered here with the very same 500,
        # "Internal Server Error" as text/plain, and logged with its traceback. Every other path
        # re-raises untouched.
        if request.method != "GET" or request.url.path not in _PV2_CLEAR_PATHS:
            raise
        logger.exception("unhandled error in GET %s", request.url.path)
        response = PlainTextResponse("Internal Server Error", status_code=500)
    if request.method != "GET" or _pv2_today() >= _PV2_UNTIL:
        return response
    path = request.url.path
    if path in _PV2_CLEAR_PATHS:
        if (_PV2_COOKIE not in request.cookies
                and "Mozilla" in (request.headers.get("user-agent") or "")):
            response.headers["Clear-Site-Data"] = '"cache"'
            _pv2_mark(response)
    elif path in _PV2_PAGE_PATHS and response.status_code == 200:
        _pv2_mark(response)
    return response


# R-IV.1446(d): every write request needs the session or the key, except utils/write_guard.py's
# ALLOWLIST. Added LAST so it is the OUTERMOST layer: it sees every request, mounts included,
# before any handler. Log-only unless WRITE_GUARD_MODE=enforce.
from utils.write_guard import WriteGuardMiddleware  # noqa: E402

# R-IV.1554(e) build 3: the read guard, LOG MODE ONLY -- it refuses nothing, and counts each read
# (GET, HEAD, /ws) that came without the session or the key, outside utils/read_guard.py's
# exceptions. Added just before the write guard, so the write guard stays the outermost layer.
from utils.read_guard import ReadGuardMiddleware  # noqa: E402

app.add_middleware(ReadGuardMiddleware)
app.add_middleware(WriteGuardMiddleware)


@app.get("/")
async def root():
    """Health check endpoint"""
    return {
        "status": "online",
        "service": "Pandora's Box",
        "version": "1.0.0"
    }

@app.get("/api/l0/status")
async def l0_status_endpoint():
    """L0.1a enforcement visibility (E3): enforce flag + today's would_suppress
    count, so suppression is never silent. Read-only, fail-safe, on-demand."""
    from config.l0_routing import l0_status
    from datetime import date as _date
    pool = await get_postgres_client()
    return {"date": _date.today().isoformat(), **(await l0_status(pool))}

def _json_safe(obj, _path="", _found=None):
    """Replace non-finite floats with None, recording where they were.

    WHY THIS EXISTS: on 2026-09-14 /health returned HTTP 500 for hours with
    `ValueError: Out of range float values are not JSON compliant: nan`. Every
    block in the payload is individually wrapped in try/except — and every one of
    them SUCCEEDED. The failure was at SERIALISATION, after the last guard had
    already passed, so a per-block guard could never have caught it.

    A health endpoint that can 500 is worse than one that reports a bad value:
    the whole four-step deploy verification, the freshness SLOs and the alarm
    surfaces all read this one route, and they were blind while it was down.

    NaN is REPLACED, NOT DROPPED, and the path is reported in `_nonfinite`: a
    silently-omitted key would make a broken computation look like a missing
    feature, which is the absent-vs-real collapse this register keeps filing.
    """
    import math
    if _found is None:
        _found = []
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            _found.append(_path or "<root>")
            return None
        return obj
    if isinstance(obj, dict):
        return {k: _json_safe(v, "%s.%s" % (_path, k) if _path else str(k), _found)
                for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v, "%s[%d]" % (_path, i), _found) for i, v in enumerate(obj)]
    return obj


def _sanitise_health(payload: dict) -> dict:
    found: list = []
    out = _json_safe(payload, "", found)
    if found:
        out["_nonfinite"] = sorted(set(found))
        logger.error("/health carried non-finite floats at %s — replaced with null "
                     "so the endpoint cannot 500", sorted(set(found)))
    return out


#: R-IV.1590(c), build 10: THE ONLY ENTRIES THAT MAKE /health ANSWER 503.
#:
#: Until build 10 /health answered HTTP 200 whatever it found, so anything that reads only the
#: status code -- a platform health check, an uptime monitor, `curl -f` -- saw a healthy hub
#: while the database could not be reached at all. These three mean exactly that: no
#: connection could be had (the pool's probe timed out, or the client could not be built or
#: raised). Every other entry -- a stale feed, a slow job, `postgres:pool_error` while the
#: client itself is connected -- is a degradation the hub can still serve through, and stays
#: 200 with the same body. The body is identical either way; only the status code moves.
HEALTH_DB_UNREACHABLE = frozenset({
    "postgres:pool_exhausted",
    "postgres:error",
    "postgres:disconnected",
})


def health_status_code(degraded_by) -> int:
    """503 when any entry says the database cannot be reached at all; otherwise 200."""
    return 503 if any(d in HEALTH_DB_UNREACHABLE for d in (degraded_by or ())) else 200


def _health_answer(payload: dict):
    """The sanitised body, with the status code `health_status_code` picks for it."""
    from fastapi.encoders import jsonable_encoder
    from fastapi.responses import JSONResponse
    body = _sanitise_health(payload)
    return JSONResponse(content=jsonable_encoder(body),
                        status_code=health_status_code(payload.get("degraded_by")))


@app.get("/health")
async def health_check():
    """Resilient health check (never throws on transient dependency failures)."""
    from scheduler.bias_scheduler import get_eastern_now
    from database.redis_client import get_redis_status
    
    redis_state = "unknown"
    postgres_state = "unknown"

    try:
        redis_status = get_redis_status()
        redis_state = redis_status.get("status", "unknown")
    except Exception:
        redis_state = "error"

    try:
        postgres_client = await get_postgres_client()
        postgres_state = "connected" if postgres_client else "disconnected"
    except Exception:
        postgres_state = "error"
    
    now_et = get_eastern_now()

    # R-IV.610(c): "degraded" USED TO BE A WORD WITH NO SUBJECT.
    #
    # During the 2026-09-30 rotation outage this route read `degraded` while the app could not
    # reach the database at all, and the only thing carrying the real error was one nested block
    # a reader had to go looking for. Three separate checks could set the word and none of them
    # recorded which one had.
    #
    # `overall` is now DERIVED from this list, so a check cannot degrade the hub without naming
    # itself -- the structural fix, not a better label. `degraded_by` is served beside the status.
    degraded_by: list = []
    if postgres_state in {"error", "disconnected"}:
        degraded_by.append("postgres:%s" % postgres_state)

    # R-IV.1580(c)2: CAN A CALLER GET A CONNECTION AT ALL? Asked first, before any block below.
    #
    # On 2026-12-03 the pool was wedged for nearly fourteen hours and this route hung with it:
    # every block below waits for a connection, so /health gave no answer at all and nothing
    # reported anything. Now a probe with a short wait comes first, and when no connection comes
    # free the route answers AT ONCE -- degraded, naming the pool, with the build identity --
    # and does not try the database-backed blocks, each of which would wait in the same queue.
    try:
        from database.postgres_client import pool_probe
        pool_block = await pool_probe()
    except Exception as _ppe:
        pool_block = {"state": "error", "error": type(_ppe).__name__}
    if pool_block.get("state") == "exhausted":
        degraded_by.append("postgres:pool_exhausted")
        try:
            from build_identity import build_identity
            _wedge_build = build_identity()
        except Exception as _wbe:
            _wedge_build = {"identity_readable": False, "error": str(_wbe)}
        return _health_answer({
            "status": "degraded",
            "degraded_by": degraded_by,
            "build": _wedge_build,
            "postgres_pool": pool_block,
            "note": ("the database pool gave no connection within the probe's wait, so the "
                     "database-backed blocks were not read; they would wait in the same queue"),
            "server_time_et": now_et.strftime("%Y-%m-%d %H:%M:%S %Z"),
            "redis": redis_state,
            "postgres": postgres_state,
        })
    if pool_block.get("state") == "error" and postgres_state == "connected":
        degraded_by.append("postgres:pool_error")
    
    # ZEUS Phase 3 — feed_tier schema + distribution check
    zeus_block: dict = {}
    try:
        from config import ZEUS_TIERED_ROUTING_ENABLED
        zeus_block["routing_enabled"] = ZEUS_TIERED_ROUTING_ENABLED

        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            # Confirm feed_tier column exists
            col_exists = await conn.fetchval(
                """
                SELECT COUNT(*) FROM information_schema.columns
                WHERE table_name = 'signals' AND column_name = 'feed_tier'
                """
            )
            zeus_block["feed_tier_column"] = bool(col_exists)

            # 7-day tier distribution
            if col_exists:
                rows = await conn.fetch(
                    """
                    SELECT feed_tier, COUNT(*) AS n
                    FROM signals
                    WHERE created_at > NOW() - INTERVAL '7 days'
                    GROUP BY feed_tier
                    ORDER BY n DESC
                    """
                )
                zeus_block["tier_distribution_7d"] = {
                    r["feed_tier"] or "null": int(r["n"]) for r in rows
                }

            # flow_events last 24h
            flow_count = await conn.fetchval(
                "SELECT COUNT(*) FROM flow_events WHERE captured_at > NOW() - INTERVAL '24 hours'"
            )
            zeus_block["flow_events_24h"] = int(flow_count or 0)

    except Exception as _ze:
        zeus_block["error"] = str(_ze)

    # R-IV.839(b): signals that failed to PERSIST, by type, last 24h. A signal type that never
    # persists used to be indistinguishable from one that never fired, because every emitter
    # catches its own write failure. `unrecorded` is reported separately on purpose: if Postgres
    # is why the signal did not land, it is also why the ledger row did not, so a clean sheet
    # and an unwritable ledger must not look the same.
    persist_failures_block: dict = {}
    try:
        from database.persist_failures import summary_24h
        persist_failures_block = await summary_24h()
        if persist_failures_block.get("total_24h"):
            degraded_by.append("signal_persist_failures:%d" % persist_failures_block["total_24h"])
        if persist_failures_block.get("unrecorded"):
            degraded_by.append("signal_persist_failures:unrecorded")
    except Exception as _pfe:
        persist_failures_block = {"error": str(_pfe)}

    # Hermes phase 2: is the session alarm ARMED? R-IV.867(a). Distinct from the job ledger
    # below, which says whether it has recently RECORDED — and which stays silent outside RTH by
    # design. An alarm that never started would otherwise look exactly like a quiet market.
    hermes_session_block: dict = {}
    try:
        from jobs.hermes_session_poll import armed_status
        hermes_session_block = armed_status()
    except Exception as _hse:
        hermes_session_block = {"error": str(_hse)}

    # Stable Engine job health — a dead data pipe is now visible where we already look.
    stable_jobs_block: dict = {}
    try:
        from stable_engine.job_status import health_summary
        stable_jobs_block = await health_summary()
        if stable_jobs_block.get("any_flatline"):
            flat = stable_jobs_block.get("flatlined") or stable_jobs_block.get("flatline_classes")
            degraded_by.append("stable_jobs:%s" % (
                ",".join(map(str, flat)) if isinstance(flat, (list, tuple)) else "flatline"))
    except Exception as _sje:
        stable_jobs_block = {"error": str(_sje)}

    # R-IV.1630(c)3: the disk watch -- database plus WAL, display only (it moves no status).
    storage_block: dict = {}
    try:
        from stable_engine.storage_watch import storage_summary
        storage_block = await storage_summary()
    except Exception as _stw:
        storage_block = {"error": type(_stw).__name__}

    # R-IV.826(c): the dark-pool depth probe reports on its own job's entry, not in a log
    # nobody reads. stable_job_status carries no detail column, so it is attached here.
    try:
        from jobs.darkpool_collector import JOB_NAME as _dp_job, health_detail as _dp_detail
        _jobs = stable_jobs_block.get("jobs")
        if isinstance(_jobs, dict):
            _jobs.setdefault(_dp_job, {"status": "never_run"}).update(await _dp_detail())
    except Exception as _dpe:
        logger.warning("darkpool health detail failed: %s", _dpe)

    # DEF-SIGNAL-PERSISTENCE-COLLAPSE: signal persistence was invisible here while
    # 459 signals were lost. Table-sourced staleness + issued-vs-persisted gap.
    signals_freshness_block: dict = {}
    try:
        from stable_engine.signals_freshness import signals_freshness_summary
        signals_freshness_block = await signals_freshness_summary()
        if signals_freshness_block.get("any_flatline"):
            flat = (signals_freshness_block.get("flatlined")
                    or signals_freshness_block.get("flatline_classes"))
            degraded_by.append("signals_freshness:%s" % (
                ",".join(map(str, flat)) if isinstance(flat, (list, tuple)) else "flatline"))
    except Exception as _sfe:
        signals_freshness_block = {"error": str(_sfe)}

    # STRIKE-SPEC-01 addendum s3: below the n-gate the watermark instrument must
    # render its OWN insufficiency rather than going silent. Silence during
    # onboarding is indistinguishable from health, and an absent ticker must not
    # render the same as a healthy one. Read-only and additive; never raises.
    strike_watermarks_block: dict = {}
    try:
        from jobs.strike_ib_converter import strike_watermarks_summary
        strike_watermarks_block = await strike_watermarks_summary()
    except Exception as _swe:
        strike_watermarks_block = {"error": str(_swe)}

    # R-IV.193: the pause-rule watch renders ARMED / INSUFFICIENT / ERROR.
    # A cross needs two observations, so a first evaluation reports
    # INSUFFICIENT rather than silently arming — silence and readiness must
    # not look alike on this surface either.
    qqq_sma_block: dict = {}
    try:
        from jobs.qqq_sma_watch import qqq_sma_status
        qqq_sma_block = await qqq_sma_status()
    except Exception as _qse:
        qqq_sma_block = {"state": "ERROR", "reason": str(_qse)}

    paused_pollers_block: dict = {}
    try:
        from jobs.poller_pause import pause_status
        paused_pollers_block = pause_status()
    except Exception as _ppe:
        paused_pollers_block = {"state": "ERROR", "reason": str(_ppe)}

    # T2 evidence surface (R-IV.289 D4): the grader's DURABLE last run, read from
    # job_runs rather than from process memory. This is what makes "did it run?"
    # a SELECT. It does NOT drive the overall verdict -- the sentinel that does is
    # T3, and T3 is not built yet.
    grader_block: dict = {}
    try:
        from jobs.job_runs import JOB_TRITON_GRADER, last_run as _job_last_run
        _lr = await _job_last_run(JOB_TRITON_GRADER)
        grader_block = {
            "job": JOB_TRITON_GRADER,
            "last_run": None if _lr is None else {
                "session_date": str(_lr.get("session_date")),
                "started_at": str(_lr.get("started_at")),
                "finished_at": str(_lr.get("finished_at")),
                "status": _lr.get("status"),
                "rows_touched": _lr.get("rows_touched"),
                "skip_reason": _lr.get("skip_reason"),
            },
            "timeouts": dict(TRITON_GRADER_TIMEOUTS),
            "timeout_seconds": TRITON_GRADER_TIMEOUT_S,
            "note": "no row = never wired or never run; T3 sentinel not built yet",
        }
    except Exception as _gbe:
        grader_block = {"state": "ERROR", "reason": str(_gbe)}

    # R-IV.344(b): IDENTITY BY DECLARATION. The readiness gate proved liveness and
    # not identity -- /health read `healthy` on the old build and the new one alike.
    # This block says WHICH build is answering. `identity_readable: False` means a
    # deploy verifier must FAIL the identity half, never pass it.
    build_block: dict = {}
    try:
        from build_identity import build_identity
        build_block = build_identity()
    except Exception as _bie:
        build_block = {"identity_readable": False, "error": str(_bie)}

    # S8 (R-IV.361): a forward collection needs a surface that shows a missed
    # session WHILE IT CAN STILL BE NOTICED. The data can never show it later --
    # an absent day leaves no row to be absent from.
    # R-IV.379(c): UW's OWN account counter and the gap against ours. The gap is
    # what revealed a second consumer of the API key; without it, internal
    # accounting looks complete and is not.
    uw_quota_block: dict = {}
    try:
        from integrations.uw_api import account_quota
        uw_quota_block = await account_quota()
    except Exception as _uqe:
        uw_quota_block = {"state": "ERROR", "reason": str(_uqe)}

    # R-IV.383(c): the unresolved fraction beside the caller's budget. A worsening
    # signal generator raises the largest UW caller's bill with no code change; this
    # makes that a visible number instead of a silent one.
    resolver_block: dict = {}
    try:
        from jobs.outcome_resolver import resolver_backlog_status
        resolver_block = await resolver_backlog_status()
    except Exception as _rbe:
        resolver_block = {"state": "ERROR", "reason": str(_rbe)}

    # R-IV.433(c): a substituted vendor is announced -- which consumers are on their fallback.
    vendor_block: dict = {}
    try:
        from utils.vendor_substitution import summary as vendor_summary
        vendor_block = vendor_summary()
    except Exception as _vse:
        vendor_block = {"state": "ERROR", "reason": str(_vse)}

    s8_block: dict = {}
    try:
        from jobs.option_chain_snapshot import snapshot_status
        s8_block = await snapshot_status()
    except Exception as _s8e:
        s8_block = {"state": "ERROR", "reason": str(_s8e)}

    oqc_block: dict = {}
    try:
        from jobs.option_quote_capture import capture_status
        oqc_block = await capture_status()
    except Exception as _oqce:
        oqc_block = {"state": "ERROR", "reason": str(_oqce)}

    oqg_block: dict = {}
    try:
        from jobs.option_quote_grid import capture_status as _oqg_status
        oqg_block = await _oqg_status()
    except Exception as _oqge:
        oqg_block = {"state": "ERROR", "reason": str(_oqge)}

    try:
        from stable_engine.market_calendar import calendar_health
        calendar_block = calendar_health()
    except Exception as _cale:
        calendar_block = {"state": "ERROR", "reason": str(_cale)}

    dpf_block: dict = {}
    try:
        from jobs.darkpool_forward import status as _dpf_status
        dpf_block = await _dpf_status()
    except Exception as _dpfe:
        dpf_block = {"state": "ERROR", "reason": str(_dpfe)}

    # R-IV.1582(e): the UW spend ledger's counts, in memory -- no database read. A row is never
    # dropped silently: recorded == written + pending_requests + dropped. Counts left unwritten
    # for ten minutes name themselves in degraded_by; a single failed pass that the next one
    # recovers does not.
    try:
        from integrations.uw_spend_ledger import health_block as _uw_ledger_health
        uw_ledger_block = _uw_ledger_health()
        if uw_ledger_block.get("unwritten_alarm"):
            degraded_by.append("uw_spend_ledger:unwritten")
    except Exception as _ule:
        uw_ledger_block = {"state": "ERROR", "error": type(_ule).__name__}

    # R-IV.1554(e) build 3: the read guard (log mode; refuses nothing). Its counts, in memory.
    # recorded == written + pending_reads + dropped + overflow. Counts left unwritten for ten
    # minutes name themselves in degraded_by: an audit that silently stopped recording would
    # read as "nobody reads without signing in".
    try:
        from utils.read_guard import health_block as _read_guard_health
        read_guard_block = _read_guard_health()
        if read_guard_block.get("unwritten_alarm"):
            degraded_by.append("read_guard:unwritten")
    except Exception as _rge:
        read_guard_block = {"state": "ERROR", "error": type(_rge).__name__}

    return _health_answer({
        # Derived, never assigned: see degraded_by above.
        "status": "degraded" if degraded_by else "healthy",
        "degraded_by": degraded_by,
        "build": build_block,
        "option_chain_snapshot": s8_block,
        "option_quote_capture": oqc_block,
        "option_quote_grid": oqg_block,
        "market_calendar": calendar_block,
        "darkpool_forward": dpf_block,
        "uw_quota": uw_quota_block,
        "uw_spend_ledger": uw_ledger_block,
        "read_guard": read_guard_block,
        "outcome_resolver": resolver_block,
        "server_time_et": now_et.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "redis": redis_state,
        "postgres": postgres_state,
        "postgres_pool": pool_block,
        "websocket_connections": len(manager.active_connections),
        "zeus": zeus_block,
        "signal_persist_failures": persist_failures_block,
        "hermes_session": hermes_session_block,
        "stable_jobs": stable_jobs_block,
        "storage": storage_block,
        "signals_freshness": signals_freshness_block,
        "strike_watermarks": strike_watermarks_block,
        "qqq_sma_watch": qqq_sma_block,
        "paused_pollers": paused_pollers_block,
        "triton_grader": grader_block,
        "vendor_substitution": vendor_block,
    })


async def verify_zeus_schema() -> None:
    """
    Startup check — warn to Discord if feed_tier column is missing.
    Fires once after a 30s delay to let DB pool initialize.
    """
    import asyncio
    await asyncio.sleep(30)
    try:
        pool = await get_postgres_client()
        async with pool.acquire() as conn:
            col_exists = await conn.fetchval(
                """
                SELECT COUNT(*) FROM information_schema.columns
                WHERE table_name = 'signals' AND column_name = 'feed_tier'
                """
            )
        if not col_exists:
            import os, urllib.request, json as _json
            webhook = os.getenv("DISCORD_WEBHOOK_SIGNALS") or ""
            if webhook:
                payload = _json.dumps({
                    "content": "**ZEUS WARNING** — `feed_tier` column missing from `signals` table. Run `backfill_feed_tier.py` and check DB migrations."
                }).encode()
                req = urllib.request.Request(webhook, data=payload, headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=10)
    except Exception:
        pass  # Never crash startup


@app.get("/live")
async def live_check():
    """Pure liveness probe for platform health checks."""
    return {"status": "alive"}


@app.get("/api/monitoring/factor-staleness")
async def factor_staleness_endpoint():
    """Check factor freshness — returns stale, healthy, and missing factors."""
    from monitoring.factor_staleness import check_factor_staleness
    return await check_factor_staleness()


@app.get("/api/monitoring/vwap-validation")
async def vwap_validation_endpoint():
    """Compute current VWAP bands for SPY and return latest reading."""
    from scanners.vwap_validator import run_vwap_validation
    result = await run_vwap_validation()
    if result:
        return result
    return {"status": "unavailable", "message": "VWAP validation not available (missing yfinance/pandas or outside market hours)"}


@app.get("/api/analytics/confluence-validation", dependencies=[Depends(require_api_key)])
async def confluence_validation_endpoint(days: int = 30):
    """Compare outcomes of confluent vs standalone signals."""
    from analytics.confluence_validation import compute_confluence_validation
    return await compute_confluence_validation(days=days)


@app.get("/api/analytics/shadow-validation", dependencies=[Depends(require_api_key)])
async def shadow_validation_endpoint(days: int = 5):
    """Compare server-side scanner signals vs TradingView webhook signals."""
    from analytics.confluence_validation import compute_shadow_validation
    return await compute_shadow_validation(days=days)


@app.get("/api/bias/{timeframe}")
async def get_bias_data(timeframe: str):
    """Get current bias for a specific timeframe"""
    timeframe_lower = timeframe.lower()
    if timeframe_lower == "summary":
        from api.bias import get_all_bias_indicators
        return await get_all_bias_indicators()
    if timeframe_lower == "tick":
        from api.bias import get_tick_bias
        return await get_tick_bias()
    if timeframe_lower == "composite":
        from api.bias import get_composite_bias
        return await get_composite_bias()
    if timeframe_lower == "factor-health":
        from api.bias import get_factor_health
        return await get_factor_health()
    if timeframe_lower == "health":
        from api.bias import get_pivot_health
        return await get_pivot_health()
    # Composite-system timeframes: read from the composite engine
    if timeframe_lower in {"intraday", "macro", "overall"}:
        try:
            from api.bias import get_composite_timeframes
            tf_data = await get_composite_timeframes()
            if timeframe_lower == "overall":
                return {
                    "level": tf_data.get("composite_bias", "NEUTRAL"),
                    "score": tf_data.get("composite_score", 0.0),
                    "data": {"confidence": tf_data.get("confidence")},
                    "updated_at": tf_data.get("timestamp"),
                }
            entry = (tf_data.get("timeframes") or {}).get(timeframe_lower)
            if entry:
                return {
                    "level": entry.get("bias_level", "NEUTRAL"),
                    "score": entry.get("sub_score", 0.0),
                    "data": {
                        "momentum": entry.get("momentum"),
                        "divergent": entry.get("divergent"),
                        "active_count": entry.get("active_count"),
                        "total_count": entry.get("total_count"),
                    },
                    "updated_at": tf_data.get("timestamp"),
                }
        except Exception as _ce:
            logger.warning("Composite timeframe lookup failed for %s: %s", timeframe_lower, _ce)
        return {"level": "NEUTRAL", "data": {}, "updated_at": None}

    if timeframe_lower not in {"daily", "weekly", "monthly", "cyclical"}:
        raise HTTPException(status_code=404, detail="Unknown bias timeframe")

    from database.redis_client import get_bias

    bias = await get_bias(timeframe.upper())
    if bias:
        return bias

    # Fallback: read from bias_history.json (populated by the scheduler)
    # Handles the window between deploys and the next scheduler run.
    try:
        import json as _json
        _hist = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "bias_history.json")
        with open(_hist) as _f:
            _history = _json.load(_f)
        _current = (_history.get(timeframe_lower) or {}).get("current") or {}
        if _current:
            return {
                "level": _current.get("level", "NEUTRAL"),
                "data": _current.get("details", {}),
                "updated_at": _current.get("timestamp"),
            }
    except Exception as _fe:
        logger.debug("bias_history fallback failed for %s: %s", timeframe_lower, _fe)

    return {"level": "NEUTRAL", "data": {}, "updated_at": None}

_HUB_DEFAULT_HOST = "pandoras-box-production.up.railway.app"


def _ws_refusal(websocket: WebSocket) -> str | None:
    """Why /ws must refuse this handshake, or None to accept it (R-IV.1554(c)1).

    The broadcast carries whole position rows, so it needs the signed-in session cookie,
    and the Origin must be the hub's own page: a browser sends the cookie on a cross-site
    WebSocket handshake too, and only the Origin check stops another site riding it.
    """
    from utils.session import COOKIE_NAME, verify_session
    host = os.environ.get("RAILWAY_PUBLIC_DOMAIN") or _HUB_DEFAULT_HOST
    if websocket.headers.get("origin") != f"https://{host}":
        return "origin"
    if not verify_session(websocket.cookies.get(COOKIE_NAME)):
        return "session"
    return None


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    """
    WebSocket endpoint for real-time signal updates
    Connects computer, laptop, and phone simultaneously
    """
    reason = _ws_refusal(websocket)
    if reason:
        logger.info("[ws] refused a connection: bad %s", reason)
        # Closing before accept answers the handshake with HTTP 403.
        await websocket.close(code=1008)
        return
    await manager.connect(websocket)
    logger.info(f"New WebSocket connection. Total: {len(manager.active_connections)}")
    
    try:
        while True:
            # Keep connection alive with ping/pong
            data = await websocket.receive_text()
            if data == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        manager.disconnect(websocket)
        logger.info(f"WebSocket disconnected. Remaining: {len(manager.active_connections)}")

# Import and include routers (webhook endpoints, API routes)
from webhooks.tradingview import router as webhook_router
from webhooks.circuit_breaker import router as circuit_breaker_router
from webhooks.whale import router as whale_webhook_router
from webhooks.footprint import router as footprint_webhook_router
from webhooks.hermes import router as hermes_webhook_router
from webhooks.pythia_events import router as pythia_webhook_router
from api.auth import router as auth_router
from api.bias_source_comparison import router as bias_comparison_router
from api.committee_history import router as committee_history_router
from api.uw_health import router as uw_health_router
from api.insider import router as insider_router
from api.briefing_store import router as briefing_store_router
from api.hydra import router as hydra_router
from api.positions import router as positions_router
from api.watchlist import router as watchlist_router
from api.bias import router as bias_router
from api.strategies import router as strategies_router
from api.cta import router as cta_router
from api.btc_signals import router as btc_signals_router
from api.flow import router as flow_router
from api.dollar_smile import router as dollar_smile_router
from api.sector_rotation import router as sector_rotation_router
from api.market_indicators import router as market_indicators_router
from api.hybrid_scanner import router as hybrid_scanner_router

from api.knowledgebase import router as knowledgebase_router
from api.dev_shadow import router as dev_shadow_router
from api.alerts import router as alerts_router
from api.uw_integration import router as uw_integration_router
from api.uw import router as uw_router
from api.analyzer import router as analyzer_router
from api.crypto_market import router as crypto_market_router
from api.redis_health import router as redis_health_router
from api.weekly_audit import router as weekly_audit_router
from analytics.api import analytics_router
from api.footprint_correlation import router as footprint_correlation_router
from api.portfolio import router as portfolio_router
from api.unified_positions import router as unified_positions_router
from api.trade_ideas import router as trade_ideas_router
from api.accept_flow import router as accept_flow_router
from api.committee_bridge import router as committee_bridge_router
from api.market_data import router as market_data_router
from api.confluence import router as confluence_router
from api.macro import router as macro_router
from api.macro_strip import router as macro_strip_router
from api.b9 import router as b9_router  # R-IV.1431: B9 global markets, live
from api.trip_wires import router as trip_wires_router
from api.sectors import router as sectors_router
from api.flow_summary import router as flow_summary_router
from api.flow_ingestion import router as flow_ingestion_router
from api.flow_radar import router as flow_radar_router
from api.darkpool_backfill_status import router as darkpool_backfill_status_router
from api.b2_cut_status import router as b2_cut_status_router
from api.uw_spend import router as uw_spend_router  # R-IV.1059(c)
from api.regime import router as regime_router
from api.catalyst_calendar import router as catalyst_router
from api.ticker_profile import router as ticker_profile_router
from api.trade_watchlist import router as trade_watchlist_router
from api.chronos import router as chronos_router
from api.mp import router as mp_router
from webhooks.mp_levels import router as mp_webhook_router
from api.signals import router as signals_router

app.include_router(webhook_router, prefix="/webhook", tags=["webhooks"])
app.include_router(circuit_breaker_router, prefix="/webhook", tags=["circuit-breaker"])
app.include_router(whale_webhook_router, prefix="/webhook", tags=["whale"])
app.include_router(footprint_webhook_router, prefix="/webhook", tags=["webhooks"])
app.include_router(hermes_webhook_router, prefix="/api", tags=["hermes"])
app.include_router(pythia_webhook_router, prefix="/api", tags=["pythia"])
app.include_router(auth_router, prefix="/api", tags=["auth"])  # /api/auth/login|logout|session
app.include_router(bias_comparison_router, prefix="/api", tags=["bias-comparison"])
app.include_router(committee_history_router, prefix="/api", tags=["committee-history"])
app.include_router(uw_health_router, prefix="/api", tags=["uw-health"])
app.include_router(insider_router, prefix="/api", tags=["insider-congress"])
app.include_router(briefing_store_router, prefix="/api", tags=["briefing"])
app.include_router(hydra_router, prefix="/api", tags=["hydra"])
app.include_router(positions_router, prefix="/api", tags=["positions"])
app.include_router(watchlist_router, prefix="/api", tags=["watchlist"])
app.include_router(bias_router, prefix="/api", tags=["bias"])
app.include_router(strategies_router, prefix="/api", tags=["strategies"])
app.include_router(cta_router, prefix="/api", tags=["cta"])
app.include_router(btc_signals_router, prefix="/api", tags=["btc-signals"])
app.include_router(flow_router, prefix="/api", tags=["options-flow"])
app.include_router(dollar_smile_router, prefix="/api", tags=["dollar-smile"])
app.include_router(sector_rotation_router, prefix="/api", tags=["sector-rotation"])
app.include_router(market_indicators_router, prefix="/api", tags=["market-indicators"])

app.include_router(hybrid_scanner_router, prefix="/api", tags=["hybrid-scanner"])
app.include_router(knowledgebase_router, prefix="/api", tags=["knowledgebase"])
app.include_router(dev_shadow_router, tags=["dev-shadow"])  # prefix="/api/dev" already in router
app.include_router(alerts_router, prefix="/api", tags=["alerts"])
app.include_router(uw_integration_router, prefix="/api", tags=["unusual-whales"])
app.include_router(uw_router, prefix="/api", tags=["unusual-whales"])
app.include_router(analyzer_router, prefix="/api", tags=["analyzer"])
app.include_router(crypto_market_router, prefix="/api", tags=["crypto-market"])
app.include_router(redis_health_router, prefix="/api", tags=["health"])
app.include_router(weekly_audit_router, prefix="/api", tags=["weekly-audit"])
app.include_router(analytics_router, prefix="/api/analytics", tags=["analytics"])
app.include_router(footprint_correlation_router, prefix="/api", tags=["footprint"])
app.include_router(portfolio_router, prefix="/api/portfolio", tags=["portfolio"])
app.include_router(unified_positions_router, prefix="/api", tags=["unified-positions"])
app.include_router(trade_ideas_router, prefix="/api", tags=["trade-ideas"])
app.include_router(accept_flow_router, prefix="/api", tags=["accept-flow"])
app.include_router(committee_bridge_router, prefix="/api", tags=["committee"])
app.include_router(market_data_router, prefix="/api", tags=["market-data"])
app.include_router(confluence_router, prefix="/api", tags=["confluence"])
app.include_router(macro_router, prefix="/api/macro", tags=["macro"])
app.include_router(macro_strip_router, prefix="/api", tags=["macro-strip"])
app.include_router(b9_router, prefix="/api", tags=["b9"])
app.include_router(trip_wires_router, prefix="/api", tags=["trip-wires"])
app.include_router(sectors_router, prefix="/api", tags=["sectors"])
app.include_router(flow_summary_router, prefix="/api", tags=["flow-summary"])
app.include_router(flow_radar_router, prefix="/api", tags=["flow-radar"])
app.include_router(darkpool_backfill_status_router, prefix="/api", tags=["darkpool-backfill"])
app.include_router(b2_cut_status_router, prefix="/api", tags=["b2-cut"])
app.include_router(uw_spend_router, prefix="/api", tags=["uw-spend"])
app.include_router(flow_ingestion_router, prefix="/api", tags=["uw-flow"])
app.include_router(regime_router, prefix="/api", tags=["regime"])
app.include_router(catalyst_router, prefix="/api", tags=["catalyst"])
app.include_router(ticker_profile_router, prefix="/api", tags=["ticker-profile"])
app.include_router(trade_watchlist_router, prefix="/api", tags=["trade-watchlist"])
app.include_router(chronos_router, prefix="/api", tags=["chronos"])
app.include_router(mp_router, prefix="/api", tags=["market-profile"])
app.include_router(mp_webhook_router, prefix="/webhook", tags=["market-profile"])
app.include_router(signals_router, prefix="/api", tags=["signals"])
from api.stable import router as stable_router
app.include_router(stable_router, prefix="/api", tags=["stable"])
from api.layout import router as layout_router
app.include_router(layout_router, prefix="/api", tags=["layout"])
from api.board_state import router as board_router
app.include_router(board_router, prefix="/api", tags=["board"])
from api.abacus import router as abacus_router  # R-IV.429 — /api/abacus/summary (stub)
app.include_router(abacus_router, prefix="/api", tags=["abacus"])
from api.position_watch import router as position_watch_router  # B2, R-IV.1209(f)
app.include_router(position_watch_router, prefix="/api", tags=["position-watch"])
from api.yield_curve import router as yield_curve_router  # B3, R-IV.1220(b)
app.include_router(yield_curve_router, prefix="/api", tags=["yield-curve"])
from api.event_strip import router as event_strip_router  # B4
app.include_router(event_strip_router, prefix="/api", tags=["event-strip"])
from api.fear_price import router as fear_price_router  # B5
app.include_router(fear_price_router, prefix="/api", tags=["fear-price"])
from api.crowd import router as crowd_router  # B6
app.include_router(crowd_router, prefix="/api", tags=["crowd"])
from api.phone_home import router as phone_home_router  # build 30, R-IV.1635(d)
app.include_router(phone_home_router, prefix="/api", tags=["phone"])
from api.phone_book import router as phone_book_router  # R-IV.1662: BOOK, signed in only
app.include_router(phone_book_router, prefix="/api", tags=["phone"])
from api.book_reality import router as book_reality_router  # B7 — flag OFF, R-IV.1239(e)4
app.include_router(book_reality_router, prefix="/api", tags=["book-reality"])
from api.regime_sections import router as regime_sections_router  # B8 §§2-5, R-IV.1246(b)
app.include_router(regime_sections_router, prefix="/api", tags=["regime-sections"])

# ─── MCP server (v1) ────────────────────────────────────────────────────
# Mounted as an isolated ASGI sub-app at /mcp/v1. CORS / bearer auth /
# rate limit / audit middleware are wrapped inside the sub-app so they
# never loosen the parent app. Tools register via @mcp_tool at import
# time inside hub_mcp.router. See backend/hub_mcp/README.md.
#
# The FastMCP lifespan is chained into the parent's lifespan above; the
# session-manager task group needs to be live before any request fires.
try:
    import time as _time
    from datetime import datetime as _datetime, timezone as _timezone

    # Captured at module import (≈ container/worker start) so /mcp/v1/health
    # can report uptime + a "deploy timestamp" without an extra system call.
    _HUB_MCP_START_MONOTONIC = _time.monotonic()
    _HUB_MCP_START_UTC = _datetime.now(_timezone.utc)

    # Register the health route BEFORE app.mount("/mcp/v1", ...) below.
    # Starlette iterates app.routes in registration order; a Mount registered
    # earlier swallows every path under its prefix, so a specific Route at
    # /mcp/v1/health declared after the mount returns 404. (Verified
    # empirically post-deploy 2026-05-24T22:30 UTC.) Register the Route
    # first, then the Mount.
    async def _mcp_asgi_self_check(target_app, method: str, path: str, host: str) -> dict:
        """Fire a real ASGI request at an MCP sub-app in-process and report
        what actually came back. Used so /mcp/v1/health can tell "discovery
        endpoint is broken" apart from "app didn't even start" — the 421
        incident on 2026-07-09 was invisible to the old health check because
        it only proved the parent app was up, never that FastMCP's own
        mounted routes were reachable."""
        status_holder: dict = {"code": None}
        body_buf = bytearray()
        scope = {
            "type": "http",
            "method": method,
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": b"",
            "root_path": "",
            "scheme": "https",
            "headers": [
                (b"host", host.encode("ascii")),
                (b"accept", b"application/json"),
            ],
            "client": ("127.0.0.1", 0),
            "server": (host, 443),
        }
        body_sent = {"v": False}

        async def receive():
            if not body_sent["v"]:
                body_sent["v"] = True
                return {"type": "http.request", "body": b"", "more_body": False}
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.start":
                status_holder["code"] = message["status"]
            elif message["type"] == "http.response.body":
                body_buf.extend(message.get("body", b""))

        try:
            await target_app(scope, receive, send)
        except Exception as e:
            return {"ok": False, "status": status_holder["code"], "error": f"{type(e).__name__}: {e}"}
        code = status_holder["code"]
        return {
            "ok": code is not None and code < 400,
            "status": code,
            "body_snippet": bytes(body_buf[:200]).decode("utf-8", "replace"),
        }

    @app.get("/mcp/v1/health", include_in_schema=False)
    async def _mcp_v1_health():
        # Unauthenticated by design — Nick needs to hit this from a browser
        # to tell "session stale" apart from "server down" without touching
        # an OAuth flow. See docs/operations/mcp-connection-guide.md § 1.
        uptime = int(_time.monotonic() - _HUB_MCP_START_MONOTONIC)

        from importlib.metadata import version as _pkg_version, PackageNotFoundError

        versions: dict = {}
        for _pkg_name in ("fastmcp", "mcp"):
            try:
                versions[_pkg_name] = _pkg_version(_pkg_name)
            except PackageNotFoundError:
                versions[_pkg_name] = "not installed"
            except Exception as e:
                versions[_pkg_name] = f"lookup error: {e}"

        public_host = os.environ.get("RAILWAY_PUBLIC_DOMAIN") or "pandoras-box-production.up.railway.app"
        discovery_check = await _mcp_asgi_self_check(
            _fastmcp_inner, "GET", "/.well-known/oauth-authorization-server", public_host
        )

        status = "ok" if discovery_check.get("ok") else "degraded"
        return {
            "status": status,
            "service": "mcp/v1",
            "uptime_seconds": uptime,
            "deployed_at": _HUB_MCP_START_UTC.isoformat(),
            "worker_id": f"pid-{os.getpid()}",
            "version": (os.environ.get("RAILWAY_GIT_COMMIT_SHA") or "unknown")[:7],
            "package_versions": versions,
            "discovery_self_check": discovery_check,
        }
    logger.info("✅ /mcp/v1/health endpoint registered")

    from hub_mcp.router import mcp_app, fastmcp_app as _fastmcp_inner
    app.mount("/mcp/v1", mcp_app)
    logger.info("✅ MCP v1 server mounted at /mcp/v1")

    # ─── OAuth discovery + DCR at the DOMAIN ROOT ────────────────────────
    # Claude.ai's MCP connector and RFC 8414 expect these endpoints at the
    # host root, but FastMCP serves them under /mcp/v1/.well-known/* (its
    # mount prefix). These handlers forward each root request to the
    # unwrapped FastMCP starlette app via ASGI scope rewriting.
    #
    # The receive callable returns http.disconnect immediately after the
    # first body chunk — the inner app reads the body once and sends a
    # complete response; further receive() calls (if any) signal end of
    # the request cleanly. (An earlier version blocked on a fresh
    # asyncio.Event().wait() that was never .set(), which hung the
    # request worker on the new endpoints. Don't reintroduce that.)
    from fastapi import Request
    from fastapi.responses import Response as FastResponse

    async def _forward_to_fastmcp(request: Request, target_path: str) -> FastResponse:
        """Proxy a request from the parent app to the mounted FastMCP sub-app
        by manipulating the ASGI scope. Bypasses the middleware chain in
        mcp_app — these discovery / DCR endpoints are unauthenticated by
        design (clients hit them before they have any credentials).
        """
        body = await request.body()

        scope = dict(request.scope)
        scope["path"] = target_path
        scope["raw_path"] = target_path.encode("ascii")
        scope["root_path"] = ""

        body_sent = {"v": False}

        async def receive():
            if not body_sent["v"]:
                body_sent["v"] = True
                return {"type": "http.request", "body": body, "more_body": False}
            return {"type": "http.disconnect"}

        status_holder = {"code": 0}
        headers_holder: list = []
        body_buf = bytearray()

        async def send(message):
            t = message.get("type")
            if t == "http.response.start":
                status_holder["code"] = message["status"]
                headers_holder[:] = message.get("headers", [])
            elif t == "http.response.body":
                body_buf.extend(message.get("body", b""))

        await _fastmcp_inner(scope, receive, send)

        out_headers: dict[str, str] = {}
        for k, v in headers_holder:
            name = k.decode("latin-1")
            if name.lower() == "content-length":
                # Let Starlette recompute
                continue
            out_headers[name] = v.decode("latin-1")

        return FastResponse(
            content=bytes(body_buf),
            status_code=status_holder["code"] or 500,
            headers=out_headers,
        )

    @app.get("/.well-known/oauth-authorization-server", include_in_schema=False)
    async def _oauth_authz_metadata_root(request: Request):
        return await _forward_to_fastmcp(
            request, "/.well-known/oauth-authorization-server"
        )

    @app.get("/.well-known/oauth-authorization-server/mcp/v1", include_in_schema=False)
    async def _oauth_authz_metadata_rfc8414(request: Request):
        # RFC 8414 path-suffix form (for issuers with a path component).
        return await _forward_to_fastmcp(
            request, "/.well-known/oauth-authorization-server"
        )

    @app.get("/.well-known/oauth-protected-resource", include_in_schema=False)
    @app.get("/.well-known/oauth-protected-resource/mcp/v1", include_in_schema=False)
    async def _oauth_protected_resource_root(request: Request):
        return await _forward_to_fastmcp(
            request, "/.well-known/oauth-protected-resource/mcp/v1/"
        )

    @app.post("/register", include_in_schema=False)
    async def _dcr_register_root(request: Request):
        return await _forward_to_fastmcp(request, "/register")

    # ─── /mcp/v1 (no trailing slash) — avoid the FastAPI mount 307 ───
    # Claude.ai's connector uses the OAuth `issuer` URL (".../mcp/v1" without
    # trailing slash) as the MCP endpoint and POSTs there. FastAPI's mount at
    # /mcp/v1 normally 307-redirects to /mcp/v1/, which Claude.ai does not
    # follow on POST. This explicit handler bypasses the redirect by
    # forwarding the request directly to the wrapped MCP ASGI app
    # (mcp_app — the full CORS+RateLimit+Audit chain wrapping FastMCP).

    async def _forward_to_mcp_app(request: Request) -> FastResponse:
        body = await request.body()

        scope = dict(request.scope)
        # The mounted mcp_app expects to see paths relative to its mount
        # point, i.e. "/" for the protocol root.
        scope["path"] = "/"
        scope["raw_path"] = b"/"
        scope["root_path"] = "/mcp/v1"

        body_sent = {"v": False}

        async def receive():
            if not body_sent["v"]:
                body_sent["v"] = True
                return {"type": "http.request", "body": body, "more_body": False}
            return {"type": "http.disconnect"}

        status_holder = {"code": 0}
        headers_holder: list = []
        body_buf = bytearray()

        async def send(message):
            t = message.get("type")
            if t == "http.response.start":
                status_holder["code"] = message["status"]
                headers_holder[:] = message.get("headers", [])
            elif t == "http.response.body":
                body_buf.extend(message.get("body", b""))

        await mcp_app(scope, receive, send)

        out_headers: dict[str, str] = {}
        for k, v in headers_holder:
            name = k.decode("latin-1")
            if name.lower() == "content-length":
                continue
            out_headers[name] = v.decode("latin-1")

        return FastResponse(
            content=bytes(body_buf),
            status_code=status_holder["code"] or 500,
            headers=out_headers,
        )

    @app.api_route(
        "/mcp/v1",
        methods=["GET", "POST", "DELETE"],
        include_in_schema=False,
    )
    async def _mcp_v1_no_slash(request: Request):
        return await _forward_to_mcp_app(request)

    logger.info(
        "✅ MCP OAuth discovery + DCR exposed at domain root for Claude.ai; "
        "/mcp/v1 (no slash) explicit handler installed"
    )
except Exception as exc:
    logger.error(f"❌ MCP v1 server failed to mount: {exc}", exc_info=True)

# Serve frontend static files
# Multiple path resolution strategies for different deployment environments
possible_paths = [
    os.path.join(os.path.dirname(__file__), "..", "frontend"),  # Running from backend/
    os.path.join(os.getcwd(), "..", "frontend"),  # CWD is backend/
    os.path.join(os.getcwd(), "frontend"),  # CWD is root
    "/app/frontend",  # Railway absolute path
]

frontend_path = None
for path in possible_paths:
    if os.path.exists(path) and os.path.isdir(path):
        frontend_path = os.path.abspath(path)
        logger.info(f"✅ Frontend found at: {frontend_path}")
        break

if frontend_path:
    # THE FLIP (2026-07-13, c4 of dashboard-rebuild-v2 brief): /app now serves
    # v2 ("Judgment Layer"); the old layout moves to /app/legacy for a 7-day
    # parallel-run window before a removal commit retires it (~2026-07-20).
    # R-IV.1601(d), build 15: THE PAGE THAT CARRIES THE PHONE'S PINS IS NEVER STORED.
    # `no-cache` (the _revalidate_html default) lets a browser keep the page and revalidate it,
    # and a phone that resumes a page from memory never asks at all: on 12-05 Nick's phone showed
    # a copy days out of date. `no-store` keeps the page out of every cache, the back/forward
    # cache of most browsers included, so a resumed or reopened /app is fetched fresh. The page
    # is about 27 KB; the assets it pins keep their own caching, since their URLs change with them.
    _APP_PAGE_HEADERS = {"Cache-Control": "no-store"}

    @app.get("/app", response_class=FileResponse)
    async def serve_frontend():
        """Serve the v2 dashboard (flipped 2026-07-13; was legacy index.html)"""
        return FileResponse(os.path.join(frontend_path, "v2.html"), headers=_APP_PAGE_HEADERS)

    # /app/v2 kept as a redundant alias post-flip (harmless; avoids breaking
    # any bookmarked/shared links). MUST stay declared before the /app/{mode}
    # catch-all so it isn't swallowed and served the legacy index.html.
    # The same page, so the same header (build 15).
    @app.get("/app/v2", response_class=FileResponse)
    async def serve_frontend_v2():
        """Serve the v2 dashboard shell (alias of /app post-flip)."""
        return FileResponse(os.path.join(frontend_path, "v2.html"), headers=_APP_PAGE_HEADERS)

    @app.get("/v2.js", response_class=FileResponse)
    async def serve_v2_js():
        return FileResponse(os.path.join(frontend_path, "v2.js"))

    @app.get("/v2.css", response_class=FileResponse)
    async def serve_v2_css():
        return FileResponse(os.path.join(frontend_path, "v2.css"))

    # ── S-6 Stater Swap v2 (C2 Cockpit Grid). These MUST be declared BEFORE the
    # /app/{mode} catch-all below, or /app/stater is swallowed and served the
    # legacy index.html (the FastAPI static-before-parameter ordering rule).
    @app.get("/app/stater", response_class=FileResponse)
    async def serve_stater():
        """Serve the Stater Swap v2 crypto cockpit (S-6)."""
        return FileResponse(os.path.join(frontend_path, "stater.html"))

    @app.get("/stater.css", response_class=FileResponse)
    async def serve_stater_css():
        return FileResponse(os.path.join(frontend_path, "stater.css"))

    @app.get("/stater.js", response_class=FileResponse)
    async def serve_stater_js():
        return FileResponse(os.path.join(frontend_path, "stater.js"))

    # ── Abacus v2 (R-IV.429). Declared BEFORE the /app/{mode} catch-all, like /app/stater.
    # Served at /app/abacus while its data is mock. /app/analytics stays the legacy page
    # until the replacement is live; the tab is repointed then (R-IV.413(a)).
    @app.get("/app/abacus", response_class=FileResponse)
    async def serve_abacus():
        """Serve the Abacus v2 page (mock-bannered until its sources land)."""
        return FileResponse(os.path.join(frontend_path, "abacus.html"))

    @app.get("/abacus.css", response_class=FileResponse)
    async def serve_abacus_css():
        return FileResponse(os.path.join(frontend_path, "abacus.css"))

    @app.get("/app/{mode}", response_class=FileResponse)
    async def serve_frontend_mode(mode: str):
        """Serve legacy frontend for SPA client-side routes, including
        /app/legacy (post-flip retention window) and pre-existing deep links
        like /app/crypto, /app/hub."""
        return FileResponse(os.path.join(frontend_path, "index.html"))
    
    @app.get("/knowledgebase", response_class=FileResponse)
    async def serve_knowledgebase():
        """Serve the knowledgebase page"""
        return FileResponse(os.path.join(frontend_path, "knowledgebase.html"))

    @app.get("/dev/shadow-3-10", response_class=FileResponse)
    async def serve_shadow_3_10():
        """Serve the 3-10 shadow-mode dev view. No nav link — direct URL only."""
        return FileResponse(os.path.join(frontend_path, "shadow_3_10.html"))
    
    @app.get("/app.js", response_class=FileResponse)
    async def serve_app_js():
        return FileResponse(os.path.join(frontend_path, "app.js"))

    @app.get("/cockpit.js", response_class=FileResponse)
    async def serve_cockpit_js():
        return FileResponse(os.path.join(frontend_path, "cockpit.js"))

    @app.get("/laboratory.js", response_class=FileResponse)
    async def serve_laboratory_js():
        return FileResponse(os.path.join(frontend_path, "laboratory.js"))

    @app.get("/knowledgebase.js", response_class=FileResponse)
    async def serve_knowledgebase_js():
        return FileResponse(os.path.join(frontend_path, "knowledgebase.js"))
    
    @app.get("/styles.css", response_class=FileResponse)
    async def serve_styles():
        return FileResponse(os.path.join(frontend_path, "styles.css"))
    
    @app.get("/manifest.json", response_class=FileResponse)
    async def serve_manifest():
        # R-IV.1601(d), build 15: it had no Cache-Control at all (heuristic freshness); a home-screen
        # icon reads it, so it is revalidated before use. It is JSON, so _revalidate_html never saw it.
        return FileResponse(os.path.join(frontend_path, "manifest.json"), headers={"Cache-Control": "no-cache"})

    @app.get("/favicon.ico", response_class=FileResponse)
    async def serve_favicon():
        favicon_path = os.path.join(frontend_path, "favicon.ico")
        if os.path.exists(favicon_path):
            return FileResponse(favicon_path)
        return Response(status_code=204)

    @app.get("/icon-192.png", response_class=FileResponse)
    async def serve_icon_192():
        return FileResponse(os.path.join(frontend_path, "icon-192.png"), media_type="image/png")

    @app.get("/icon-512.png", response_class=FileResponse)
    async def serve_icon_512():
        return FileResponse(os.path.join(frontend_path, "icon-512.png"), media_type="image/png")
    
    # Mount frontend assets directory (images, etc.)
    assets_path = os.path.join(frontend_path, "assets")
    if os.path.exists(assets_path):
        app.mount("/assets", StaticFiles(directory=assets_path), name="frontend-assets")
        logger.info(f"✅ Frontend assets mounted from: {assets_path}")
else:
    logger.warning("⚠️ Frontend directory not found. Tried paths:")
    for path in possible_paths:
        logger.warning(f"  - {path}")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=8000,
        reload=True,
        log_level="info",
    )
