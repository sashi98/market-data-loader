# mf_scheduler_main.py -- TMT-MDL-US-0007
#
# Mutual fund scheduler ("MFS"), the BCS of mutual funds. Own long-running process (own container), like
# bhavcopy_scheduler_main.py. Every evening from 17:30 IST (after BCS; AMFI publishes the day's NAVs late evening) it downloads
# AMFI's NAVAll.txt -- every scheme of every Indian fund house with its NAV -- and upserts mf_amc / mf_scheme / mf_nav
# (core/mutual_funds). Each run is logged in mf_scheduler_run for the Mutual Funds page's status card.
#
# Rules (Sashikant, 28-Nov-2026):
#   - own scheduler, never at the same time as BCS: before a run it waits while bhavcopy_scheduler_main
#     (maintenance_status.scheduler_running) or stock universe enrichment (enrichment_running) is running;
#   - admin data only -- no login to tmt, no maintenance mode (a NAV upsert takes seconds; nothing is blocked);
#   - no data loss / self-recovery (TMT-MDL-US-0006): the download retries and waits out internet loss; the file is
#     saved in one transaction; a run killed mid-way is marked ABANDONED at startup and simply redone.
#
# Window: 17:30 -> 23:59 IST, every evening the laptop is on (prod runs on Sashikant's laptop, which is off at night --
# 29-Nov-2026). Inside it, a run is repeated every 30 min until the file carries the expected NAV date (before 21:00 the
# last weekday before today, from 21:00 today if a weekday -- AMFI publishes the day's NAVs around 21:00-23:00).
# AMFI keeps adding NAVs to a day's file through the evening, so the file is read again (insert-only) an hour after
# the day's date first appears, and once at the start of every evening -- before 21:00 it still carries the previous
# day's NAVs, by then complete (TMT-MDL-BUG-0020: prod 01-Dec got 3,744 of ~8,700 NAVs and never read the file again).
# Start: on the "BCS finished" signal (core/bcs_signal.py -- Postgres NOTIFY bcs_cycle_finished, plus BCS's recorded
# cycle completion as the durable fallback, re-checked every 5 min). If BCS has not finished by 21:00 (stopped, late
# exchange files) the MF run starts anyway -- still never while BCS or enrichment is running.
# Catch-up, so nothing depends on the laptop being on every evening:
#   - NAV history: every weekday of the last year not yet covered (by a daily file or a loaded history chunk) is fetched
#     from AMFI's history download in 7-day chunks -- an empty database, an interrupted first fill and days missed
#     while the laptop was off are the same case, resumed every evening until complete;
#   - first run on an empty database: also the last two published months of scheme portfolios;
#   - scheme portfolios: the latest published month (last month from the 11th, else the month before) and the month
#     before it, for every fund house not loaded yet -- once per evening, so a failing fund house is not retried every
#     30 minutes. Same file twice = no change.
# Usage:
#   python mf_scheduler_main.py          # long-running scheduler
#   python mf_scheduler_main.py --once   # one NAV run now, then exit (first test run)
#   python mf_scheduler_main.py --portfolios 2026-10   # one-off: scheme portfolios of that month (TMT-MDL-US-0008)
#   python mf_scheduler_main.py --portfolios 2026-10 --force   # same, reloading unchanged files too (after a reader fix)
#   python mf_scheduler_main.py --portfolios 2026-11 --amc "Aditya Birla"   # same, only the fund houses whose name has that text
#   python mf_scheduler_main.py --backfill-days 365   # one-off: NAV history of the last N days (7-day chunks,
#                                                     # resumable -- chunks already loaded are skipped), then exit
#
# Later steps of the same scheduler: monthly scheme portfolios (TMT-MDL-US-0008), quarterly shareholding pattern
# (TMT-MDL-US-0009).

import argparse
import hashlib
import logging
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone

from core.db_client import get_connection, DbConnectionError
from core.env_validator import load_and_validate_env, EnvValidationError
from core import bcs_signal
from core.logging_setup import start_run_logging
from core.retry import call_with_retry
from core.browser_identity import browser_get
from core.date_format import fmt_date, fmt_datetime
from core.stock_universe.persistence import is_scheduler_running, is_enrichment_running, StockUniversePersistenceError
from core.mutual_funds import amfi_nav, portfolio_loader, portfolio_sources
from core.mutual_funds import persistence as mfdb

logger = logging.getLogger("mf_scheduler_main")

IST = timezone(timedelta(hours=5, minutes=30))
STEP_NAV = "AMFI_NAV"
WINDOW_START = (17, 30)          # IST -- after BCS (opens 17:00); laptop is on in the evening
WINDOW_END = (23, 59)            # IST, same day (no overnight window: the laptop is off at night)
SAME_DAY_NAV_FROM_HOUR = 21      # from 21:00 the day's own NAVs are expected (AMFI publishes ~21:00-23:00)
BCS_CYCLE_START = (17, 0)        # IST -- BCS's evening cycle opens; a completion at/after this is "today's"
BCS_FALLBACK_HOUR = 21           # IST -- no BCS signal by then: run anyway
SIGNAL_WAIT_SECONDS = 5 * 60     # re-check BCS's recorded completion this often while waiting for the signal
FIRST_FILL_DAYS = 380            # NAV history kept complete (first fill + nightly catch-up). The 1Y return needs a NAV
                                 # 365-372 days before a scheme's latest NAV date; 365 days back from today missed it
                                 # whenever the latest NAV was a day old (TMT-MDL-BUG-0022: HDFC Infrastructure 1Y "—"
                                 # on 02-Dec-2026). 380 = 1 year + the 7-day window + holidays.
RETRY_SECONDS = 30 * 60
BUSY_WAIT_SECONDS = 5 * 60
MIN_SCHEMES = 5000               # a real NAVAll.txt has ~15k scheme options; fewer = an error page, not data


def _last_weekday(d):
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def expected_nav_date(now):
    """NAV date a complete file should carry now: today (a weekday) from 21:00, else the last weekday before today."""
    if now.hour >= SAME_DAY_NAV_FROM_HOUR and now.weekday() < 5:
        return now.date()
    return _last_weekday(now.date() - timedelta(days=1))


def seconds_until_next_check(now):
    """After the expected NAVs are in: before 21:00 on a weekday, wait until 21:00 -- the day's own NAVs are expected from
    then (TMT-MDL-BUG-0019: it used to sleep until tomorrow's window, so each day's NAVs came a day late); else until
    tomorrow's window."""
    if now.weekday() < 5 and now.hour < SAME_DAY_NAV_FROM_HOUR:
        at = now.replace(hour=SAME_DAY_NAV_FROM_HOUR, minute=0, second=0, microsecond=0)
        return max(60, (at - now).total_seconds())
    return seconds_until_window(now)


NAV_RECHECK_MINUTES = 60         # AMFI keeps adding NAVs to a day's file through the evening (TMT-MDL-BUG-0020)


def nav_read_reason(stored, expected, topped_up_on, today, recheck_due, now):
    """Why the AMFI NAV file should be read now, or None (TMT-MDL-BUG-0020). Re-reads are insert-only, so safe.
      'new'      -- the expected NAV date is not loaded yet;
      'top-up'   -- first read of this evening: before 21:00 the file still carries the previous day's NAVs, now
                    complete, so the NAVs AMFI added after our last read (or after the laptop went off) come in;
      're-check' -- one more read an hour after the day's file first came in (it fills up 21:00-23:00)."""
    if stored is None or stored < expected:
        return "new"
    if topped_up_on != today:
        return "top-up"
    if recheck_due is not None and now >= recheck_due:
        return "re-check"
    return None


def recheck_time(now):
    """When to re-read the day's file once more -- None when that falls outside this evening's window."""
    at = now + timedelta(minutes=NAV_RECHECK_MINUTES)
    return at if at.date() == now.date() and in_window(at) else None


def in_window(now):
    start = now.replace(hour=WINDOW_START[0], minute=WINDOW_START[1], second=0, microsecond=0)
    end = now.replace(hour=WINDOW_END[0], minute=WINDOW_END[1], second=59, microsecond=0)
    return start <= now <= end


def seconds_until_window(now):
    start = now.replace(hour=WINDOW_START[0], minute=WINDOW_START[1], second=0, microsecond=0)
    if now >= start:
        start += timedelta(days=1)
    return max(60, (start - now).total_seconds())


def wait_for_bcs(env, now):
    """Waits for today's BCS cycle to finish: the NOTIFY signal, or BCS's recorded completion (re-checked every 5 min --
    a NOTIFY sent while this process was down is lost). Returns how the wait ended: 'signal', 'record' or 'fallback'
    (21:00 passed without BCS finishing)."""
    since = now.replace(hour=BCS_CYCLE_START[0], minute=BCS_CYCLE_START[1], second=0, microsecond=0)
    listener = None
    try:
        while True:
            try:
                if bcs_signal.bcs_finished_since(env, since):
                    logger.info("  BCS has finished this evening's cycle -- starting the MF run.")
                    return "record"
            except Exception as e:  # noqa: BLE001
                logger.warning(f"  Could not read BCS's cycle state ({e}) -- waiting for its signal.")
            current = datetime.now(IST)
            if current.hour >= BCS_FALLBACK_HOUR:
                logger.info(f"  No 'BCS finished' signal by {BCS_FALLBACK_HOUR:02d}:00 -- starting the MF run anyway "
                            f"(it still never runs while BCS is running).")
                return "fallback"
            if listener is None:
                listener = bcs_signal.open_listener(env)
                logger.info(f"  Waiting for BCS to finish this evening's cycle (signal '{bcs_signal.CHANNEL}'; checked "
                            f"every {SIGNAL_WAIT_SECONDS // 60} min; runs anyway at {BCS_FALLBACK_HOUR:02d}:00).")
            if bcs_signal.wait_for_signal(listener, SIGNAL_WAIT_SECONDS):
                logger.info("  'BCS finished' signal received -- starting the MF run.")
                return "signal"
    finally:
        if listener is not None:
            try:
                listener.close()
            except Exception:  # noqa: BLE001
                pass


def portfolio_months(today):
    """The two months whose scheme portfolios should be in TMT: the latest published (last month from the 11th --
    SEBI's deadline is the 10th -- else the month before) and the month before it (for month-on-month change)."""
    latest = previous_month_end(today) if today.day >= PORTFOLIO_FROM_DAY else previous_month_end(previous_month_end(today))
    return [latest, previous_month_end(latest)]


def _with_conn(env, fn, *args):
    conn = get_connection(env)
    try:
        return fn(conn, *args)
    finally:
        conn.close()


def wait_while_other_jobs_run(env):
    """Never at the same time as BCS or enrichment: wait (logging why) until both are idle."""
    while True:
        try:
            busy = _with_conn(env, lambda c: ("BCS" if is_scheduler_running(c) else None) or
                                                    ("stock universe enrichment" if is_enrichment_running(c) else None))
        except (DbConnectionError, StockUniversePersistenceError) as e:
            logger.warning(f"  Could not read maintenance_status ({e}) -- retrying in {BUSY_WAIT_SECONDS // 60} min.")
            time.sleep(BUSY_WAIT_SECONDS)
            continue
        if not busy:
            return
        logger.info(f"  {busy} is running -- the MF scheduler waits {BUSY_WAIT_SECONDS // 60} min (never runs alongside it).")
        time.sleep(BUSY_WAIT_SECONDS)


def download_nav_file():
    def get():
        r = browser_get(amfi_nav.AMFI_NAV_URL, timeout=(15, 120))
        if r.status_code != 200:
            raise RuntimeError(f"AMFI returned HTTP {r.status_code}")
        return r.content
    return call_with_retry(get, on_retry=lambda n, e: logger.warning(f"  [retry {n}] AMFI download: {e}"))


def run_nav_step(env):
    """One NAV run: download, parse, save, log. Returns the file's NAV date, or None when the run failed."""
    run_id = _with_conn(env, mfdb.start_run, STEP_NAV)
    try:
        content = download_nav_file()
        sha = hashlib.sha256(content).hexdigest()
        parsed = amfi_nav.parse(content.decode("utf-8", errors="replace"))
        if len(parsed.rows) < MIN_SCHEMES:
            raise RuntimeError(f"only {len(parsed.rows)} schemes in the file (expected thousands) -- not saved")
        for no, reason, text in parsed.skipped[:20]:
            logger.warning(f"  skipped line {no}: {reason}: {text}")
        if len(parsed.skipped) > 20:
            logger.warning(f"  ... and {len(parsed.skipped) - 20} more skipped line(s)")
        counts = _with_conn(env, mfdb.save_nav_file, parsed, date.today())
        msg = f"{len(parsed.skipped)} line(s) skipped" if parsed.skipped else None
        _with_conn(env, lambda c: mfdb.finish_run(c, run_id, "SUCCESS", msg, file_bytes=len(content), file_sha256=sha, **counts))
        logger.info(f"  AMFI NAV file of {fmt_date(counts['latest_nav_date'])}: {counts['amcs']} fund houses, "
                    f"{counts['schemes']:,} schemes ({counts['new_schemes']:,} new, {counts['inactive_schemes']:,} inactive), "
                    f"{counts['nav_rows']:,} NAV rows added.")
        return counts["latest_nav_date"]
    except Exception as e:  # noqa: BLE001 -- logged and recorded; the scheduler retries
        logger.error(f"  [FAILED] AMFI NAV run: {e}")
        try:
            _with_conn(env, lambda c: mfdb.finish_run(c, run_id, "FAILED", str(e)))
        except Exception as e2:  # noqa: BLE001
            logger.error(f"  could not record the failure: {e2}")
        return None


MF_PORTFOLIO_DIR_KEY = "DATA_MARKET_DATA_LOADER_MF_PORTFOLIO_DIR"   # every downloaded portfolio file is kept here


def resolve_data_dir(configured):
    """.env data paths are container paths (/opt/tmt/data/...). In the container /opt/tmt/config exists and the path is
    used as is (mounted to the env's data/ folder); run locally (dev on Windows) the same path is mapped to this
    checkout's own folder (<env root>/data/...), so dev's files land in track-my-trade-dev\\data, not D:\\opt."""
    prefix = "/opt/tmt/"
    if configured.startswith(prefix) and not os.path.isdir("/opt/tmt/config"):
        from core.env_validator import ENV_FILE_PATH
        return str(ENV_FILE_PATH.parent.parent.joinpath(*configured[len(prefix):].split("/")))
    return configured
PORTFOLIO_FROM_DAY = 11          # SEBI: fund houses publish the month's portfolio by the 10th of the next month


def previous_month_end(today):
    return today.replace(day=1) - timedelta(days=1)


def run_portfolio_step(env, month_end, only_missing=True, force=False, amc=None):
    """Scheme portfolios of month_end for every fund house in portfolio_sources (only those not loaded yet when
    only_missing). Logged as an MF_PORTFOLIO run with a coverage line."""
    missing = _with_conn(env, mfdb.missing_portfolio_tables)
    if missing:   # checked before any download: nothing is fetched until the backend has created the tables
        logger.error(f"  [SKIPPED] scheme portfolios: table(s) {', '.join(missing)} not found -- start the tmt backend "
                     f"once so Liquibase 035 creates them, then run again.")
        return
    sources = portfolio_sources.SOURCES
    if amc:   # one-off runs: only the fund houses whose name contains this text (testing a new fund house)
        wanted = [w.strip().lower() for w in amc.split(",") if w.strip()]   # "Groww,Helios" = either
        sources = [s for s in sources if any(w in s["amc"].lower() for w in wanted)]
        if not sources:
            logger.error(f"  [SKIPPED] no fund house in portfolio_sources has {amc!r} in its name.")
            return
    if only_missing:
        loaded = _with_conn(env, mfdb.portfolio_amcs_loaded, month_end)
        sources = [s for s in sources if s["amc"] not in loaded]
        if not sources:
            return
    run_id = _with_conn(env, mfdb.start_run, mfdb.STEP_PORTFOLIO)
    logger.info(f"  Scheme portfolios of {month_end:%b-%Y}: {len(sources)} fund house(s) to load.")
    try:
        summary = portfolio_loader.load_month(lambda: get_connection(env), month_end, sources, force=force,
                                             archive_dir=resolve_data_dir(env[MF_PORTFOLIO_DIR_KEY]))
        loaded = _with_conn(env, mfdb.portfolio_amcs_loaded, month_end)
        failed = [a for a, v in summary.items() if v["error"] and a not in loaded]
        msg = (f"{month_end:%Y-%m}: {len(loaded)} of {len(portfolio_sources.SOURCES)} fund houses loaded"
               + (f"; pending / failed: {', '.join(failed)}" if failed else ""))
        holdings = sum(v["holdings"] for v in summary.values())
        _with_conn(env, lambda c: mfdb.finish_run(c, run_id, "SUCCESS" if not failed else "PARTIAL", msg,
                                                  latest_nav_date=month_end, nav_rows=holdings))
        logger.info(f"  {msg}")
    except Exception as e:  # noqa: BLE001
        logger.error(f"  [FAILED] scheme portfolios: {e}")
        _with_conn(env, lambda c: mfdb.finish_run(c, run_id, "FAILED", str(e), latest_nav_date=month_end))


HISTORY_CHUNK_DAYS = 7
HISTORY_PAUSE_SECONDS = 3


def backfill_history(env, days):
    """--backfill-days N: the last N days (see backfill_range)."""
    end = date.today()
    backfill_range(env, end - timedelta(days=days), end)


def missing_nav_ranges(covered, start, end):
    """Weekdays in [start, end] not in `covered`, grouped into contiguous ranges (each later split into 7-day chunks)."""
    ranges, cur_from, prev = [], None, None
    d = start
    while d <= end:
        missing = d.weekday() < 5 and d not in covered
        if missing and cur_from is None:
            cur_from = d
        if not missing and d.weekday() < 5 and cur_from is not None:
            ranges.append((cur_from, prev))
            cur_from = None
        if missing:
            prev = d
        d += timedelta(days=1)
    if cur_from is not None:
        ranges.append((cur_from, prev))
    return ranges


def catch_up_nav(env):
    """NAV history for the last FIRST_FILL_DAYS: every weekday not yet covered (by a daily file or a loaded history
    chunk) is fetched from AMFI's history download -- an empty database, an interrupted first fill (container restarted
    mid back-fill, 29-Nov-2026 in prod) and days missed while the laptop was off are all the same case. Run after the
    day's file (schemes first: history only adds NAVs of schemes TMT knows). Up to yesterday: today's NAVs come from
    the daily file."""
    today = datetime.now(IST).date()
    start, end = today - timedelta(days=FIRST_FILL_DAYS), today - timedelta(days=1)
    covered = _with_conn(env, mfdb.covered_nav_dates, start)
    ranges = missing_nav_ranges(covered, start, end)
    if not ranges:
        return
    days = sum((b - a).days + 1 for a, b in ranges)
    logger.info(f"  NAV history: {len(ranges)} gap(s) in the last {FIRST_FILL_DAYS} days ({days} days) -- loading them "
                f"from AMFI's history.")
    for frm, to in ranges:
        backfill_range(env, frm, to)


def backfill_range(env, start, end):
    """
    One-off NAV history back-fill (for 1M / 3M / 1Y returns and the NAV chart): AMFI's history download in 7-day
    chunks, oldest first, NAVs only (schemes come from the daily file). Each chunk is one transaction and logged as a
    run; a restarted back-fill skips chunks already loaded (power cut / shutdown safe).
    """
    done = _with_conn(env, mfdb.done_history_chunks)
    chunks, d = [], start
    while d <= end:
        to = min(end, d + timedelta(days=HISTORY_CHUNK_DAYS - 1))
        chunks.append((d, to))
        d = to + timedelta(days=1)
    todo = [c for c in chunks if (c[0].isoformat(), c[1].isoformat()) not in done]
    logger.info(f"NAV history back-fill {fmt_date(start)} -> {fmt_date(end)}: {len(chunks)} chunks of {HISTORY_CHUNK_DAYS} days, "
                f"{len(chunks) - len(todo)} already loaded, {len(todo)} to load.")
    total = 0
    for i, (frm, to) in enumerate(todo, start=1):
        wait_while_other_jobs_run(env)
        run_id = _with_conn(env, mfdb.start_run, mfdb.STEP_HISTORY)
        url = amfi_nav.AMFI_NAV_HISTORY_URL.format(frm=frm.strftime("%d-%b-%Y"), to=to.strftime("%d-%b-%Y"))
        try:
            def get():
                r = browser_get(url, timeout=(15, 300))
                if r.status_code != 200:
                    raise RuntimeError(f"AMFI returned HTTP {r.status_code}")
                return r.content
            content = call_with_retry(get, on_retry=lambda n, e: logger.warning(f"  [retry {n}] {e}"))
            parsed = amfi_nav.parse(content.decode("utf-8", errors="replace"), history=True)
            added = _with_conn(env, mfdb.save_nav_history, parsed.rows)
            total += added
            _with_conn(env, lambda c: mfdb.finish_run(c, run_id, "SUCCESS", f"from={frm.isoformat()}",
                                                      latest_nav_date=to, nav_rows=added, file_bytes=len(content)))
            logger.info(f"  [{i}/{len(todo)}] {fmt_date(frm)} - {fmt_date(to)}: {len(parsed.rows):,} NAVs read, {added:,} added.")
        except Exception as e:  # noqa: BLE001 -- the chunk is retried by the next back-fill run
            logger.error(f"  [{i}/{len(todo)}] {fmt_date(frm)} - {fmt_date(to)} FAILED: {e} -- re-run the back-fill to retry it.")
            try:
                _with_conn(env, lambda c: mfdb.finish_run(c, run_id, "FAILED", f"from={frm.isoformat()} {e}", latest_nav_date=to))
            except Exception:  # noqa: BLE001
                pass
        time.sleep(HISTORY_PAUSE_SECONDS)
    logger.info(f"NAV history back-fill finished: {total:,} NAV rows added.")


def run():
    parser = argparse.ArgumentParser(description="Mutual fund scheduler (AMFI NAVs)")
    parser.add_argument("--once", action="store_true", help="One NAV run now, then exit.")
    parser.add_argument("--force", action="store_true",
                        help="With --portfolios: reload every file even when unchanged (after a reader fix).")
    parser.add_argument("--portfolios", default=None, metavar="YYYY-MM",
                        help="One-off: load every fund house's scheme portfolio of that month (reloads changed files), then exit.")
    parser.add_argument("--amc", default=None, metavar="TEXT",
                        help="With --portfolios: only the fund houses whose name contains TEXT; several separated by commas "
                             "(e.g. \"Aditya Birla,DSP\").")
    parser.add_argument("--backfill-days", type=int, default=None,
                        help="One-off: load AMFI NAV history of the last N days (resumable), then exit.")
    args = parser.parse_args()

    with start_run_logging("mf_scheduler_main"):
        try:
            env = load_and_validate_env(extra_required=(MF_PORTFOLIO_DIR_KEY,))
        except EnvValidationError as e:
            logger.error(f"[FAILED] {e}")
            sys.exit(1)
        try:
            n = _with_conn(env, mfdb.close_abandoned_runs)
            if n:
                logger.warning(f"[RECOVERED] {n} run(s) left RUNNING by a stopped process marked ABANDONED; redoing.")
        except DbConnectionError as e:
            logger.warning(f"Could not check for abandoned runs at startup: {e}")

        if args.portfolios:
            y, m = (int(x) for x in args.portfolios.split("-"))
            month_end = (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1))
            wait_while_other_jobs_run(env)
            run_portfolio_step(env, month_end, only_missing=False, force=args.force, amc=args.amc)
            return

        if args.backfill_days:
            backfill_history(env, args.backfill_days)
            return

        if args.once:
            wait_while_other_jobs_run(env)
            run_nav_step(env)
            return

        logger.info(f"MF scheduler starting -- every evening {WINDOW_START[0]:02d}:{WINDOW_START[1]:02d}-"
                    f"{WINDOW_END[0]:02d}:{WINDOW_END[1]:02d} IST: AMFI NAVs (retried every {RETRY_SECONDS // 60} min until the "
                    f"day's NAVs are in), missed NAV dates caught up from AMFI's history, scheme portfolios of the latest two "
                    f"published months. Ctrl+C to stop.")
        portfolios_done_on = None
        bcs_waited_on = None
        topped_up_on = None      # evening whose first NAV read (top-up of late NAVs) is done
        recheck_due = None       # one more read of the day's file at this time
        try:
            while True:
                now = datetime.now(IST)
                if not in_window(now):
                    secs = seconds_until_window(now)
                    logger.info(f"  Next MF run at {fmt_datetime(now + timedelta(seconds=secs))} -- sleeping {round(secs / 3600, 1)} h.")
                    time.sleep(secs)
                    continue
                expected = expected_nav_date(now)
                try:
                    stored = _with_conn(env, mfdb.stored_nav_date)
                except DbConnectionError as e:
                    logger.warning(f"  DB not reachable ({e}) -- retrying in {RETRY_SECONDS // 60} min.")
                    time.sleep(RETRY_SECONDS)
                    continue
                today = now.date()
                reason = nav_read_reason(stored, expected, topped_up_on, today, recheck_due, now)
                if reason is None and portfolios_done_on == today:
                    secs = seconds_until_next_check(now)
                    if recheck_due is not None and recheck_due > now:
                        secs = min(secs, max(60, (recheck_due - now).total_seconds()))
                    logger.info(f"  NAVs of {fmt_date(expected)} already loaded -- next check at "
                                f"{fmt_datetime(now + timedelta(seconds=secs))} ({round(secs / 3600, 1)} h).")
                    time.sleep(secs)
                    continue
                if bcs_waited_on != today:          # first run of the evening: after BCS's signal
                    wait_for_bcs(env, now)
                    bcs_waited_on = today
                wait_while_other_jobs_run(env)
                logger.info("=" * 60)
                logger.info(f"  MF scheduler -- evening run for NAVs of {fmt_date(expected)} ({fmt_datetime(datetime.now(IST))})")
                logger.info("=" * 60)
                got = stored
                if reason is not None:
                    if reason != "new":
                        logger.info(f"  Re-reading the AMFI NAV file for NAVs added since the last read ({reason}).")
                    got = run_nav_step(env)
                    if got is not None:
                        topped_up_on = today
                        recheck_due = None
                        if reason == "new" and got >= expected:
                            recheck_due = recheck_time(datetime.now(IST))
                try:
                    catch_up_nav(env)
                except Exception as e:  # noqa: BLE001 -- the next run retries the missing chunks
                    logger.error(f"  [FAILED] NAV catch-up: {e}")
                if portfolios_done_on != today:      # once per evening: latest two published months, missing fund houses
                    for month_end in portfolio_months(today):
                        run_portfolio_step(env, month_end)
                    portfolios_done_on = today
                if got is not None and got >= expected:
                    continue  # loaded; the next loop iteration sleeps until tomorrow's window
                logger.info(f"  NAVs of {fmt_date(expected)} not complete yet (file has {fmt_date(got) if got else 'nothing new'}) "
                            f"-- retrying in {RETRY_SECONDS // 60} min.")
                time.sleep(RETRY_SECONDS)
        except KeyboardInterrupt:
            logger.info("\nShutting down.")


if __name__ == "__main__":
    run()
