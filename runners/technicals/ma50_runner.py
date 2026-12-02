# runners/technicals/ma50_runner.py
#
# ma50d / ma50w / ma50m's own runner -- STEP 8 of the scheduler. One runner module per MA window (9 / 50 / 200),
# each handling its 3 timeframes via _CONFIG below.
#
# MODE OF RECOMPUTE 2026-12-02 (TMT-MDL-US-0005-004) -- run() takes mode_of_recompute (FULL | SHADOW | INCREMENTAL,
# one setting per timeframe: MDL_MODE_OF_RECOMPUTE_MA_DAILY / _WEEKLY / _MONTHLY) and delegates to
# core/ma/ma_recompute.py, shared by the three MA runners. FULL is the previous behaviour, unchanged: the whole
# history from the scheduler's DEFAULT_START_DATE, in 180-day chunks (bounded memory).

from core.ma.ma_runner import run_ma
from core.recompute import mode as recompute_mode
from core.recompute import queue as recompute_queue

WINDOW = 50
COLUMN_NAME = "MA50"

# indicator_id -> (source_table, target_table, recompute_queue target)
_CONFIG = {
    "ma50d": ("bhav_copy_adjusted", "ma50d_workbook", recompute_queue.TARGET_MA50D),
    "ma50w": ("bhav_copy_w", "ma50w_workbook", recompute_queue.TARGET_MA50W),
    "ma50m": ("bhav_copy_m", "ma50m_workbook", recompute_queue.TARGET_MA50M),
}


def config(indicator_id):
    source_table, target_table, target = _CONFIG[indicator_id]
    return {"source_table": source_table, "target_table": target_table, "target": target,
            "window": WINDOW, "column": COLUMN_NAME}


def run(conn, indicator_id, start_date, end_date, mode_of_recompute=recompute_mode.FULL):
    """Recomputes indicator_id's MA50 workbook (both exchanges). True on success, False on failure."""
    return run_ma(conn, indicator_id, config(indicator_id), start_date, end_date, mode_of_recompute)
