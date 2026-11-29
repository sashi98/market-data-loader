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


def _catch_up(last, today, has_history=True):
    calls = []
    orig = (ms.backfill_range, ms._with_conn, ms.datetime)

    class FakeDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(today.year, today.month, today.day, 19, 0, tzinfo=tz)

    ms.backfill_range = lambda env, s, e: calls.append((s, e))
    ms._with_conn = lambda env, fn, *a: ({("2026-01-01", "2026-01-07")} if has_history else set())
    ms.datetime = FakeDT
    try:
        ms.catch_up_nav({}, last)
    finally:
        ms.backfill_range, ms._with_conn, ms.datetime = orig
    return calls


def test_catch_up_first_fill_and_gaps():
    mon = date(2026, 11, 30)
    assert _catch_up(None, mon) == [(mon - timedelta(days=365), mon)]                 # empty database
    assert _catch_up(date(2026, 11, 27), mon, has_history=False) == [(mon - timedelta(days=365), mon)]
    assert _catch_up(date(2026, 11, 27), mon) == []                                   # Fri loaded, Mon evening: nothing missed
    assert _catch_up(date(2026, 11, 24), mon) == [(date(2026, 11, 25), mon)]          # laptop off Wed-Fri
    assert _catch_up(date(2026, 11, 26), date(2026, 11, 28)) == [(date(2026, 11, 27), date(2026, 11, 28))]  # Sat: Fri missing


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
    print("all passed")
