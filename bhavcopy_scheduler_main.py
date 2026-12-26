# bhavcopy_scheduler_main.py
#
# Central scheduler. Runs ONCE per cycle, where a cycle spans AMH/BMH
# together (16:00 IST through 09:00 IST the next calendar day),
# orchestrating the full 10-step Execution Flow:
#
#   1. Scheduler Runner        -- this file's own once-per-cycle loop +
#                                  maintenance_status ON.
#   2. Daily Bhav Copy Runner     -- runners/price_actions/bhav_copy_d_unadjusted_price_runner.py
#   3. Corporate Action Runner    -- runners/price_actions/corporate_actions_runner.py
#   4. Price Adjustment Runner    -- runners/price_actions/bhav_copy_d_price_adjustment_runner.py
#   5. Weekly Bhav Copy Runner    -- runners/price_actions/bhav_copy_w_runner.py
#   6. Monthly Bhav Copy Runner   -- runners/price_actions/bhav_copy_m_runner.py
#   7. Indicators Registry Update -- this file's own _activate_indicators().
#   8. Indicator Runner Loop      -- this file's own _run_indicator(),
#                                     called once per activated indicator
#                                     in a plain sequential loop (no
#                                     threads), via the per-indicator
#                                     runner modules under runners/technicals/.
#   9. Maintenance Status Reset   -- this file's own check_and_process()
#                                     finally block.
#  10. Summary Printer            -- this file's own print_summary().
#
# BLIND-UPSERT REDESIGN 2026-09-06 -- Sashikant's own direction: pull the
# "should this runner even run" decision entirely OUT of each runner and
# into this file, so every runner module becomes a pure "fetch this
# range for this exchange, compute, upsert" executor with NO freshness
# check and NO internal per-exchange loop of its own (STEPS 2-6; STEP 7/8
# stay the exceptions described below, since indicators are not
# exchange-scoped in the schema). This replaces the 2026-08-30 design's
# per-runner is_fresh_through()/get_metadata_freshness()/_is_source_fresh()
# calls, each of which independently decided skip-vs-run against its OWN
# table. That per-step design happened to be robust to a mid-chain
# failure (a runner whose own target table never advanced would just keep
# retrying every cycle, regardless of what upstream did) but spread the
# actual "run or not" decision across half a dozen modules. The new
# design centralizes that decision here, and recovers the same
# retry-safety for STEP 4/5/6/7 the OLD design had for free, by checking
# each step's OWN target's freshness explicitly (see _own_target_stale()
# and _activate_indicators()) rather than relying purely on the shared
# per-exchange bhav-copy gap signal.
#
# NEW VARIABLES, this cycle's own state (computed once per cycle in
# check_and_process(), threaded explicitly into every runner call rather
# than each runner recomputing its own idea of "now"):
#   - DEFAULT_START_DATE  -- 2024-01-01, constant. The one backfill
#     anchor every full-recompute step (4/5/6/7/8) is blindly told to
#     start from -- no runner discovers this itself anymore.
#   - ceiling_date        -- unchanged concept from the 2026-08-30 design:
#     the latest CALENDAR date whose bhav copy could plausibly already be
#     published (today if AMH, yesterday if BMH). A raw calendar date --
#     may land on a weekend or a holiday.
#   - LATEST_TRADE_DATE   -- NEW. ceiling_date walked backward (via
#     core/trading_calendar.py's already-existing, already-holiday-aware
#     compute_trading_date_range(), one trading day) until it lands on an
#     actual trading session -- a weekday that is not an exchange
#     holiday. This is the single date every step's own recompute range
#     ends at, and every freshness comparison is measured against. Fixes
#     a real bug in the 2026-08-30 design: that design's per-*d-indicator
#     freshness check compared bhav_copy_adjusted_metadata against the
#     raw ceiling_date directly, which is never satisfiable on a cycle
#     that happens to run on a weekend (no bhavcopy will ever exist for
#     a Saturday/Sunday) -- daily indicators sat needlessly skipped every
#     time the scheduler happened to run on a non-trading day, even with
#     nothing genuinely missing.
#   - freshness[exchange] -- MAX(trade_date) from bhav_copy_metadata,
#     SUCCESS rows only, PER EXCHANGE (not combined). Combining both
#     exchanges into one MAX(), as the prior design's
#     get_latest_success_date_overall() did, is itself a latent bug: if
#     one exchange ever lagged the other, the combined MAX would still
#     advance from the exchange that's current, silently leaving the
#     lagging exchange's own gap unrevisited forever. Per-exchange
#     freshness closes that.
#   - gap[exchange]       -- freshness[exchange] is None, or is behind
#     LATEST_TRADE_DATE. True means this exchange has new data to catch
#     up on; drives STEP 2/3's skip-vs-run per exchange directly, and
#     STEP 4/5/6's skip-vs-run together with that step's own target
#     freshness (see _own_target_stale()).
#
# WINDOW CLOSE TIME REVERTED TO 09:00 IST -- the 2026-08-30 redesign had
# widened this to 15:30 specifically to widen how late a missed AMH could
# still be caught up same-cycle. Sashikant's own confirmed intent this
# pass: AMH (16:00-23:59) / BMH (00:00-09:00) are the two sessions, full
# stop -- whichever one the machine happens to be on for is the cycle
# that runs. This is a deliberate narrowing back to the original spec,
# not an oversight.
#
# STEP 2/3 KEEP AN INCREMENTAL WINDOW, STEP 4/5/6/7/8 DO NOT -- per
# exchange, STEP 2 (raw bhav copy) and STEP 3 (corporate actions) are
# still bounded to [freshness[exchange]+1 (or DEFAULT_START_DATE if
# freshness[exchange] is None), LATEST_TRADE_DATE] -- there is no reason
# to re-download years of raw bhav copy or re-request the full corporate
# actions history every single cycle. STEP 3 specifically no longer
# re-requests the FULL [DEFAULT_START_DATE, LATEST_TRADE_DATE] window on
# every run the way the 2026-08-30 design did (that was there to catch a
# corporate action amended after the fact, or a late cross-exchange
# match) -- Sashikant's own confirmed call: corporate actions involve no
# computation of their own, so an amendment landing outside this cycle's
# incremental window is an accepted trade-off, not a regression to work
# around here. STEP 4 (price adjustment), STEP 5/6 (weekly/monthly
# rollup), and STEP 7/8 (indicators) all remain ALWAYS a full blind
# recompute over [DEFAULT_START_DATE, LATEST_TRADE_DATE] whenever they
# run at all -- a later corporate action can retroactively change
# history, so anything less than a full recompute there risks leaving
# stale values behind. STEP 5/6 additionally now compute the CURRENT,
# still-open week/month too (bounded to LATEST_TRADE_DATE, not the
# period's own natural end) -- Sashikant's own confirmed call -- see
# core/rollup/rollup_runner.py's own header for the mechanics.
#
# STEP 7 IS NOT GATED ON gap[] AT ALL -- indicators_registry /
# indicators_workbook_metadata (IWM) have exactly one row per
# indicator_id, no exchange column (Sashikant's own confirmed call: no
# schema change here). An indicator activates purely on its OWN IWM row:
# latest_trade_date IS NULL (never completed a run) or behind
# LATEST_TRADE_DATE -- see _activate_indicators() below. This is
# deliberately independent of gap[] -- an indicator whose own workbook
# fell behind for any reason (a previous run's failure, most commonly)
# re-activates on its own terms, even on a cycle where neither exchange's
# raw bhav copy brought anything new.
#
# STEP 8 UNCHANGED IN SHAPE -- each indicator runner module already does
# a full blind recompute of BOTH exchanges together (loops EXCHANGES
# internally) with no freshness check of its own; the only change here is
# what date window gets passed in (DEFAULT_START_DATE/LATEST_TRADE_DATE,
# not the old propagated STEP 2 range).
#
# ORIGINAL HEADER, retained for history (2026-08-30 redesign -- the
# once-per-cycle mechanism, the state file, the module split, and the
# maintenance-mode bracketing are ALL unchanged by this pass):
#
# ONCE-PER-CYCLE 2026-08-30 (sixth pass) -- the scheduler used to just
# check "am I inside the window?" every CHECK_INTERVAL_SECONDS and run
# check_and_process() every single time it was, for as long as the
# window stayed open. Confirmed with Sashikant: the scheduler should run
# EXACTLY ONCE per cycle, whenever it first gets the chance -- if the
# machine was on for AMH, that's the run; if it was off for AMH and only
# turned on partway through BMH, THAT'S the run instead, catching up on
# however many days were missed (STEP 2's own date-range logic already
# bridges multi-day gaps automatically, unaffected by this change). A
# cycle is identified by the calendar date of its own 16:00 AMH start;
# "have I already run THIS cycle" was originally tracked in a small
# local state file (SCHEDULER_STATE_FILE_PATH) -- not the DB --
# specifically so it survives the whole process restarting, without
# needing a Liquibase migration coordinated with the Java app for
# something this scheduler-internal.
#
# TMT-MDL-BUG-0002 (2026-09-22) -- that file-based reasoning held for a
# bare-metal/systemd restart, but not for a Docker redeploy: the
# mdl-scheduler container's app directory is baked into the image at
# `docker build` time and is NOT a mounted volume, so replacing the
# container (any deploy that rebuilds the image) silently wiped the
# file, and a fresh container -- having no memory of a cycle that
# already completed earlier that same evening -- started a whole
# redundant second cycle. Moved this one piece of state into the
# existing maintenance_status singleton row instead (Sashikant's own
# call, in preference to relocating the file into an already-mounted
# directory) -- see migration 017.01.00, get_scheduler_cycle_state()/
# set_scheduler_last_cycle_completed_at()/set_scheduler_next_run_at()
# in core/stock_universe/persistence.py, and _cycle_id_for()/
# _load_last_completed_cycle_id()/_save_last_completed_cycle_id()/
# _update_scheduler_next_run_at() and run()'s own loop below for the
# mechanics. scheduler_next_run_at is deliberately updated from EVERY
# sleep branch in that loop, including the failed-cycle retry one, not
# just the successful-cycle one -- see set_scheduler_next_run_at()'s
# own docstring for why.
#
# MODULARIZED 2026-08-30 (fifth pass) -- STEPS 2-6 used to be one shared
# module (runners/price_actions/bhavcopy_listener.py's own
# check_and_process()) covering all five steps together. Split into five
# single-purpose runner modules, one per algo step (Sashikant's own
# "modularize, clean code/SOLID" direction) -- this file calls each one
# directly in sequence itself. bhavcopy_listener.py and
# bhav_copy_d_loader.py are both retired -- see _to_delete/.
#
# MAINTENANCE MODE: unchanged by either rewrite -- the WHOLE cycle is
# bracketed. Set True at the very start of check_and_process(), ALWAYS
# cleared back to False in a finally block regardless of how the cycle
# ends.
#
# Run manually for testing/development (single check-and-process cycle,
# ignores the active-window gate below):
#   python bhavcopy_scheduler_main.py --once
#
# Real, ongoing usage (no args):
#   python bhavcopy_scheduler_main.py
#
# IST is a FIXED UTC+5:30 offset with no DST -- exact for IST
# specifically, no zoneinfo/tzdata dependency needed.
#
# CHECK INTERVAL: kept at 15 minutes, but only used to RETRY a cycle that
# failed to even get started (auth/maintenance-mode failure) -- a cycle
# that ran successfully sleeps all the way until the NEXT cycle's own
# 16:00 open, not 15 minutes later.

import argparse
import concurrent.futures
import gc
import sys
import time
from datetime import date, datetime, timedelta, timezone
from datetime import time as dtime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.env_validator import load_and_validate_env, EnvValidationError
from core.logging_setup import start_run_logging
from core.db_client import get_connection, DbConnectionError
from core.indicators.persistence import (
    fetch_iwm_freshness, activate_indicator, deactivate_indicator, IndicatorsPersistenceError,
)
from core.stock_universe.persistence import (
    set_scheduler_running, is_enrichment_running, clear_scheduler_lock_at_startup,
    get_scheduler_cycle_state, set_scheduler_last_cycle_completed_at, set_scheduler_next_run_at,
    StockUniversePersistenceError,
)
from core.rollup.rollup_persistence import get_metadata_freshness, RollupPersistenceError
from core.recompute import mode as recompute_mode
from core.recompute import queue as recompute_queue
from core.trading_calendar import compute_trading_date_range, TradingCalendarError
from core.date_format import fmt_date, fmt_datetime
from core.corporate_actions.corporate_actions_persistence import (
    earliest_unrecovered_failure, CorporateActionsPersistenceError,
)
from core.bcs_signal import notify_cycle_finished  # TMT-MDL-US-0007: tells the MF scheduler BCS is done
from core.scan_snapshot import scan_snapshot  # TMT-US-0055: STEP 9, the scanners' latest-indicators snapshot
from core import auth_client
from runners.price_actions import (
    bhav_copy_d_unadjusted_price_runner, corporate_actions_runner,
    bhav_copy_d_price_adjustment_runner, bhav_copy_w_runner, bhav_copy_m_runner,
)
from runners.technicals import rsi14d_runner, rsi14w_runner, rsi14m_runner, ma9_runner, ma50_runner, ma200_runner

import logging

logger = logging.getLogger("bhavcopy_scheduler_main")

IST = timezone(timedelta(hours=5, minutes=30))

# Active window: 16:00 IST (AMH start) through 09:00 IST the next
# calendar day (BMH end) -- reverted to the original 09:00 close (see
# this file's own header, "WINDOW CLOSE TIME REVERTED").
# MOVED 2026-11-06 from 16:00 to 17:00 (Sashikant): the exchanges publish around 16:30-16:45 and he wants TMT
# synced by the time he is back from office (~20:00); a cycle takes ~2 h. A later publish is still handled
# by the wait-for-the-file retry (TMT-MDL-BUG-0009).
WINDOW_START_HOUR_IST = 17
WINDOW_END_HOUR_IST = 9
WINDOW_END_MINUTE_IST = 0

CHECK_INTERVAL_SECONDS = 900

# TMT-MDL-BUG-0009 (05-Nov-2026) -- a cycle is only COMPLETE once the latest trade date's bhav copy is in
# for every exchange. Until then STEP 2 loads whatever is published, the cycle stops before STEP 3 (no
# heavy recompute on yesterday's data) and is retried every CHECK_INTERVAL_SECONDS. From this BMH time on,
# the cycle stops waiting and runs with what it has, so it still finishes before the 09:00 window close.
LAST_CHANCE_HOUR_IST = 6

EXCHANGES = ["NSE", "BSE"]

# The one backfill anchor every full-recompute step blindly starts from
# -- see this file's own header, "NEW VARIABLES".
DEFAULT_START_DATE = date(2024, 1, 1)

# STOCK UNIVERSE READINESS GATE (2026-09-11, FIXED 2026-09-13) --
# confirmed with Sashikant: before this scheduler ever enters STEP 1's
# AMH/BMH cycle logic, it must first confirm the stock universe has
# been fully enriched at least once in this environment. That means
# TWO things, both checked by _stock_universe_ready(): every required
# (data_source, segment) row in stock_universe_metadata is
# status='success' (written the moment the RAW CSV upload/parse
# succeeds), AND the separate stock_universe_update_listener.py
# process's own enrichment pass over that exact batch has actually
# FINISHED (its stock_universe_enrichment_run cursor has caught up) --
# the first condition alone was the original 2026-09-11 gate, and was
# found 2026-09-13 to fire far too early, since raw upload success and
# "enrichment listener is done" can be up to ~175 minutes apart (see
# _stock_universe_ready's own docstring for the full mechanics). No
# coupling exists between the two processes beyond reading the same
# tables the listener writes, so on a brand-new environment this
# scheduler could otherwise race ahead of stock universe enrichment and
# run STEP 2 onward against an empty/partial/still-enriching universe.
# Checked exactly ONCE at process startup (not re-checked every cycle)
# -- see _wait_for_stock_universe_ready().
REQUIRED_STOCK_UNIVERSE_SOURCES = [
    ("nse_data", "CASH"),
    ("nse_sme_data", "CASH"),
    ("bse_data", "CASH"),
    ("bse_sme_data", "CASH"),
    ("nse_fno_data", "FO"),
]

# indicator_id -> its own runner module's run(conn, indicator_id,
# start_date, end_date) function -- STEP 8's per-indicator dispatch.
# TMT-MDL-US-0005-003: indicators that take mode_of_recompute -> their step in core/recompute/mode.py.
MODE_OF_RECOMPUTE_STEP_BY_INDICATOR = {
    "rsi14d": recompute_mode.RSI14D,
    "rsi14w": recompute_mode.RSI14W,
    "rsi14m": recompute_mode.RSI14M,
    # TMT-MDL-US-0005-004: moving averages, one setting per timeframe
    "ma9d": recompute_mode.MA_DAILY, "ma50d": recompute_mode.MA_DAILY, "ma200d": recompute_mode.MA_DAILY,
    "ma9w": recompute_mode.MA_WEEKLY, "ma50w": recompute_mode.MA_WEEKLY, "ma200w": recompute_mode.MA_WEEKLY,
    "ma9m": recompute_mode.MA_MONTHLY, "ma50m": recompute_mode.MA_MONTHLY, "ma200m": recompute_mode.MA_MONTHLY,
}

RUNNERS = {
    "rsi14d": rsi14d_runner.run,
    "rsi14w": rsi14w_runner.run,
    "rsi14m": rsi14m_runner.run,
    "ma9d": ma9_runner.run, "ma9w": ma9_runner.run, "ma9m": ma9_runner.run,
    "ma50d": ma50_runner.run, "ma50w": ma50_runner.run, "ma50m": ma50_runner.run,
    "ma200d": ma200_runner.run, "ma200w": ma200_runner.run, "ma200m": ma200_runner.run,
}


def _hour_label(hour):
    """17 -> '5:00 PM', 9 -> '9:00 AM'."""
    return f"{(hour - 1) % 12 + 1}:00 {'AM' if hour < 12 else 'PM'}"


def _cycle_id_for(now):
    """
    The date identifying which cycle `now` falls in -- the calendar date
    of that cycle's OWN WINDOW_START_HOUR_IST (17:00) AMH start -- or None if `now` isn't inside
    any cycle window at all (the dead zone between this morning's 09:00
    BMH close and today's 17:00 AMH open).
    """
    t = now.time()
    if t >= dtime(WINDOW_START_HOUR_IST, 0):
        return now.date()
    if t < dtime(WINDOW_END_HOUR_IST, WINDOW_END_MINUTE_IST):
        return now.date() - timedelta(days=1)
    return None


def _seconds_until_next_window_open(now):
    """Seconds until the next upcoming WINDOW_START_HOUR_IST (17:00 IST), strictly after `now`."""
    next_open = now.replace(hour=WINDOW_START_HOUR_IST, minute=0, second=0, microsecond=0)
    if next_open <= now:
        next_open += timedelta(days=1)
    return max((next_open - now).total_seconds(), 0)


def _load_last_completed_cycle_id(env_values):
    """
    TMT-MDL-BUG-0002 (2026-09-22) -- replaces the old local-JSON-file
    version of this function. Reads scheduler_last_cycle_completed_at
    from the maintenance_status DB row (see get_scheduler_cycle_state())
    and derives that cycle's own cycle_id from it via _cycle_id_for(),
    the same date-of-the-cycle's-own-AMH-start identity the file
    used to store directly -- valid because a cycle's completion always
    falls inside that same cycle's own window.

    Returns None if the scheduler has never completed a cycle yet, OR
    if the DB can't be reached right now -- deliberately fail-soft here
    (same as the old file's FileNotFoundError/corrupt-JSON handling),
    logging a warning rather than crashing startup, since worst case a
    transient failure here just means today's cycle runs once more than
    strictly necessary, not that it's skipped.
    """
    try:
        conn = get_connection(env_values)
        try:
            last_completed_at, _ = get_scheduler_cycle_state(conn)
        finally:
            conn.close()
    except (DbConnectionError, StockUniversePersistenceError) as e:
        logger.warning(f"  [WARN] Could not read scheduler cycle state from the DB: {e} -- "
              f"treating as no prior completed cycle on record.")
        return None
    if last_completed_at is None:
        return None
    return _cycle_id_for(last_completed_at)


def _save_last_completed_cycle_id(env_values, cycle_id):
    """
    TMT-MDL-BUG-0002 (2026-09-22) -- DB-backed replacement for the old
    file write. Only ever called from run()'s success branch (mirroring
    the old call site exactly) with the timestamp of the moment the
    cycle actually finished -- NOT cycle_id itself, since the column is
    a TIMESTAMP (scheduler_last_cycle_completed_at), not a DATE; the
    caller reconstructs cycle_id back out of it via _cycle_id_for() the
    next time _load_last_completed_cycle_id() runs.

    A write failure here is logged, not raised -- same "if this process
    restarts before the next cycle, it may re-run this one" tradeoff the
    old file version accepted, now just DB-flavored instead of disk-
    flavored.
    """
    try:
        conn = get_connection(env_values)
        try:
            set_scheduler_last_cycle_completed_at(conn, datetime.now(IST))
        finally:
            conn.close()
    except (DbConnectionError, StockUniversePersistenceError) as e:
        logger.warning(f"  [WARN] Could not persist scheduler cycle completion to the DB: {e} -- "
              f"if this process restarts before the next cycle, it may re-run this one.")


def _update_scheduler_next_run_at(env_values, next_run_at):
    """
    TMT-MDL-BUG-0002 (2026-09-22) -- called from EVERY sleep branch in
    run()'s loop (dead-zone, already-done-this-cycle skip, successful-
    cycle idle sleep, AND failed-cycle retry) so scheduler_next_run_at
    always reflects the actual next wake-up time, whatever kind of sleep
    it is -- see set_scheduler_next_run_at()'s own docstring for why
    this must not be limited to the success path (Sashikant's own
    concern: "if schedular encounters error next run time will not be
    populated").

    Best-effort/non-fatal like the functions above -- this column is
    observability, not correctness-critical state, so a DB hiccup here
    logs a warning and lets the scheduler keep running rather than
    blocking or crashing on it.
    """
    try:
        conn = get_connection(env_values)
        try:
            set_scheduler_next_run_at(conn, next_run_at)
        finally:
            conn.close()
    except (DbConnectionError, StockUniversePersistenceError) as e:
        logger.warning(f"  [WARN] Could not persist scheduler next-run time to the DB: {e}")


def _ceiling_date(now):
    """
    The most recent calendar date whose bhav copy could plausibly
    already be published. At/after 17:00 IST (AMH) that's today; before
    17:00 IST (the whole BMH morning span) it's still yesterday. A raw
    calendar date -- may land on a weekend or holiday; see
    _latest_trade_date() for the trading-day-aware value everything else
    in this file actually uses.
    """
    if now.time() >= dtime(WINDOW_START_HOUR_IST, 0):
        return now.date()
    return now.date() - timedelta(days=1)


def _latest_trade_date(ceiling_date, tmt_app_base_url, token):
    """
    ceiling_date walked backward to the nearest actual trading
    session -- a weekday that is not an exchange holiday. Reuses
    core/trading_calendar.py's compute_trading_date_range(), already
    used elsewhere in this codebase (STEP 2's own per-date walk) and
    already holiday-aware via core/holiday_client.py's TMT
    /api/holidays/sync/{year} call -- no new holiday-lookup
    infrastructure needed. Asking for exactly 1 trading date ending at
    ceiling_date walks backward past however many weekend/holiday days
    sit between ceiling_date and the last real session, then stops.

    Raises TradingCalendarError if the holiday calendar can't be fetched
    -- caller decides how to handle that (see check_and_process()).
    """
    result = compute_trading_date_range(ceiling_date, 1, tmt_app_base_url, token)
    return result["trading_date_list"][0]


def _bhav_copy_freshness_per_exchange(conn):
    """
    MAX(trade_date) from bhav_copy_metadata, SUCCESS rows only, PER
    EXCHANGE -- deliberately not combined into one MAX() the way the
    2026-08-30 design's get_latest_success_date_overall() did (see this
    file's own header for why that was itself a latent bug). None for an
    exchange with no SUCCESS row at all yet.
    """
    freshness = {}
    with conn.cursor() as cur:
        for exchange in EXCHANGES:
            cur.execute(
                "SELECT MAX(trade_date) FROM bhav_copy_metadata WHERE exchange = %s AND upload_status = 'SUCCESS'",
                (exchange,),
            )
            row = cur.fetchone()
            freshness[exchange] = row[0] if row and row[0] is not None else None
    return freshness


def _gap_detected(freshness_date, latest_trade_date):
    """True if this exchange's raw bhav copy has never succeeded, or is behind latest_trade_date."""
    return freshness_date is None or freshness_date < latest_trade_date


def _incremental_start(freshness_date):
    """DEFAULT_START_DATE if this exchange has never succeeded, else the day after its last success."""
    return DEFAULT_START_DATE if freshness_date is None else freshness_date + timedelta(days=1)


CORPORATE_ACTIONS_RETRY_DAYS = 31


def _corporate_actions_start(env_values, exchange, incremental_start, today=None):
    """
    TMT-MDL-BUG-0023: STEP 3's window start -- the usual incremental start, or earlier when a corporate actions
    download of the last CORPORATE_ACTIONS_RETRY_DAYS days failed and no later cycle has covered it (a failed day is
    retried until it succeeds; data scripts must not lose data). On a DB error the usual start is kept.
    """
    since = (today or date.today()) - timedelta(days=CORPORATE_ACTIONS_RETRY_DAYS)
    try:
        conn = get_connection(env_values)
    except DbConnectionError as e:
        logger.info(f"  [{exchange}] could not check failed corporate actions ranges (DB connection failed): {e}")
        return incremental_start
    try:
        failed_from = earliest_unrecovered_failure(conn, exchange, since)
    except CorporateActionsPersistenceError as e:
        logger.info(f"  [{exchange}] could not check failed corporate actions ranges: {e}")
        return incremental_start
    finally:
        conn.close()
    if failed_from is not None and failed_from < incremental_start:
        logger.info(f"  [{exchange}] corporate actions for {fmt_date(failed_from)} onwards failed earlier and were never "
                    f"made good -- STEP 3 retries from {fmt_date(failed_from)}.")
        return failed_from
    return incremental_start


def _bhav_copy_adjusted_freshness(conn, exchange):
    """
    latest_trade_date from bhav_copy_adjusted_metadata for ONE exchange's
    SUCCESS row (one row per exchange on this table, not an audit log --
    same convention core/price_series/adjusted_series.py's own
    is_fresh_through() already relies on). None if that exchange has
    never succeeded.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT latest_trade_date FROM bhav_copy_adjusted_metadata WHERE exchange = %s AND run_status = 'SUCCESS'",
            (exchange,),
        )
        row = cur.fetchone()
        return row[0] if row and row[0] is not None else None


def _own_target_stale(freshness_date, latest_trade_date):
    """True if a step's own target table has never succeeded, or is behind latest_trade_date."""
    return freshness_date is None or freshness_date < latest_trade_date


def _queued_count(env_values, exchange, target):
    """Rows waiting in recompute_queue for (exchange, target); 0 when it cannot be read (logged)."""
    try:
        conn = get_connection(env_values)
        try:
            return len(recompute_queue.fetch_queued(conn, exchange, target))
        finally:
            conn.close()
    except (DbConnectionError, recompute_queue.RecomputeQueueError) as e:
        logger.info(f"  [{exchange}] Could not read recompute_queue for {target} ({e}).")
        return 0


def _run_rollup_step(env_values, runner_module, gap, latest_trade_date, mode_of_recompute):
    """
    STEP 5 / STEP 6 -- per exchange, gated on gap[exchange] OR this
    step's OWN rollup metadata table being itself behind
    latest_trade_date (retry-safety for a previous run's own failure,
    same shape as STEP 4 below). Always a full blind recompute over
    [DEFAULT_START_DATE, latest_trade_date] when it runs at all,
    including the current still-open week/month -- see
    core/rollup/rollup_runner.py's own header.
    """
    config = runner_module.CONFIG
    label = config["label"]
    metadata_table = config["metadata_table"]
    for exchange in EXCHANGES:
        try:
            conn = get_connection(env_values)
            try:
                own_freshness = get_metadata_freshness(conn, metadata_table, exchange)
            finally:
                conn.close()
        except (DbConnectionError, RollupPersistenceError) as e:
            logger.info(f"  [{label}/{exchange}] Could not check {metadata_table} freshness ({e}) -- running anyway.")
            own_freshness = None

        queued = _queued_count(env_values, exchange, config["target"])
        if not gap[exchange] and not _own_target_stale(own_freshness, latest_trade_date) and not queued:
            logger.info(f"  [{label}/{exchange}] SKIPPED -- no gap, nothing queued, and already current through {own_freshness}.")
            continue

        # TMT-MDL-US-0005: also runs when STEP 4 queued stocks for a rebuild (recompute_queue).
        runner_module.run(env_values, exchange, DEFAULT_START_DATE, latest_trade_date, mode_of_recompute)


def _indicators_pending(env_values, latest_trade_date):
    """
    ADDED 2026-09-16 -- read-only pre-check mirroring
    _activate_indicators()'s own staleness test below, WITHOUT calling
    activate_indicator() (no side effects). Used by check_and_process()
    to decide, BEFORE entering maintenance mode, whether STEP 7/8 will
    have any real work this cycle -- STEP 7 is not gated on gap[] at
    all (see _activate_indicators()'s own docstring), so a cycle where
    every exchange is already up to date can still have real indicator
    work pending, and that work still needs maintenance-mode
    protection.

    Fails toward True (i.e. "treat as pending, run protected") on any
    read failure, matching this file's existing fail-safe convention
    for the freshness read right above where this is called -- a
    failed check must never look like "nothing to do."

    UPDATED 2026-09-20 -- now logs each indicator's own IWM freshness
    and pending/up-to-date verdict here, one line per indicator, in the
    same "[label] freshness: ... -- status" shape as the per-exchange
    gap[] log right above where this is called. Previously this check
    was silent: it returned a single bool, so the only place a user
    ever saw WHY an indicator got activated was STEP 7's own log line
    AFTER maintenance mode was already entered -- there was no way to
    see, at the decision point, which indicator(s) actually justified
    the maintenance window. This makes that reasoning visible before
    maintenance_status is flipped on at all.
    """
    try:
        conn = get_connection(env_values)
    except DbConnectionError as e:
        logger.error(f"  [FAILED] Could not connect to DB to check indicator freshness: {e}")
        return True

    try:
        try:
            iwm_latest_by_indicator = fetch_iwm_freshness(conn)
        except IndicatorsPersistenceError as e:
            logger.error(f"  [FAILED] Could not fetch indicators_workbook_metadata: {e}")
            return True
    finally:
        conn.close()

    pending = False
    for indicator_id, iwm_latest in sorted(iwm_latest_by_indicator.items()):
        if _own_target_stale(iwm_latest, latest_trade_date):
            pending = True
            reason = "never completed a run" if iwm_latest is None else f"behind (last computed through {fmt_date(iwm_latest)})"
            status = f"PENDING -- {reason}; needs recompute through {fmt_date(latest_trade_date)}"
        else:
            status = f"up to date through {fmt_date(iwm_latest)}"
        logger.info(f"  [{indicator_id}] indicators_workbook_metadata freshness: {status}.")

    return pending


def _activate_indicators(env_values, latest_trade_date):
    """
    STEP 7 -- Indicators Registry Update. REDESIGNED 2026-09-06:
    activation is driven PURELY by indicators_workbook_metadata's (IWM)
    own freshness -- NOT by gap[] or any source table's freshness at all
    (see this file's own header, "STEP 7 IS NOT GATED ON gap[] AT ALL").
    indicators_registry/IWM have one row per indicator_id, no exchange
    column, by Sashikant's own confirmed call -- there is no natural
    per-exchange scoping to gate on here in the first place.

    An indicator activates if its own IWM row has latest_trade_date IS
    NULL (registered but has never completed a run) or behind
    latest_trade_date. This makes indicator recompute self-healing on
    its own terms: a run that failed partway one cycle never advances
    its own IWM row, so it re-activates the very next cycle regardless
    of whether either exchange's raw bhav copy happened to bring
    anything new that day.

    Returns the list of indicator_ids activated this cycle.
    """
    try:
        conn = get_connection(env_values)
    except DbConnectionError as e:
        logger.error(f"  [FAILED] Could not connect to DB to activate indicators: {e}")
        return []

    activated = []
    try:
        try:
            iwm_latest_by_indicator = fetch_iwm_freshness(conn)
        except IndicatorsPersistenceError as e:
            logger.error(f"  [FAILED] Could not fetch indicators_workbook_metadata: {e}")
            return []

        for indicator_id, iwm_latest in iwm_latest_by_indicator.items():
            if not _own_target_stale(iwm_latest, latest_trade_date):
                continue

            try:
                activate_indicator(conn, indicator_id)
            except IndicatorsPersistenceError as e:
                logger.error(f"  [{indicator_id}] Failed to activate: {e}")
                continue

            activated.append(indicator_id)
            reason = "never completed a run" if iwm_latest is None else f"behind ({fmt_date(iwm_latest)})"
            logger.info(f"  [{indicator_id}] ACTIVATED -- {reason}, recomputing through {fmt_date(latest_trade_date)}.")
    finally:
        conn.close()

    return activated


def _run_indicator(env_values, indicator_id, start_date, end_date):
    """
    STEP 8 -- called once per activated indicator, from a
    ThreadPoolExecutor(max_workers=2) (TMT-MDL-US-0001, 2026-09-22) -- up
    to 2 indicator runners execute concurrently, not the fully sequential
    loop this used to be. Opens its own connection per call so each
    indicator's connection (and any dead/rolled-back state) is isolated
    from every other indicator's, whether running before, after, or
    alongside it.

    History: an earlier fully-concurrent version (all activated
    indicators at once) crashed Postgres -- several MA/RSI runners each
    pulling an unbounded multi-million-row fetch into memory
    simultaneously -- so this was made fully sequential
    (max_workers=1-equivalent, a plain for loop) once STEP 4's own fetch
    became bounded/chunked. max_workers=2 here is a deliberate, modest
    step back up, not "no limit": fetch_closes_for_ma() (rsi14w/rsi14m's
    own full-history fetch) is still unbounded/unchunked as of this
    change (see pending-dev-tasks.md), so pushing this much higher
    without chunking that too could reintroduce the original OOM risk.

    Every runner dispatched from here already does a full blind
    recompute of BOTH exchanges (loops EXCHANGES internally) with no
    freshness check of its own -- see this file's own header, "STEP 8
    UNCHANGED IN SHAPE". start_date/end_date are now DEFAULT_START_DATE
    and LATEST_TRADE_DATE respectively, not the old propagated STEP 2
    range.

    On success, deactivates the indicator in indicators_registry. On
    failure, the runner itself has ALREADY called record_failure()
    (which also sets DEACTIVE) before returning False -- this function
    must not double up on that.
    """
    # TMT-MDL-BUG-0017: returns True only when the indicator completed cleanly (or has no runner); False makes
    # check_and_process() leave the cycle open so it is retried in CHECK_INTERVAL_SECONDS.
    runner = RUNNERS.get(indicator_id)
    if runner is None:
        logger.info(f"  [{indicator_id}] No runner registered -- skipping this cycle.")
        return True

    try:
        conn = get_connection(env_values)
    except DbConnectionError as e:
        logger.error(f"  [{indicator_id}] Failed to open a connection: {e}")
        return False

    completed_cleanly = False
    try:
        step = MODE_OF_RECOMPUTE_STEP_BY_INDICATOR.get(indicator_id)
        if step is not None:
            completed_cleanly = runner(conn, indicator_id, start_date, end_date,
                                       recompute_mode.mode_of_recompute(env_values, step))
        else:
            completed_cleanly = runner(conn, indicator_id, start_date, end_date)
        if completed_cleanly:
            deactivate_indicator(conn, indicator_id)
            logger.info(f"  [{indicator_id}] Complete -- deactivated in indicators_registry.")
    except IndicatorsPersistenceError as e:
        logger.error(f"  [{indicator_id}] Bookkeeping error: {e}")
        completed_cleanly = False
    except Exception as e:
        # Catching broadly here keeps one indicator's unexpected failure
        # scoped to just this indicator_id, instead of taking the whole
        # sequential loop (and every indicator after it, this cycle and
        # every cycle after) down with it.
        logger.error(f"  [{indicator_id}] UNEXPECTED FAILURE (not handled by the runner's own error "
              f"handling) -- skipping this indicator for the rest of this cycle: {e}")
        completed_cleanly = False
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001 -- a connection the database already dropped
            pass
        gc.collect()   # hand this indicator's DataFrames back before the next one starts
    return bool(completed_cleanly)


def _scan_snapshot_stale(env_values):
    """
    TMT-US-0055 -- True when the scanners' snapshot is missing or not of the latest loaded dates (e.g. the first
    night after deploy, or STEP 9 failed last time), so a cycle with nothing else to do still rebuilds it.
    False when it cannot tell or the tables do not exist yet (tmt not deployed) -- never blocks a cycle.
    """
    try:
        conn = get_connection(env_values)
        try:
            return scan_snapshot.is_stale(conn)
        finally:
            conn.close()
    except (DbConnectionError, scan_snapshot.ScanSnapshotError) as e:
        logger.warning(f"  Could not check the scan snapshot ({e}) -- not rebuilding it this attempt.")
        return False


def _run_scan_snapshot(env_values):
    """
    STEP 9 -- Scan Snapshot (TMT-US-0055). Fills scan_latest_values / scan_latest_values_metadata from the data
    this cycle just finished, so tmt's scanners read one table for today's values instead of 14 history joins.
    Only BCS fills these tables (Sashikant, 26-Dec-2026). Returns True when built (or skipped because the tables
    do not exist yet); False when it failed -- the cycle is then left open and retried in
    CHECK_INTERVAL_SECONDS, which only rebuilds the snapshot since everything else is already up to date.
    Until then tmt scans with its live query (slower, never stale).
    """
    logger.info("\nSTEP 9 -- Scan Snapshot")
    try:
        conn = get_connection(env_values)
        try:
            scan_snapshot.build(conn)
        finally:
            conn.close()
        return True
    except (DbConnectionError, scan_snapshot.ScanSnapshotError) as e:
        if getattr(e, "missing_tables", False):
            logger.warning(f"  Scan snapshot tables do not exist yet (tmt Liquibase 043 not deployed) -- skipped: {e}")
            return True
        logger.error(f"  [FAILED] Scan snapshot not built: {e} -- the cycle is left open and retried in "
                     f"{CHECK_INTERVAL_SECONDS // 60} min; scanners use their live query until then.")
        return False


def print_summary(cycle_summary, activated_indicators, elapsed_seconds):
    """STEP 10 -- Summary Printer."""
    logger.info("\n" + "=" * 60)
    logger.info("  STEP 10 -- Summary")
    logger.info("=" * 60)
    logger.info(f"  Ceiling date this cycle:  {cycle_summary['ceiling_date']}")
    logger.info(f"  Latest trade date:        {cycle_summary['latest_trade_date']}")
    for exchange in EXCHANGES:
        logger.info(f"  [{exchange}] gap detected: {cycle_summary['gap'][exchange]}")
    logger.info(f"  Indicators activated:     {len(activated_indicators)} ({', '.join(activated_indicators) or 'none'})")
    logger.info(f"  Elapsed:                  {elapsed_seconds:.1f}s")
    logger.info("=" * 60)


def _set_maintenance(env_values, is_running):
    """
    Short-lived connection just for this one maintenance_status write.
    Returns True on success, False (already printed) on any failure.

    UPDATED 2026-09-13 -- writes scheduler_running specifically (via
    set_scheduler_running(), renamed from the old shared
    set_maintenance_running()), never the listener's own
    enrichment_running -- see that function's own docstring in
    core/stock_universe/persistence.py for why maintenance_status was
    split into independent per-process flags. This function's own name
    and behavior are otherwise unchanged: it still just marks THIS
    process's own cycle as running/not-running.
    """
    try:
        conn = get_connection(env_values)
    except DbConnectionError as e:
        logger.error(f"  [FAILED] Could not connect to DB to update maintenance status: {e}")
        return False
    try:
        set_scheduler_running(conn, is_running)
        return True
    except StockUniversePersistenceError as e:
        logger.error(f"  [FAILED] Could not update maintenance status: {e}")
        return False
    finally:
        conn.close()


# TMT-MDL-BUG (02-Nov-2026 incident) -- True while THIS process may still be holding its own
# scheduler_running flag: set right after entering maintenance mode, reset once it is cleared. If the
# finally block below cannot clear it (the DB connection dropped mid-cycle), the flag stays on and every
# retry used to fail at login ("Scheduled maintenance is underway" -- MaintenanceModeFilter blocks
# /api/auth/login too) until the 6-hour stale-lock recovery on the next restart. Now the next cycle
# clears its own leftover first. Only this process's own flag is ever cleared, never another instance's.
_OWN_MAINTENANCE_FLAG_LEFT_ON = False


def _clear_own_leftover_maintenance_flag(env_values):
    global _OWN_MAINTENANCE_FLAG_LEFT_ON
    if not _OWN_MAINTENANCE_FLAG_LEFT_ON:
        return
    if _set_maintenance(env_values, False):
        _OWN_MAINTENANCE_FLAG_LEFT_ON = False
        logger.warning("  Cleared this scheduler's own maintenance flag left on by the previous (failed) cycle.")
    else:
        logger.error("  [FAILED] This scheduler's own maintenance flag from the previous cycle is still on and "
                     "could not be cleared -- login will be blocked until it is.")


def _exchanges_missing_latest(env_values, latest_trade_date):
    """Exchanges whose bhav_copy_metadata has no SUCCESS row for latest_trade_date yet (read failure -> none)."""
    try:
        conn = get_connection(env_values)
        try:
            freshness = _bhav_copy_freshness_per_exchange(conn)
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"  Could not re-check bhav copy freshness after STEP 2 ({e}) -- continuing the cycle.")
        return []
    return [ex for ex in EXCHANGES if _gap_detected(freshness[ex], latest_trade_date)]


def _last_chance(now):
    """True in the last hours of a cycle window (BMH, from LAST_CHANCE_HOUR_IST to the 09:00 close)."""
    t = now.time()
    return dtime(LAST_CHANCE_HOUR_IST, 0) <= t < dtime(WINDOW_END_HOUR_IST, WINDOW_END_MINUTE_IST)


# TMT-MDL-BUG-0010 -- after a stack restart the scheduler is often up before the backend: retry an unreachable login
# every LOGIN_RETRY_SECONDS for up to LOGIN_STARTUP_ATTEMPTS tries (~5 min) instead of waiting the whole
# CHECK_INTERVAL_SECONDS (15 min). Any other login failure is not retried here.
LOGIN_RETRY_SECONDS = 30
LOGIN_STARTUP_ATTEMPTS = 10


def _login_waiting_for_backend(env_values, attempts=LOGIN_STARTUP_ATTEMPTS, delay_seconds=LOGIN_RETRY_SECONDS,
                               sleep=time.sleep):
    """auth_client.login(), retried while the backend is unreachable. Returns the token or raises AuthError."""
    for attempt in range(1, attempts + 1):
        try:
            return auth_client.login(
                env_values["TMT_APP_BASE_URL"], env_values["TMT_ADMIN_USER_ID"], env_values["TMT_ADMIN_PASSWORD"]
            )
        except auth_client.BackendUnreachableError as e:
            if attempt == attempts:
                raise
            logger.info(f"  Backend not reachable yet (attempt {attempt} of {attempts}) -- retrying the login in "
                        f"{delay_seconds}s. {e}")
            sleep(delay_seconds)


def check_and_process(env_values):
    """
    One full scheduler cycle -- STEPS 2 through 10. Returns True if the
    cycle actually ran (got past auth + entering maintenance mode +
    resolving LATEST_TRADE_DATE, regardless of what any individual
    step's own outcome was), False if it never even got started (auth
    failure, couldn't set maintenance_status=True, or a holiday-calendar
    lookup failure prevented LATEST_TRADE_DATE from resolving at all) --
    see run()'s own loop for why that distinction matters: only a True
    return marks this cycle's own id as done in the persisted state
    file, so a failure this early gets retried at the next
    CHECK_INTERVAL_SECONDS poll instead of being silently skipped for
    the rest of the day.
    """
    cycle_start = time.time()
    now = datetime.now(IST)
    ceiling_date = _ceiling_date(now)

    logger.info(f"Scheduler cycle starting at {fmt_datetime(now)} (ceiling date: {fmt_date(ceiling_date)}).")

    # MUTUAL EXCLUSION (2026-09-19) -- the symmetric counterpart to
    # poll_once()'s own is_scheduler_running() check in
    # stock_universe_update_listener.py. Before this, this direction had
    # no explicit check of its own: it relied on the incidental fact
    # that MaintenanceModeFilter.java blocks /api/auth/login too while
    # enrichment_running is true, so the login attempt below would fail
    # with a generic "Scheduled maintenance is underway" -- correct
    # behavior (the cycle does get deferred and retried), but for the
    # wrong-sounding reason in the log, and only discoverable by reading
    # Java-side filter code (Sashikant's report, 2026-09-19). Checking
    # explicitly here gives an accurate, self-explanatory log line
    # instead, and skips a login attempt that was always going to fail
    # anyway. Fails OPEN (proceeds to login as before) on a read error,
    # same convention as is_scheduler_running() itself -- a transient DB
    # hiccup here must never silently stall a real bhav-copy cycle.
    try:
        conn = get_connection(env_values)
        try:
            enrichment_running = is_enrichment_running(conn)
        finally:
            conn.close()
    except (DbConnectionError, StockUniversePersistenceError) as e:
        logger.warning(f"  Could not check whether Stock Universe enrichment is running ({e}) -- proceeding anyway.")
        enrichment_running = False

    if enrichment_running:
        logger.error("  [FAILED] Stock Universe enrichment is currently running -- deferring this cycle until it "
                      "finishes, rather than attempting to log in (which the maintenance filter would block anyway).")
        return False

    _clear_own_leftover_maintenance_flag(env_values)

    # Authenticate BEFORE entering maintenance mode -- tmt's own
    # maintenance filter checks maintenance_status on EVERY request,
    # login included, so logging in after flipping the flag would lock
    # the scheduler out on its own first step.
    try:
        token = _login_waiting_for_backend(env_values)
    except auth_client.AuthError as e:
        logger.error(f"  [FAILED] Could not authenticate -- skipping this cycle: {e}")
        return False

    tmt_app_base_url = env_values["TMT_APP_BASE_URL"]
    try:
        latest_trade_date = _latest_trade_date(ceiling_date, tmt_app_base_url, token)
    except TradingCalendarError as e:
        logger.error(f"  [FAILED] Could not resolve the latest trade date (holiday calendar lookup failed): {e} -- "
              f"skipping this cycle.")
        return False

    logger.info(f"  Latest trade date this cycle: {fmt_date(latest_trade_date)}.")

    # ADDED 2026-09-16 -- freshness/gap AND indicator-pending are both
    # computed BEFORE entering maintenance mode. Both are plain reads
    # (no upserts), so neither needs the maintenance flag's protection,
    # and computing them first lets this cycle decide whether there is
    # any REAL work before flipping maintenance_status on at all.
    # Previously maintenance mode was entered unconditionally for every
    # cycle attempt, even one where every exchange was already up to
    # date and no indicator was stale -- needlessly showing every user
    # "Scheduled maintenance is underway" for however long a
    # fully-skipped cycle still took to walk through its own
    # per-exchange freshness checks.
    try:
        conn = get_connection(env_values)
        try:
            freshness = _bhav_copy_freshness_per_exchange(conn)
        finally:
            conn.close()
    except DbConnectionError as e:
        logger.error(f"  [FAILED] Could not read bhav_copy_metadata freshness: {e} -- treating every exchange as "
                      f"GAPPED so this cycle still runs protected rather than silently skipping real work.")
        # Fail toward running the cycle protected, not toward skipping
        # it -- a freshness-read failure must never be mistaken for
        # "nothing to do" (freshness=None makes _gap_detected() return
        # True for every exchange below, same fail-safe this file
        # already relied on before this restructure).
        freshness = {exchange: None for exchange in EXCHANGES}

    gap = {exchange: _gap_detected(freshness[exchange], latest_trade_date) for exchange in EXCHANGES}
    for exchange in EXCHANGES:
        status = f"GAP -- will process through {fmt_date(latest_trade_date)}" if gap[exchange] else "up to date"
        logger.info(f"  [{exchange}] bhav_copy_metadata freshness: {fmt_date(freshness[exchange]) or 'none yet'} -- {status}.")

    indicators_pending = _indicators_pending(env_values, latest_trade_date)
    has_real_work = any(gap.values()) or indicators_pending

    if not has_real_work:
        # TMT-US-0055: the snapshot alone (first night after deploy, or STEP 9 failed last attempt) -- one
        # transaction, scans keep the previous rows until it commits, so no maintenance mode needed.
        if _scan_snapshot_stale(env_values):
            logger.info("  Nothing else to process this cycle -- only the scan snapshot is out of date.")
            return _run_scan_snapshot(env_values)
        logger.info("  Nothing to process this cycle -- every exchange is already up to date and no indicator "
                     "is stale. Skipping maintenance mode entirely (no upserts needed).")
        return True

    # ADDED 2026-09-20 -- state plainly, in one line, WHY maintenance mode
    # is about to be entered, using the per-exchange/per-indicator freshness
    # already logged above. Bhav-copy gaps and stale indicators are two
    # independent triggers (see STEP 7's own "not gated on gap[]" note), so
    # either alone is enough to justify the maintenance window -- this line
    # just names which one(s) actually fired this cycle.
    reasons = []
    gapped_exchanges = [exchange for exchange in EXCHANGES if gap[exchange]]
    if gapped_exchanges:
        reasons.append(f"bhav copy gap on {', '.join(gapped_exchanges)}")
    if indicators_pending:
        reasons.append("one or more indicators pending (see indicators_workbook_metadata freshness above)")
    logger.info(f"  Entering maintenance mode -- real work this cycle: {'; '.join(reasons)}.")

    if not _set_maintenance(env_values, True):
        logger.error("  [FAILED] Could not enter maintenance mode -- skipping this cycle rather than running unprotected.")
        return False
    global _OWN_MAINTENANCE_FLAG_LEFT_ON
    _OWN_MAINTENANCE_FLAG_LEFT_ON = True

    # CRITICAL: this finally block is what guarantees maintenance mode
    # never stays stuck on.
    failed_indicators = []   # TMT-MDL-BUG-0017
    snapshot_ok = True       # TMT-US-0055: STEP 9
    try:
        download_dir = env_values["DATA_MARKET_DATA_LOADER_BHAV_COPY_DOWNLOAD_DIR"]

        # STEP 2 -- Daily Bhav Copy Runner, per exchange, blind upsert
        # over its own incremental [start, latest_trade_date] window.
        logger.info("\nSTEP 2 -- Daily Bhav Copy Runner")
        for exchange in EXCHANGES:
            if not gap[exchange]:
                logger.info(f"  [{exchange}] SKIPPED -- no gap detected.")
                continue
            incremental_start = _incremental_start(freshness[exchange])
            bhav_copy_d_unadjusted_price_runner.run(
                env_values, tmt_app_base_url, token, download_dir,
                exchange, incremental_start, latest_trade_date, ceiling_date,
            )

        # TMT-MDL-BUG-0009 -- wait for the latest trade date's file before the heavy steps.
        missing = _exchanges_missing_latest(env_values, latest_trade_date)
        if missing and not _last_chance(datetime.now(IST)):
            logger.info(f"\n  WAITING -- {', '.join(missing)} bhav copy for {fmt_date(latest_trade_date)} is not "
                        f"published yet. Stopping this attempt before STEP 3 and retrying in "
                        f"{CHECK_INTERVAL_SECONDS // 60} min; the cycle is not marked complete until it is in "
                        f"(or until {LAST_CHANCE_HOUR_IST:02d}:00 IST, then it runs with what it has).")
            return False
        if missing:
            logger.warning(f"\n  {', '.join(missing)} bhav copy for {fmt_date(latest_trade_date)} still not published "
                           f"at the last-chance time -- running the cycle with the data available.")

        # STEP 3 -- Corporate Action Runner, per exchange, same
        # incremental window -- no full-history recompute (Sashikant's
        # own confirmed call: no computation happens here, so an
        # amendment landing outside this window is an accepted
        # trade-off).
        logger.info("\nSTEP 3 -- Corporate Action Runner")
        for exchange in EXCHANGES:
            if not gap[exchange]:
                logger.info(f"  [{exchange}] SKIPPED -- no gap detected.")
                continue
            incremental_start = _incremental_start(freshness[exchange])
            # TMT-MDL-BUG-0023: reach back to a failed range no later cycle has made good
            corporate_actions_start = _corporate_actions_start(env_values, exchange, incremental_start)
            corporate_actions_runner.run(env_values, exchange, corporate_actions_start, latest_trade_date)

        # STEP 4 -- Price Adjustment Runner, per exchange. Gated on
        # gap[exchange] OR this exchange's OWN bhav_copy_adjusted_metadata
        # being itself behind latest_trade_date (retry-safety: a
        # previous run's own failure re-triggers here even when raw
        # bhavcopy is otherwise already current). Always a full blind
        # recompute of [DEFAULT_START_DATE, latest_trade_date] when it
        # runs at all.
        # TMT-MDL-US-0005: mode_of_recompute per runner from config/.env (validated at startup).
        mode_price_adjustment = recompute_mode.mode_of_recompute(env_values, recompute_mode.PRICE_ADJUSTMENT)
        mode_weekly_rollup = recompute_mode.mode_of_recompute(env_values, recompute_mode.WEEKLY_ROLLUP)
        mode_monthly_rollup = recompute_mode.mode_of_recompute(env_values, recompute_mode.MONTHLY_ROLLUP)
        logger.info(f"\nmode_of_recompute: price adjustment={mode_price_adjustment}, "
                    f"weekly rollup={mode_weekly_rollup}, monthly rollup={mode_monthly_rollup}, "
                    f"rsi14d={recompute_mode.mode_of_recompute(env_values, recompute_mode.RSI14D)}, "
                    f"rsi14w={recompute_mode.mode_of_recompute(env_values, recompute_mode.RSI14W)}, "
                    f"rsi14m={recompute_mode.mode_of_recompute(env_values, recompute_mode.RSI14M)}, "
                    f"ma daily={recompute_mode.mode_of_recompute(env_values, recompute_mode.MA_DAILY)}, "
                    f"ma weekly={recompute_mode.mode_of_recompute(env_values, recompute_mode.MA_WEEKLY)}, "
                    f"ma monthly={recompute_mode.mode_of_recompute(env_values, recompute_mode.MA_MONTHLY)}")

        logger.info("\nSTEP 4 -- Price Adjustment Runner")
        for exchange in EXCHANGES:
            try:
                conn = get_connection(env_values)
                try:
                    own_freshness = _bhav_copy_adjusted_freshness(conn, exchange)
                finally:
                    conn.close()
            except DbConnectionError as e:
                logger.info(f"  [{exchange}] Could not check bhav_copy_adjusted_metadata freshness ({e}) -- running anyway.")
                own_freshness = None

            forced = _queued_count(env_values, exchange, recompute_queue.TARGET_PRICE_ADJUSTMENT)
            if not gap[exchange] and not _own_target_stale(own_freshness, latest_trade_date) and not forced:
                logger.info(f"  [{exchange}] SKIPPED -- no gap, nothing forced, and bhav_copy_adjusted already current through {own_freshness}.")
                continue

            try:
                bhav_copy_d_price_adjustment_runner.run(env_values, exchange, DEFAULT_START_DATE, latest_trade_date,
                                                        mode_price_adjustment)
            except bhav_copy_d_price_adjustment_runner.PriceAdjustmentError as e:
                logger.error(f"  [FAILED] Price adjustment for {exchange} failed: {e}")

        # STEP 5 / STEP 6 -- Weekly / Monthly rollup, per exchange, same
        # gap-OR-own-target-stale gate as STEP 4. Always full blind
        # recompute of [DEFAULT_START_DATE, latest_trade_date], including
        # the current still-open week/month.
        logger.info("\nSTEP 5 -- Weekly Bhav Copy Runner")
        _run_rollup_step(env_values, bhav_copy_w_runner, gap, latest_trade_date, mode_weekly_rollup)
        logger.info("\nSTEP 6 -- Monthly Bhav Copy Runner")
        _run_rollup_step(env_values, bhav_copy_m_runner, gap, latest_trade_date, mode_monthly_rollup)

        # STEP 7 -- Indicators Registry Update -- pure IWM-freshness
        # gate, no reference to gap[] at all (see this file's own
        # header and _activate_indicators()'s own docstring).
        logger.info("\nSTEP 7 -- Indicators Registry Update")
        activated_indicators = _activate_indicators(env_values, latest_trade_date)

        # STEP 8 -- Indicator Runner Loop. One thread per activated
        # indicator, at most 2 running concurrently (TMT-MDL-US-0001) --
        # see _run_indicator()'s own docstring for the full history/
        # reasoning. executor.submit() up front for every activated
        # indicator, same "everyone queued immediately, the pool's own
        # worker count throttles how many actually run at once" shape
        # the original max_workers=1 design already used.
        if activated_indicators:
            logger.info("\nSTEP 8 -- Indicator Runner Loop")
            # TMT-MDL-US-0005 (04-Nov-2026): while any step runs in SHADOW, each runner holds the INCREMENTAL
            # result in memory on top of the FULL one; two indicators at a time then ran the dev laptop out of
            # memory (ma50d / ma200d "out of memory", rsi14d / rsi14w "connection already closed"). One at a
            # time in SHADOW; two at a time otherwise, as before.
            # TMT-MDL-BUG-0015 (20-Nov-2026): two at a time in FULL ran PROD out of memory too, three nights in a row
            # (18 / 19 / 20-Nov: rsi14d + rsi14w together -> Docker's VM ran out of memory, lost its route to Postgres
            # on the host, backend and sign-in hung, rsi14w "connection already closed"). One at a time in every mode.
            gc.collect()   # release what steps 4-6 left behind before the heaviest step
            indicator_workers = 1
            logger.info(f"  Running {len(activated_indicators)} indicator(s), one at a time.")
            with concurrent.futures.ThreadPoolExecutor(max_workers=indicator_workers) as executor:
                futures = [
                    executor.submit(_run_indicator, env_values, indicator_id, DEFAULT_START_DATE, latest_trade_date)
                    for indicator_id in activated_indicators
                ]
                for indicator_id, future in zip(activated_indicators, futures):
                    # _run_indicator() already catches and logs every
                    # exception itself so one indicator's runner can't
                    # take any other down -- this just surfaces anything
                    # that somehow escaped that handling instead of
                    # swallowing it silently.
                    if not future.result():
                        failed_indicators.append(indicator_id)

        # STEP 9 -- Scan Snapshot (TMT-US-0055), once the indicators are all done; an indicator that failed
        # leaves the cycle open anyway, and the retry builds the snapshot after it.
        if not failed_indicators:
            snapshot_ok = _run_scan_snapshot(env_values)

        cycle_summary = {
            "ceiling_date": ceiling_date,
            "latest_trade_date": latest_trade_date,
            "gap": gap,
        }
        print_summary(cycle_summary, activated_indicators, time.time() - cycle_start)
        if failed_indicators:
            logger.error(f"  [FAILED] Indicator(s) did not complete: {', '.join(failed_indicators)} -- the cycle is "
                         f"left open and retried in {CHECK_INTERVAL_SECONDS // 60} min (only what is still behind "
                         f"runs again).")
    finally:
        if _set_maintenance(env_values, False):
            _OWN_MAINTENANCE_FLAG_LEFT_ON = False
            logger.info("  Exiting maintenance mode -- cleared.")
        else:
            logger.error("  [FAILED] Could not clear maintenance status -- the next cycle attempt will clear it "
                         "first (before logging in); until then every user sees the maintenance banner.")
    # TMT-MDL-BUG-0017: an indicator that failed leaves the cycle open (retried within the same window);
    # TMT-US-0055: so does a scan snapshot that failed (the retry only rebuilds the snapshot)
    return not failed_indicators and snapshot_ok


def _stock_universe_ready(env_values):
    """
    True only if BOTH:
      1. every required (data_source, segment) combination in
         REQUIRED_STOCK_UNIVERSE_SOURCES has at least one row with
         status = 'success' in stock_universe_metadata, AND
      2. the SEPARATE stock_universe_update_listener.py process has
         actually FINISHED enriching that exact batch -- not just
         started it, and not still be mid-batch.

    FIXED (2026-09-13) -- Sashikant's own observation: this check
    originally looked at stock_universe_metadata.status alone, which
    StockUniverseServiceHandler#saveOrUpdate() (Java side) sets to
    'success' the moment the RAW CSV is parsed and persisted -- BEFORE
    stock_universe_update_listener.py's own enrichment pass (yfinance/
    NSE/BSE-official lookups per ISIN, up to ~175 min for a full batch)
    has even started. So this gate could -- and did -- declare the
    stock universe "ready" while enrichment was still running or had
    not started at all, letting STEP 2 onward proceed against an
    unenriched/partially-enriched universe.

    Condition 2 mirrors exactly what stock_universe_update_listener.py's
    own poll_once() uses to decide "is there new work to enrich" (see
    that file's core/stock_universe/persistence.py --
    fetch_latest_metadata_status/get_max_metadata_id/
    fetch_last_processed_cursor): take the highest stock_universe_metadata
    id among the 5 required (data_source, segment) rows, and compare it
    against the listener's own persisted cursor -- the
    last_processed_metadata_id of its most recent stock_universe_enrichment_run
    row with status IN ('SUCCESS', 'PARTIAL'). The listener only writes
    that row once a REAL (non---limit) enrichment batch has fully
    completed (see run_enrichment_batch's own docstring there), so
    cursor >= max_metadata_id means enrichment for this exact upload is
    done, not just in progress.

    Deliberately duplicates these two small queries here rather than
    importing core.stock_universe.persistence from the listener's own
    package -- this file's own header already documents "no coupling
    exists between the two processes," and that stays true: this only
    reads the same two tables the listener already writes to, it never
    reaches into the listener's code.

    Returns False (never raises) on a DB error -- treated the same as
    "not ready yet" so a transient connection failure just gets retried
    on the next poll, same degrade-and-continue convention this file
    already uses elsewhere (see _bhav_copy_freshness_per_exchange's own
    caller in check_and_process()).
    """
    try:
        conn = get_connection(env_values)
        try:
            missing = []
            max_metadata_id = 0
            with conn.cursor() as cur:
                for data_source, segment in REQUIRED_STOCK_UNIVERSE_SOURCES:
                    cur.execute(
                        "SELECT id FROM stock_universe_metadata WHERE data_source = %s AND segment = %s "
                        "AND status = 'success' ORDER BY id DESC LIMIT 1",
                        (data_source, segment),
                    )
                    row = cur.fetchone()
                    if row is None:
                        missing.append(f"{data_source}/{segment}")
                    else:
                        max_metadata_id = max(max_metadata_id, row[0])

                if missing:
                    logger.info(f"  Stock universe not ready yet -- still waiting on: {', '.join(missing)}.")
                    return False

                # All 5 uploads are in -- now check whether enrichment has
                # actually caught up to this batch, same cursor comparison
                # stock_universe_update_listener.py's own poll_once() does.
                cur.execute(
                    "SELECT last_processed_metadata_id FROM stock_universe_enrichment_run "
                    "WHERE status IN ('SUCCESS', 'PARTIAL') ORDER BY id DESC LIMIT 1"
                )
                cursor_row = cur.fetchone()
                enrichment_cursor = cursor_row[0] if cursor_row else 0
        finally:
            conn.close()
    except DbConnectionError as e:
        logger.warning(f"  [WARN] Could not check stock_universe_metadata/enrichment readiness: {e} -- treating as not ready.")
        return False

    if enrichment_cursor < max_metadata_id:
        logger.info(f"  Stock universe uploads are all present (max metadata id {max_metadata_id}), but the "
                    f"enrichment listener hasn't finished processing this batch yet (cursor at "
                    f"{enrichment_cursor}) -- waiting for it to complete.")
        return False

    return True


def _wait_for_stock_universe_ready(env_values):
    """
    STEP 0 -- blocks, polling every CHECK_INTERVAL_SECONDS, until the
    stock universe has been fully enriched at least once in this
    environment (see REQUIRED_STOCK_UNIVERSE_SOURCES above for what
    "fully enriched" means). Called exactly ONCE from run(), right after
    env validation succeeds and before either the --once path or the
    main AMH/BMH loop -- so both paths are gated the same way, but a
    cycle already in progress is never interrupted by this check.
    Polls indefinitely, no timeout -- same pattern as run()'s own
    window-wait loop; there's no sensible timeout for "how long can
    initial stock universe enrichment take."
    """
    if _stock_universe_ready(env_values):
        logger.info("Stock universe readiness check passed -- all required sources present. Proceeding.")
        return

    logger.info(f"Stock universe not yet fully enriched -- waiting before starting the scheduler "
                f"(re-checking every {CHECK_INTERVAL_SECONDS // 60} min)...")
    while not _stock_universe_ready(env_values):
        time.sleep(CHECK_INTERVAL_SECONDS)
    logger.info("Stock universe readiness check passed -- all required sources present. Proceeding.")


def _log_cycle_idle_message(cycle_id, now, sleep_seconds):
    """
    The one line an operator glancing at the log actually needs once
    there's nothing left to do until the next window: which cycle is
    done, how long until anything runs again, the actual calendar dates
    of the next AMH/BMH windows (not just their times), and a
    plain-English reminder of the once-per-day design so a long idle
    gap in the log doesn't read as the scheduler being stuck. Shared by
    both the "just finished this cycle" and "already ran this cycle,
    nothing to do on this restart" paths in run()'s main loop -- from
    an operator's point of view both mean the exact same thing: the
    cycle is done, go idle until the next window. Window-close time
    here (09:00 IST) matches WINDOW_END_HOUR_IST above, not the earlier
    15:30 that was reverted -- see this file's own header, "WINDOW
    CLOSE TIME REVERTED TO 09:00 IST".

    `now` is the moment `sleep_seconds` (from
    _seconds_until_next_window_open()) was measured from -- adding them
    gives the exact next-AMH-open date; BMH's date is always the day
    after that (BMH is that same cycle's overnight continuation, 00:00
    IST the calendar day right after its own AMH open).
    """
    hours_until_next_run = round(sleep_seconds / 3600, 1)
    amh_date = (now + timedelta(seconds=sleep_seconds)).date()
    bmh_date = amh_date + timedelta(days=1)
    logger.info(
        f"  Cycle for {fmt_date(cycle_id)} completed — system will remain idle "
        f"until the next run window opens in ~{hours_until_next_run} hours. The "
        f"next scheduler run will occur during After Market Hours (AMH) on "
        f"{fmt_date(amh_date)} between {_hour_label(WINDOW_START_HOUR_IST)} – 11:59 PM IST, or if missed, "
        f"during Before Market Hours (BMH) on {fmt_date(bmh_date)} between "
        f"12:00 AM – 9:00 AM IST. Each cycle executes only once per day, valid "
        f"from today's AMH ({_hour_label(WINDOW_START_HOUR_IST)} IST) until tomorrow's BMH "
        f"({_hour_label(WINDOW_END_HOUR_IST)} IST)."
    )


def run():
    """Standard entry point -- STEP 1, Scheduler Runner."""
    parser = argparse.ArgumentParser(description="Bhav copy central scheduler")
    parser.add_argument("--once", action="store_true",
                         help="Run a single check-and-process cycle immediately (ignoring the active-window "
                              "gate) and exit. Useful for a first test run.")
    args = parser.parse_args()

    with start_run_logging("bhavcopy_scheduler_main"):
        try:
            env_values = load_and_validate_env()
            recompute_mode.validate_all(env_values)
        except (EnvValidationError, recompute_mode.ModeOfRecomputeError) as e:
            logger.error(f"[FAILED] {e}")
            sys.exit(1)

        # TMT-MDL-BUG-0013 / BUG-0005: one scheduler per environment, so a scheduler_running lock found now was left
        # by a predecessor killed mid-cycle (deploy restart, OOM, power loss). Clear it whatever its age (the old
        # 6-hour rule kept prod locked for hours after every mid-cycle restart); this run redoes the cycle itself.
        try:
            conn = get_connection(env_values)
            try:
                left_since = clear_scheduler_lock_at_startup(conn)
            finally:
                conn.close()
            if left_since is not None:
                logger.warning(
                    f"[RECOVERED] scheduler_running was left on by a previous scheduler process (set at "
                    f"{left_since:%d-%b-%Y %H:%M}) that stopped mid-cycle. Cleared it at startup -- only one scheduler "
                    f"runs per environment -- so the app is not stuck in maintenance; this run redoes the cycle."
                )
        except (DbConnectionError, StockUniversePersistenceError) as e:
            logger.warning(f"Could not check for a leftover scheduler lock at startup: {e} -- continuing anyway.")

        _wait_for_stock_universe_ready(env_values)

        if args.once:
            logger.info("Bhavcopy scheduler -- running a single check-and-process cycle (--once), then exiting.")
            ran_ok = check_and_process(env_values)
            if ran_ok:
                cycle_id = _cycle_id_for(datetime.now(IST))
                if cycle_id is not None:
                    _save_last_completed_cycle_id(env_values, cycle_id)
                    notify_cycle_finished(env_values, cycle_id)
            return

        logger.info(f"Bhavcopy scheduler starting -- ONE run per cycle ({WINDOW_START_HOUR_IST:02d}:00-"
              f"{WINDOW_END_HOUR_IST:02d}:00 IST next day), "
              f"retrying every {CHECK_INTERVAL_SECONDS // 60} min until it completes (it waits for the latest "
              f"bhav copy to be published). "
              f"Ctrl+C to stop.")
        last_completed_cycle_id = _load_last_completed_cycle_id(env_values)
        if last_completed_cycle_id is not None:
            logger.info(f"  Last completed cycle on record: {fmt_date(last_completed_cycle_id)}.")
        try:
            while True:
                now = datetime.now(IST)
                cycle_id = _cycle_id_for(now)

                if cycle_id is None:
                    sleep_seconds = _seconds_until_next_window_open(now)
                    next_run_at = now + timedelta(seconds=sleep_seconds)
                    _update_scheduler_next_run_at(env_values, next_run_at)
                    logger.info(f"  Between cycles (this morning's {WINDOW_END_HOUR_IST:02d}:00 close, today's "
                          f"{WINDOW_START_HOUR_IST:02d}:00 open) -- sleeping "
                          f"{round(sleep_seconds / 60, 1)} min.")
                    time.sleep(sleep_seconds)
                    continue

                if cycle_id == last_completed_cycle_id:
                    sleep_seconds = _seconds_until_next_window_open(now)
                    next_run_at = now + timedelta(seconds=sleep_seconds)
                    _update_scheduler_next_run_at(env_values, next_run_at)
                    _log_cycle_idle_message(cycle_id, now, sleep_seconds)
                    time.sleep(sleep_seconds)
                    continue

                logger.info("=" * 60)
                logger.info(f"  Bhavcopy scheduler -- running cycle {fmt_date(cycle_id)} (triggered at {fmt_datetime(now)})")
                logger.info("=" * 60)
                ran_ok = check_and_process(env_values)

                if ran_ok:
                    last_completed_cycle_id = cycle_id
                    _save_last_completed_cycle_id(env_values, cycle_id)
                    notify_cycle_finished(env_values, cycle_id)
                    now_after_run = datetime.now(IST)
                    sleep_seconds = _seconds_until_next_window_open(now_after_run)
                    next_run_at = now_after_run + timedelta(seconds=sleep_seconds)
                    _update_scheduler_next_run_at(env_values, next_run_at)
                    _log_cycle_idle_message(cycle_id, now_after_run, sleep_seconds)
                    time.sleep(sleep_seconds)
                else:
                    next_retry_at = now + timedelta(seconds=CHECK_INTERVAL_SECONDS)
                    # TMT-MDL-BUG-0002 (2026-09-22) -- unlike
                    # last_completed_cycle_id (untouched here, since the
                    # cycle genuinely did NOT complete), scheduler_next_run_at
                    # IS updated on this failure path too, to the retry
                    # time -- see set_scheduler_next_run_at()'s own
                    # docstring for why a stale value here would be
                    # actively misleading during an ongoing outage.
                    _update_scheduler_next_run_at(env_values, next_retry_at)
                    logger.error(f"  Cycle {fmt_date(cycle_id)} not complete (could not start, the latest bhav copy "
                          f"is not published yet, or an indicator failed) -- retrying in {CHECK_INTERVAL_SECONDS // 60} min, i.e. at "
                          f"{fmt_datetime(next_retry_at)}, still within this same cycle's window.")
                    time.sleep(CHECK_INTERVAL_SECONDS)
        except KeyboardInterrupt:
            logger.info("\nShutting down.")


if __name__ == "__main__":
    run()
