# tests/test_scan_snapshot.py -- TMT-US-0055: BCS STEP 9, the scanners' latest-indicators snapshot
import datetime as dt
import re

import pytest

from core.scan_snapshot import scan_snapshot as ss

D = dt.date(2026, 12, 24)
LATEST = {"dailyDateNSE": D, "dailyDateBSE": D, "weeklyDateNSE": dt.date(2026, 12, 21),
          "weeklyDateBSE": dt.date(2026, 12, 21), "monthlyDateNSE": dt.date(2026, 12, 1),
          "monthlyDateBSE": dt.date(2026, 12, 1)}


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.rowcount = 0
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.conn.executed.append((sql, params))
        if self.conn.fail_on and self.conn.fail_on in sql:
            raise self.conn.error
        if sql == ss.DAILY_DATES_SQL:
            self._rows = [("NSE", dt.datetime(2026, 12, 24)), ("BSE", D)]
        elif sql == ss.WEEKLY_DATES_SQL:
            self._rows = [("NSE", LATEST["weeklyDateNSE"]), ("BSE", LATEST["weeklyDateBSE"])]
        elif sql == ss.MONTHLY_DATES_SQL:
            self._rows = [("NSE", LATEST["monthlyDateNSE"]), ("BSE", LATEST["monthlyDateBSE"])]
        elif sql == ss.METADATA_SQL:
            self._rows = [] if self.conn.metadata is None else [self.conn.metadata]
        elif sql is ss.BUILD_SQL:
            self.rowcount = 7992

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class FakeConn:
    def __init__(self, metadata=None, fail_on=None, error=None):
        self.metadata = metadata
        self.fail_on = fail_on
        self.error = error
        self.executed = []
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


class PgError(Exception):
    def __init__(self, msg, pgcode):
        super().__init__(msg)
        self.pgcode = pgcode


def test_build_sql_inserts_as_many_values_as_columns():
    sql = ss.BUILD_SQL
    columns = sql[sql.index("(") + 1:sql.index(")")].split(",")
    values = sql[sql.index("SELECT") + 6:sql.index("FROM bhav_copy_adjusted ba")].split(",")
    assert len(columns) == len(values) == 37


def test_build_sql_uses_every_date_and_no_java_style_parameter():
    assert set(re.findall(r"%\((\w+)\)s", ss.BUILD_SQL)) == set(ss.DATE_KEYS)
    assert not re.search(r"(?<!:):\w", ss.BUILD_SQL)       # no :name left from the Java text (:: casts are fine)
    for alias in ("rsi", "rsi_prev", "rsi_week", "rsi_month", "ma9_day", "ma9_week", "ma9_month", "ma50_day",
                  "ma50_week", "ma50_month", "ma200_day", "ma200_week", "ma200_month"):
        assert re.search(r"\b" + alias + r"( ON TRUE)?\s*\n", ss.BUILD_SQL.replace(") " + alias, " " + alias)), alias


def test_latest_dates_turns_timestamps_into_dates():
    assert ss.latest_dates(FakeConn()) == LATEST


def test_needs_build():
    assert ss.needs_build(None, LATEST) is True                         # never built
    assert ss.needs_build(dict(LATEST), LATEST) is False                # current
    assert ss.needs_build({**LATEST, "dailyDateNSE": dt.date(2026, 12, 23)}, LATEST) is True
    assert ss.needs_build({**LATEST, "monthlyDateBSE": dt.date(2026, 11, 3)}, LATEST) is True
    assert ss.needs_build(None, {k: None for k in ss.DATE_KEYS}) is False  # nothing loaded yet


def test_is_stale_reads_the_metadata_row():
    assert ss.is_stale(FakeConn(metadata=None)) is True
    assert ss.is_stale(FakeConn(metadata=tuple(LATEST[k] for k in ss.DATE_KEYS))) is False


def test_build_deletes_inserts_and_records_the_dates_in_one_transaction():
    conn = FakeConn()
    rows, ms = ss.build(conn)
    sqls = [s for s, _ in conn.executed]
    assert rows == 7992 and ms >= 0
    assert sqls.index("DELETE FROM scan_latest_values") < sqls.index(ss.BUILD_SQL) < sqls.index(ss.SAVE_METADATA_SQL)
    build_params = dict(conn.executed)[ss.BUILD_SQL]
    assert build_params == LATEST
    save_params = dict(conn.executed)[ss.SAVE_METADATA_SQL]
    assert save_params["rows"] == 7992 and save_params["dailyDateBSE"] == D
    assert conn.commits == 1 and conn.rollbacks == 0


def test_build_failure_rolls_back_and_flags_missing_tables():
    conn = FakeConn(fail_on="DELETE FROM scan_latest_values",
                    error=PgError('relation "scan_latest_values" does not exist', "42P01"))
    with pytest.raises(ss.ScanSnapshotError) as e:
        ss.build(conn)
    assert e.value.missing_tables is True
    assert conn.commits == 0 and conn.rollbacks == 1

    conn = FakeConn(fail_on="INSERT INTO scan_latest_values", error=PgError("out of memory", "53200"))
    with pytest.raises(ss.ScanSnapshotError) as e:
        ss.build(conn)
    assert e.value.missing_tables is False
