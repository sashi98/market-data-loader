# tests/test_mf_scheduler.py -- TMT-MDL-US-0007 / 0008 (29-Nov-2026)
# Evening window (prod runs on a laptop that is off at night), expected NAV date, portfolio months, NAV catch-up.
# Run: python -m pytest tests/test_mf_scheduler.py -q

import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import mf_scheduler_main as ms  # noqa: E402


def at(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=ms.IST)


def test_window_is_evening_only():
    assert not ms.in_window(at(2026, 11, 30, 17, 29))
    assert ms.in_window(at(2026, 11, 30, 17, 30))
    assert ms.in_window(at(2026, 11, 30, 23, 59))
    assert not ms.in_window(at(2026, 12, 1, 0, 30))     # no overnight window any more
    assert not ms.in_window(at(2026, 11, 30, 10, 0))
    assert ms.seconds_until_window(at(2026, 11, 30, 10, 0)) == 7.5 * 3600


def test_expected_nav_date():
    # Monday 30-Nov-2026: before 21:00 -> Friday 27-Nov; from 21:00 -> Monday itself
    assert ms.expected_nav_date(at(2026, 11, 30, 18)) == date(2026, 11, 27)
    assert ms.expected_nav_date(at(2026, 11, 30, 21, 5)) == date(2026, 11, 30)
    # Sunday 29-Nov: Friday 27-Nov whatever the hour
    assert ms.expected_nav_date(at(2026, 11, 29, 22)) == date(2026, 11, 27)
    # Tuesday 18:00 -> Monday
    assert ms.expected_nav_date(at(2026, 12, 1, 18)) == date(2026, 11, 30)


def test_portfolio_months():
    assert ms.portfolio_months(date(2026, 11, 29)) == [date(2026, 10, 31), date(2026, 9, 30)]
    assert ms.portfolio_months(date(2026, 12, 5)) == [date(2026, 10, 31), date(2026, 9, 30)]    # Nov not due before the 11th
    assert ms.portfolio_months(date(2026, 12, 11)) == [date(2026, 11, 30), date(2026, 10, 31)]
    assert ms.portfolio_months(date(2027, 1, 15)) == [date(2026, 12, 31), date(2026, 11, 30)]


def test_missing_nav_ranges():
    d = date
    covered = {d(2026, 11, 23), d(2026, 11, 24), d(2026, 11, 27)}
    # Mon 23 .. Sun 29: Wed 25 + Thu 26 missing; weekend never counts
    assert ms.missing_nav_ranges(covered, d(2026, 11, 23), d(2026, 11, 29)) == [(d(2026, 11, 25), d(2026, 11, 26))]
    assert ms.missing_nav_ranges(set(), d(2026, 11, 28), d(2026, 11, 29)) == []
    assert ms.missing_nav_ranges(set(), d(2026, 11, 27), d(2026, 12, 1)) == [(d(2026, 11, 27), d(2026, 12, 1))]


def test_catch_up_resumes_interrupted_first_fill():
    """Prod 29-Nov-2026: 6 of 53 chunks loaded, then a restart -- the next evening loads the rest, not nothing."""
    today = date(2026, 11, 30)
    start = today - timedelta(days=ms.FIRST_FILL_DAYS)   # the whole kept history (TMT-MDL-BUG-0022: 380 days)
    covered = set()
    d = start
    while d <= start + timedelta(days=41):       # 6 chunks of 7 days
        covered.add(d)
        d += timedelta(days=1)
    covered.add(date(2026, 11, 27))               # the daily file
    calls = []
    orig = (ms.backfill_range, ms._with_conn, ms.datetime)

    class FakeDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 30, 19, 0, tzinfo=tz)
    ms.backfill_range = lambda env, s, e: calls.append((s, e))
    ms._with_conn = lambda env, fn, *a: covered
    ms.datetime = FakeDT
    try:
        ms.catch_up_nav({})
    finally:
        ms.backfill_range, ms._with_conn, ms.datetime = orig
    assert calls and calls[0][0] > start + timedelta(days=41) and calls[0][1] == date(2026, 11, 26), calls
    assert len(calls) == 1


def _wait(states, signals, hour_seq):
    """Runs wait_for_bcs with fake BCS state reads, fake signals and a fake clock."""
    from core import bcs_signal as bs
    orig = (bs.bcs_finished_since, bs.open_listener, bs.wait_for_signal, ms.datetime)
    states, signals, hours = list(states), list(signals), list(hour_seq)

    class FakeDT(datetime):
        @classmethod
        def now(cls, tz=None):
            h = hours.pop(0) if len(hours) > 1 else hours[0]
            return datetime(2026, 11, 30, h, 0, tzinfo=tz)

    class Conn:
        def close(self):
            pass
    bs.bcs_finished_since = lambda env, since: states.pop(0) if states else False
    bs.open_listener = lambda env: Conn()
    bs.wait_for_signal = lambda conn, secs: signals.pop(0) if signals else False
    ms.datetime = FakeDT
    try:
        return ms.wait_for_bcs({}, datetime(2026, 11, 30, 17, 30, tzinfo=ms.IST))
    finally:
        bs.bcs_finished_since, bs.open_listener, bs.wait_for_signal, ms.datetime = orig


def test_wait_for_bcs():
    assert _wait([True], [], [18]) == "record"                       # BCS already done (or MF restarted after it)
    assert _wait([False, False], [False, True], [18, 18, 18]) == "signal"   # waits, then the NOTIFY arrives
    assert _wait([False, False, False], [False, False], [18, 19, 21]) == "fallback"   # no BCS by 21:00


def test_bcs_finished_since_naive_timestamp():
    from core import bcs_signal as bs

    class Cur:
        def __init__(self, v):
            self.v = v

        def execute(self, *a):
            pass

        def fetchone(self):
            return (self.v,)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

    class Conn:
        def __init__(self, v):
            self.v = v

        def cursor(self):
            return Cur(self.v)

        def close(self):
            pass
    orig = bs.get_connection
    since = datetime(2026, 11, 30, 17, 0, tzinfo=ms.IST)
    try:
        bs.get_connection = lambda env: Conn(datetime(2026, 11, 30, 18, 12))        # naive IST, today 18:12
        assert bs.bcs_finished_since({}, since)
        bs.get_connection = lambda env: Conn(datetime(2026, 11, 29, 18, 12))        # yesterday's cycle
        assert not bs.bcs_finished_since({}, since)
        bs.get_connection = lambda env: Conn(None)
        assert not bs.bcs_finished_since({}, since)
    finally:
        bs.get_connection = orig


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
    print("all passed")


def test_next_check_waits_for_the_same_day_navs_at_21():
    """TMT-MDL-BUG-0019: prod 01-Dec 18:58 loaded 30-Nov's NAVs, then slept until 02-Dec 17:30 -- 01-Dec's NAVs a day late."""
    tue_1858 = datetime(2026, 12, 1, 18, 58, tzinfo=ms.IST)
    assert ms.seconds_until_next_check(tue_1858) == (2 * 60 + 2) * 60     # 18:58 -> 21:00
    tue_2130 = datetime(2026, 12, 1, 21, 30, tzinfo=ms.IST)       # day's NAVs in -> tomorrow's window
    assert ms.seconds_until_next_check(tue_2130) == ms.seconds_until_window(tue_2130)
    sat_1900 = datetime(2026, 12, 5, 19, 0, tzinfo=ms.IST)        # weekend: no same-day NAVs
    assert ms.seconds_until_next_check(sat_1900) == ms.seconds_until_window(sat_1900)
    # after 21:00 the expected date moves to today, so the loop runs the NAV step again
    assert ms.expected_nav_date(tue_2130) == date(2026, 12, 1)


def test_nav_read_reason_tops_up_and_rechecks():
    """TMT-MDL-BUG-0020: prod 01-Dec loaded 3,744 of ~8,700 NAVs at 22:35 and never read the file again."""
    d30, d01 = date(2026, 11, 30), date(2026, 12, 1)
    wed = date(2026, 12, 2)
    at = lambda d, h, m=0: datetime(d.year, d.month, d.day, h, m, tzinfo=ms.IST)   # noqa: E731
    # the day's file not in yet
    assert ms.nav_read_reason(d30, d01, d01, d01, None, at(d01, 21, 30)) == "new"
    # next evening 17:30: 01-Dec stored, expected 01-Dec -> still read once to pick up late NAVs
    assert ms.nav_read_reason(d01, d01, d01, wed, None, at(wed, 17, 30)) == "top-up"
    # topped up this evening, nothing due -> no read
    assert ms.nav_read_reason(d01, d01, wed, wed, None, at(wed, 18, 0)) is None
    # re-check an hour after the day's file came in
    due = at(d01, 23, 35)
    assert ms.nav_read_reason(d01, d01, d01, d01, due, at(d01, 23, 0)) is None
    assert ms.nav_read_reason(d01, d01, d01, d01, due, at(d01, 23, 36)) == "re-check"
    assert ms.nav_read_reason(None, d01, None, d01, None, at(d01, 18, 0)) == "new"


def test_recheck_time_stays_inside_the_window():
    assert ms.recheck_time(datetime(2026, 12, 1, 22, 35, tzinfo=ms.IST)) == datetime(2026, 12, 1, 23, 35, tzinfo=ms.IST)
    assert ms.recheck_time(datetime(2026, 12, 1, 23, 10, tzinfo=ms.IST)) is None   # past 23:59 -> next evening's top-up


def test_history_reaches_the_1y_base_nav():
    """TMT-MDL-BUG-0022: the 1Y return reads a NAV 365-372 days before the latest NAV date, which can itself be a few
    days old (late AMFI file, weekend) -- the kept history must reach that far."""
    assert ms.FIRST_FILL_DAYS >= 365 + 7 + 5
