# core/ma/ma_recompute.py -- TMT-MDL-US-0005-004
#
# MA 9 / 50 / 200 (daily / weekly / monthly) with mode_of_recompute, shared by ma9_runner, ma50_runner and
# ma200_runner (each passes a CONFIG: source table, workbook table, recompute_queue target, window, column).
#
#   FULL         every stock, whole history in 180-day chunks (the behaviour before TMT-MDL-US-0005-004).
#   INCREMENTAL  per exchange:
#                  since = the workbook's latest stored trade_date (the last day, or the still-open week / month,
#                          which the rollup has just rewritten) -- recomputed again, plus anything newer.
#                  list-A: a moving average carries no state, so each stock's rows from `since` on are recomputed
#                          from its own (window - 1) earlier closes + the new ones -- exactly FULL's rows, without
#                          the years before them.
#                  list-B: stocks queued in recompute_queue for this target (history rebuilt upstream: corporate
#                          action, new / back-dated data, spot-check failure) -> whole history, those stocks only.
#                  A_FALLBACK: a stock whose stored MA rows stop before its last close before `since` (missed rows,
#                          e.g. a failed run) -> whole history for that stock too.
#                Queue ALL (whole exchange) or an empty workbook -> FULL for that exchange.
#   SHADOW       FULL is written; the INCREMENTAL result is computed first, in memory, and compared with the rows
#                FULL wrote -> recompute_shadow_check + a verdict line.
#
# Crash safety (as RSI): every run queues ALL / RUN_INCOMPLETE for its target first and deletes it, with the list-B
# rows it read, only after both exchanges are written -- a run that dies midway makes the next run rebuild everything.
# INCREMENTAL also runs the spot check (TMT-MDL-US-0005-005): ~2% of the stocks recomputed in full and compared.

import gc
from datetime import timedelta

import pandas as pd

from core.date_format import fmt_date
from core.ma.ma_calculator import compute_ma
from core.ma import ma_persistence as mp
from core.recompute import mode as recompute_mode
from core.recompute import queue as recompute_queue
from core.recompute import shadow
from core.recompute import spot_check

EXCHANGES = ["NSE", "BSE"]
A_FALLBACK = "A_FALLBACK"
CHUNK_SIZE_DAYS = 180          # FULL: one fetch per exchange per 180 days (bounded memory, as before)
# MA columns are NUMERIC(20, 4): FULL's stored value and INCREMENTAL's unrounded float differ by < 0.00005
TOLERANCE = 0.00011


def needs_whole_history(anchor_date, prev_source_date):
    """
    True when a list-A stock's short recompute could differ from FULL: it has closes before `since` but its stored
    MA rows do not reach the last of them (no stored row at all, or a gap left by a missed / failed run).
    A stock with no close before `since` (new listing) has nothing earlier: its rows from `since` ARE its history.
    """
    if prev_source_date is None or pd.isna(prev_source_date):
        return False
    if anchor_date is None or pd.isna(anchor_date):
        return True
    return pd.Timestamp(anchor_date).date() != pd.Timestamp(prev_source_date).date()


def full_exchange(conn, cfg, exchange, start_date, end_date):
    """FULL recompute of one exchange, CHUNK_SIZE_DAYS at a time (each chunk fetched with its lookback). Rows written."""
    written = 0
    chunk_start = start_date
    while chunk_start <= end_date:
        chunk_end = min(chunk_start + timedelta(days=CHUNK_SIZE_DAYS - 1), end_date)
        df = mp.fetch_closes_for_ma(conn, cfg["source_table"], exchange, chunk_start, chunk_end, cfg["window"])
        if not df.empty:
            ma_df = compute_ma(df, cfg["window"], cfg["column"])
            ma_df = ma_df[(ma_df["trade_date"] >= chunk_start) & (ma_df["trade_date"] <= chunk_end)]
            if not ma_df.empty:
                written += mp.upsert_ma_workbook(conn, cfg["target_table"], ma_df, cfg["column"])
        chunk_start = chunk_end + timedelta(days=1)
        del df
    gc.collect()
    return written


def _whole_history(conn, cfg, exchange, security_ids):
    if not security_ids:
        return pd.DataFrame()
    df = mp.fetch_full_history_for_ma(conn, cfg["source_table"], exchange, security_ids)
    return compute_ma(df, cfg["window"], cfg["column"]) if not df.empty else pd.DataFrame()


def compute_incremental(conn, cfg, exchange, since, end_date, list_b):
    """INCREMENTAL result for one exchange (no writes): (DataFrame, list_a_count, fallback_count)."""
    plan = mp.fetch_incremental_plan(conn, cfg["source_table"], cfg["target_table"], exchange, since)
    list_b = {str(s) for s in list_b}
    fallback = set()
    for r in plan.itertuples(index=False):
        sid = str(r.security_id)
        if sid not in list_b and needs_whole_history(r.anchor_date, r.prev_source_date):
            fallback.add(sid)
    whole = list_b | fallback

    frames = []
    recent = mp.fetch_closes_for_ma(conn, cfg["source_table"], exchange, since, end_date, cfg["window"])
    list_a_count = 0
    if not recent.empty:
        recent = recent[~recent["security_id"].astype(str).isin(whole)]
        if not recent.empty:
            list_a_count = recent["security_id"].nunique()
            ma_df = compute_ma(recent, cfg["window"], cfg["column"])
            frames.append(ma_df[ma_df["trade_date"] >= since])
    rebuilt = _whole_history(conn, cfg, exchange, whole)
    if not rebuilt.empty:
        frames.append(rebuilt)
    columns = ["security_id", "isin", "exchange", "symbol", "trade_date", cfg["column"]]
    frames = [f for f in frames if not f.empty]
    result = pd.concat(frames, ignore_index=True)[columns] if frames else pd.DataFrame(columns=columns)
    return result, list_a_count, len(fallback)


def _compare(conn, cfg, exchange, candidate, cycle_trade_date, list_a_count, list_b_count):
    actual = mp.fetch_stored_ma(conn, cfg["target_table"], exchange, cfg["column"], candidate)
    result = shadow.compare(candidate, actual, ["security_id", "trade_date"], [cfg["column"]], {cfg["column"]: TOLERANCE})
    print(f"  {shadow.record(conn, cycle_trade_date, cfg['target'], exchange, result, list_a_count, list_b_count)}")


def _spot_check(conn, cfg, exchange, cycle_trade_date, list_b):
    sids = mp.exchange_security_ids(conn, cfg["source_table"], exchange)
    sample = spot_check.select_sample(sids, cycle_trade_date, exclude=list_b)
    spot_check.check(conn, cycle_trade_date, cfg["target"], exchange, cfg["target"], sample, len(sids),
                     lambda s: _whole_history(conn, cfg, exchange, s),
                     lambda truth: mp.fetch_stored_ma(conn, cfg["target_table"], exchange, cfg["column"], truth),
                     ["security_id", "trade_date"], [cfg["column"]], {cfg["column"]: TOLERANCE})


def run(conn, cfg, indicator_id, start_date, end_date, mode_of_recompute):
    """Recomputes cfg's MA workbook for both exchanges in the given mode. Raises on failure; returns rows written."""
    mode = recompute_mode.parse_mode(mode_of_recompute)
    target = cfg["target"]

    plans = {}
    for exchange in EXCHANGES:
        queued = recompute_queue.fetch_queued(conn, exchange, target)
        since = mp.latest_stored_date(conn, cfg["target_table"], exchange)
        plans[exchange] = (queued, since)
        recompute_queue.enqueue(conn, exchange, [target], {recompute_queue.ALL: recompute_queue.RUN_INCOMPLETE},
                                detail=f"{indicator_id} {fmt_date(end_date)}")

    total_written = 0
    for exchange in EXCHANGES:
        queued, since = plans[exchange]
        whole_exchange = recompute_queue.ALL in queued or since is None
        list_b = set() if whole_exchange else {str(s) for s in queued}
        reason = queued.get(recompute_queue.ALL, "workbook empty") if whole_exchange else None

        candidate, list_a_count, fallback_count = pd.DataFrame(), 0, 0
        if mode == recompute_mode.SHADOW and not whole_exchange:
            candidate, list_a_count, fallback_count = compute_incremental(conn, cfg, exchange, since, end_date, list_b)
            print(f"  [{indicator_id}/{exchange}] SHADOW: INCREMENTAL computed in memory from {fmt_date(since)} -- "
                  f"list-A {list_a_count:,} | list-B {len(list_b):,} | {A_FALLBACK} {fallback_count:,} "
                  f"({len(candidate):,} rows).")

        if mode in (recompute_mode.FULL, recompute_mode.SHADOW) or whole_exchange:
            if mode == recompute_mode.INCREMENTAL:
                print(f"  [{indicator_id}/{exchange}] INCREMENTAL fell back to FULL ({reason}).")
            total_written += full_exchange(conn, cfg, exchange, start_date, end_date)
        else:
            result, list_a_count, fallback_count = compute_incremental(conn, cfg, exchange, since, end_date, list_b)
            written = mp.upsert_ma_workbook(conn, cfg["target_table"], result, cfg["column"]) if not result.empty else 0
            total_written += written
            print(f"  [{indicator_id}/{exchange}] INCREMENTAL from {fmt_date(since)} -- list-A {list_a_count:,} | "
                  f"list-B {len(list_b):,} | {A_FALLBACK} {fallback_count:,} -- {written:,} rows written.")
            _spot_check(conn, cfg, exchange, end_date, list_b)

        if mode == recompute_mode.SHADOW and not whole_exchange:
            _compare(conn, cfg, exchange, candidate, end_date, list_a_count, len(list_b))
        elif mode == recompute_mode.SHADOW:
            print(f"  [{indicator_id}/{exchange}] SHADOW: nothing to compare ({reason}) -- INCREMENTAL would rebuild everything too.")

    for exchange in EXCHANGES:
        queued, _ = plans[exchange]
        recompute_queue.clear(conn, exchange, target, set(queued) | {recompute_queue.ALL})
    return total_written
