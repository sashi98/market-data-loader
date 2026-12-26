# core/scan_snapshot/scan_snapshot.py -- TMT-US-0055 (26-Dec-2026)
#
# BCS STEP 9 -- fills the latest-indicators snapshot that tmt's scanners read for stage 1
# (scan_latest_values + scan_latest_values_metadata, created by tmt Liquibase 043).
# Sashikant: "the tables should only be populated by BCS at its last step" -- tmt only reads them.
#
#   - One row per bhav_copy_adjusted row of the latest daily date of its exchange, with that day's prices
#     and the indicator rows tmt's live scan query joins: RSI 14 d/w/m, RSI SMA, previous daily RSI,
#     MA 9/50/200 d/w/m. Each *_date column is the trade_date of the indicator row found (NULL = no row),
#     so tmt can tell "no row" from "row with an empty value", exactly like its LEFT JOINs.
#   - The joins below are the SAME as tmt's ScanQueryGenerator.INDICATOR_JOINS (only the date parameters are
#     written %(x)s::date instead of CAST(:x AS date)). Change one, change the other: tmt's live query and
#     this snapshot must read the same rows (dev check 25-Dec-2026: 8,235 rows, 0 differences).
#   - scan_latest_values_metadata (id = 1) records the 6 dates it was built for; tmt uses the snapshot only
#     while those equal the latest loaded dates, otherwise it scans live (slower, never stale).
#   - One transaction: DELETE + INSERT + metadata. Running scans keep seeing the previous rows until COMMIT.

import logging
import time

logger = logging.getLogger("scan_snapshot")


class ScanSnapshotError(Exception):
    """Raised when reading the latest dates or building the snapshot fails. missing_tables = the snapshot
    tables do not exist yet (tmt Liquibase 043 not deployed) -- BCS then skips the step instead of failing."""

    def __init__(self, message, missing_tables=False):
        super().__init__(message)
        self.missing_tables = missing_tables


def _error(message, e):
    return ScanSnapshotError(f"{message}: {e}", missing_tables=getattr(e, "pgcode", None) == "42P01")


# The same three lookups tmt's ScanQueryExecutor.resolveScanDates() uses.
DAILY_DATES_SQL = "SELECT exchange, latest_trade_date FROM bhav_copy_adjusted_metadata"
WEEKLY_DATES_SQL = ("SELECT exchange, MAX(trade_date) FROM bhav_copy_w_metadata "
                    "WHERE upload_status = 'SUCCESS' GROUP BY exchange")
MONTHLY_DATES_SQL = ("SELECT exchange, MAX(trade_date) FROM bhav_copy_m_metadata "
                     "WHERE upload_status = 'SUCCESS' GROUP BY exchange")

DATE_KEYS = ("dailyDateNSE", "dailyDateBSE", "weeklyDateNSE", "weeklyDateBSE", "monthlyDateNSE", "monthlyDateBSE")

METADATA_SQL = ("SELECT daily_nse, daily_bse, weekly_nse, weekly_bse, monthly_nse, monthly_bse "
                "FROM scan_latest_values_metadata WHERE id = 1")

BUILD_SQL = """
INSERT INTO scan_latest_values (
    isin, exchange, security_id, trade_date, open, high, low, close, last, prev_close, tot_trd_qty,
    rsi_d_date, rsi14_day, rsi_sma14_day, rsi14_day_prev,
    rsi_w_date, rsi14_week, rsi_m_date, rsi14_month,
    ma9_d_date, ma9_day, ma9_w_date, ma9_week, ma9_m_date, ma9_month,
    ma50_d_date, ma50_day, ma50_w_date, ma50_week, ma50_m_date, ma50_month,
    ma200_d_date, ma200_day, ma200_w_date, ma200_week, ma200_m_date, ma200_month)
SELECT
    ba.source_isin, ba.exchange, ba.security_id, ba.trade_date, ba.open, ba.high, ba.low, ba.close,
    ba.last, ba.prev_close, ba.tot_trd_qty,
    rsi.trade_date, rsi.rsi14, rsi.rsi_sma14, rsi_prev.rsi14,
    rsi_week.trade_date, rsi_week.rsi14, rsi_month.trade_date, rsi_month.rsi14,
    ma9_day.trade_date, ma9_day.ma9, ma9_week.trade_date, ma9_week.ma9, ma9_month.trade_date, ma9_month.ma9,
    ma50_day.trade_date, ma50_day.ma50, ma50_week.trade_date, ma50_week.ma50, ma50_month.trade_date, ma50_month.ma50,
    ma200_day.trade_date, ma200_day.ma200, ma200_week.trade_date, ma200_week.ma200, ma200_month.trade_date, ma200_month.ma200
FROM bhav_copy_adjusted ba

LEFT JOIN rsi14d_workbook rsi
       ON ba.security_id = rsi.security_id AND ba.exchange = rsi.exchange
      AND rsi.trade_date = ba.trade_date

LEFT JOIN LATERAL (
        SELECT q.rsi14
          FROM rsi14d_workbook q
         WHERE q.security_id = rsi.security_id AND q.exchange = rsi.exchange AND q.trade_date < rsi.trade_date
         ORDER BY q.trade_date DESC
         LIMIT 1
) rsi_prev ON TRUE

LEFT JOIN rsi14w_workbook rsi_week
       ON ba.security_id = rsi_week.security_id AND ba.exchange = rsi_week.exchange
      AND rsi_week.trade_date = CASE WHEN ba.exchange = 'NSE' THEN %(weeklyDateNSE)s::date ELSE %(weeklyDateBSE)s::date END

LEFT JOIN rsi14m_workbook rsi_month
       ON ba.security_id = rsi_month.security_id AND ba.exchange = rsi_month.exchange
      AND rsi_month.trade_date = CASE WHEN ba.exchange = 'NSE' THEN %(monthlyDateNSE)s::date ELSE %(monthlyDateBSE)s::date END

LEFT JOIN ma9d_workbook ma9_day
       ON ba.security_id = ma9_day.security_id AND ba.exchange = ma9_day.exchange
      AND ma9_day.trade_date = ba.trade_date
LEFT JOIN ma9w_workbook ma9_week
       ON ba.security_id = ma9_week.security_id AND ba.exchange = ma9_week.exchange
      AND ma9_week.trade_date = CASE WHEN ba.exchange = 'NSE' THEN %(weeklyDateNSE)s::date ELSE %(weeklyDateBSE)s::date END
LEFT JOIN ma9m_workbook ma9_month
       ON ba.security_id = ma9_month.security_id AND ba.exchange = ma9_month.exchange
      AND ma9_month.trade_date = CASE WHEN ba.exchange = 'NSE' THEN %(monthlyDateNSE)s::date ELSE %(monthlyDateBSE)s::date END

LEFT JOIN ma50d_workbook ma50_day
       ON ba.security_id = ma50_day.security_id AND ba.exchange = ma50_day.exchange
      AND ma50_day.trade_date = ba.trade_date
LEFT JOIN ma50w_workbook ma50_week
       ON ba.security_id = ma50_week.security_id AND ba.exchange = ma50_week.exchange
      AND ma50_week.trade_date = CASE WHEN ba.exchange = 'NSE' THEN %(weeklyDateNSE)s::date ELSE %(weeklyDateBSE)s::date END
LEFT JOIN ma50m_workbook ma50_month
       ON ba.security_id = ma50_month.security_id AND ba.exchange = ma50_month.exchange
      AND ma50_month.trade_date = CASE WHEN ba.exchange = 'NSE' THEN %(monthlyDateNSE)s::date ELSE %(monthlyDateBSE)s::date END

LEFT JOIN ma200d_workbook ma200_day
       ON ba.security_id = ma200_day.security_id AND ba.exchange = ma200_day.exchange
      AND ma200_day.trade_date = ba.trade_date
LEFT JOIN ma200w_workbook ma200_week
       ON ba.security_id = ma200_week.security_id AND ba.exchange = ma200_week.exchange
      AND ma200_week.trade_date = CASE WHEN ba.exchange = 'NSE' THEN %(weeklyDateNSE)s::date ELSE %(weeklyDateBSE)s::date END
LEFT JOIN ma200m_workbook ma200_month
       ON ba.security_id = ma200_month.security_id AND ba.exchange = ma200_month.exchange
      AND ma200_month.trade_date = CASE WHEN ba.exchange = 'NSE' THEN %(monthlyDateNSE)s::date ELSE %(monthlyDateBSE)s::date END
WHERE ((ba.exchange = 'NSE' AND ba.trade_date = %(dailyDateNSE)s::date)
    OR (ba.exchange <> 'NSE' AND ba.trade_date = %(dailyDateBSE)s::date))
"""

SAVE_METADATA_SQL = """
INSERT INTO scan_latest_values_metadata (id, daily_nse, daily_bse, weekly_nse, weekly_bse, monthly_nse, monthly_bse,
                                         built_at, row_count, build_ms)
VALUES (1, %(dailyDateNSE)s, %(dailyDateBSE)s, %(weeklyDateNSE)s, %(weeklyDateBSE)s, %(monthlyDateNSE)s,
        %(monthlyDateBSE)s, now(), %(rows)s, %(ms)s)
ON CONFLICT (id) DO UPDATE SET
    daily_nse = EXCLUDED.daily_nse, daily_bse = EXCLUDED.daily_bse,
    weekly_nse = EXCLUDED.weekly_nse, weekly_bse = EXCLUDED.weekly_bse,
    monthly_nse = EXCLUDED.monthly_nse, monthly_bse = EXCLUDED.monthly_bse,
    built_at = EXCLUDED.built_at, row_count = EXCLUDED.row_count, build_ms = EXCLUDED.build_ms
"""


def _by_exchange(cur, sql):
    cur.execute(sql)
    return {row[0]: row[1] for row in cur.fetchall() if row[0] is not None}


def latest_dates(conn):
    """The 6 latest loaded dates (daily / weekly / monthly x NSE / BSE), keyed like DATE_KEYS."""
    try:
        with conn.cursor() as cur:
            daily = _by_exchange(cur, DAILY_DATES_SQL)
            weekly = _by_exchange(cur, WEEKLY_DATES_SQL)
            monthly = _by_exchange(cur, MONTHLY_DATES_SQL)
    except Exception as e:  # noqa: BLE001
        raise _error("could not read the latest loaded dates", e) from e
    return {
        "dailyDateNSE": _as_date(daily.get("NSE")), "dailyDateBSE": _as_date(daily.get("BSE")),
        "weeklyDateNSE": _as_date(weekly.get("NSE")), "weeklyDateBSE": _as_date(weekly.get("BSE")),
        "monthlyDateNSE": _as_date(monthly.get("NSE")), "monthlyDateBSE": _as_date(monthly.get("BSE")),
    }


def _as_date(value):
    return value.date() if hasattr(value, "date") and callable(value.date) else value


def built_for(conn):
    """The 6 dates the current snapshot was built for, or None when it was never built."""
    try:
        with conn.cursor() as cur:
            cur.execute(METADATA_SQL)
            row = cur.fetchone()
    except Exception as e:  # noqa: BLE001
        conn.rollback()
        raise _error("could not read scan_latest_values_metadata", e) from e
    return None if row is None else dict(zip(DATE_KEYS, row))


def is_stale(conn):
    """True when the snapshot is missing or was built for other dates than the latest loaded ones."""
    return needs_build(built_for(conn), latest_dates(conn))


def needs_build(built, latest):
    """Pure decision (tests): nothing loaded yet -> no build; never built or any date differs -> build."""
    if latest.get("dailyDateNSE") is None and latest.get("dailyDateBSE") is None:
        return False
    return built != latest


def build(conn):
    """Rebuilds the snapshot for the latest loaded dates in one transaction. Returns (rows, ms)."""
    dates = latest_dates(conn)
    start = time.time()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM scan_latest_values")
            cur.execute(BUILD_SQL, dates)
            rows = cur.rowcount
            ms = int((time.time() - start) * 1000)
            cur.execute(SAVE_METADATA_SQL, {**dates, "rows": rows, "ms": ms})
        conn.commit()
    except Exception as e:  # noqa: BLE001
        conn.rollback()
        raise _error("building the scan snapshot failed", e) from e
    logger.info(f"  Scan snapshot: {rows} row(s) for daily NSE {dates['dailyDateNSE']} / BSE "
                f"{dates['dailyDateBSE']} built in {ms} ms.")
    return rows, ms
