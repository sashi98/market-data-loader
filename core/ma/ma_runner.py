# core/ma/ma_runner.py -- TMT-MDL-US-0005-004
# The part ma9_runner / ma50_runner / ma200_runner share: run one MA indicator in its mode_of_recompute
# (core/ma/ma_recompute.py) and record success / failure in indicators_registry, as before.

from core.date_format import fmt_date
from core.indicators.persistence import record_success, record_failure, covered_through
from core.ma import ma_recompute
from core.recompute import mode as recompute_mode


def run_ma(conn, indicator_id, cfg, start_date, end_date, mode_of_recompute):
    """True on success, False on failure (record_failure() already called)."""
    mode = recompute_mode.parse_mode(mode_of_recompute)
    print(f"  [{indicator_id}] {mode} recompute over {cfg['source_table']} "
          f"(range this cycle: {fmt_date(start_date)} to {fmt_date(end_date)}).")
    try:
        total_written = ma_recompute.run(conn, cfg, indicator_id, start_date, end_date, mode)
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        print(f"  [{indicator_id}] FAILED: {e}")
        record_failure(conn, indicator_id, end_date, str(e))
        print(f"  [{indicator_id}] Flipped to DEACTIVE -- stopping.")
        return False

    with conn.cursor() as cur:
        cur.execute(f"SELECT MAX(trade_date) FROM {cfg['target_table']}")
        new_max_date = cur.fetchone()[0]
    if new_max_date is not None:
        record_success(conn, indicator_id, covered_through(indicator_id, new_max_date, end_date))
    print(f"  [{indicator_id}] {mode} recompute complete -- {total_written:,} rows written. "
          f"Latest date now {fmt_date(new_max_date)}.")
    return True
