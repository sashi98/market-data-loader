# tests/test_nse_corporate_actions_retry.py -- TMT-MDL-BUG-0023
# 03-Dec-2026 prod: NSE's firewall answered the corporate actions download with 403 "Access Denied" (plain requests),
# and STEP 3's window would have started at 04-Dec next cycle -- the failed day lost for good. NSE now goes through a
# Chrome-impersonating session (cookies kept), and STEP 3 reaches back to a failed range no later cycle made good.
# Run: python tests/test_nse_corporate_actions_retry.py (or pytest)

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests  # noqa: E402
import core.browser_identity as bi  # noqa: E402
from core.browser_identity import BrowserSession, BROWSER_USER_AGENT, IMPERSONATE  # noqa: E402
from core.corporate_actions import corporate_actions_downloader as dl  # noqa: E402
from core.corporate_actions.corporate_actions_persistence import earliest_unrecovered_failure  # noqa: E402


class Resp:
    def __init__(self, status=200, content=b"SYMBOL,PURPOSE,EX-DATE\nABC,Bonus 1:1,03-Dec-2026\n"):
        self.status_code, self.content = status, content
        self.text = content.decode()


class FakeCurlSession:
    def __init__(self, owner):
        self.owner = owner

    def get(self, url, **kw):
        self.owner.calls.append((url, kw))
        if self.owner.fail:
            raise RuntimeError("curl: (35) TLS connect error")
        return Resp()

    def close(self):
        self.owner.closed = True


class FakeCurl:
    def __init__(self, fail=False):
        self.calls, self.fail, self.closed, self.impersonate = [], fail, False, None

    def Session(self, impersonate=None):
        self.impersonate = impersonate
        return FakeCurlSession(self)


def test_r1_session_impersonates_chrome_and_keeps_one_session():
    curl = FakeCurl()
    s = BrowserSession(_curl=curl)
    s.get("https://www.nseindia.com/", headers={"User-Agent": "x", "Referer": "r"}, timeout=(10, 60))
    s.get("https://www.nseindia.com/api/corporates-corporateActions", params={"csv": "true"})
    s.close()
    assert s.impersonating and curl.impersonate == IMPERSONATE and curl.closed
    assert len(curl.calls) == 2                                       # warm-up + API on the same session (cookies)
    assert "User-Agent" not in curl.calls[0][1]["headers"]            # left to curl_cffi (matches the TLS fingerprint)
    assert curl.calls[0][1]["headers"]["Referer"] == "r" and curl.calls[0][1]["timeout"] == 70


def test_r2_curl_errors_surface_as_requests_errors():
    s = BrowserSession(_curl=FakeCurl(fail=True))
    try:
        s.get("https://www.nseindia.com/")
        raise AssertionError("expected an error")
    except requests.exceptions.RequestException as e:
        assert "TLS connect error" in str(e)


def test_r3_falls_back_to_requests_with_the_shared_user_agent():
    real = bi._curl_cffi
    bi._curl_cffi = lambda: None
    try:
        s = BrowserSession()
        seen = {}
        s._session.get = lambda url, headers=None, params=None, timeout=None: seen.update(headers=headers) or Resp()
        s.get("https://www.nseindia.com/", headers={"Referer": "r"})
        assert not s.impersonating and seen["headers"]["User-Agent"] == BROWSER_USER_AGENT
    finally:
        bi._curl_cffi = real


def test_r4_nse_csv_download_goes_through_the_browser_session():
    curl = FakeCurl()
    real = dl.BrowserSession
    dl.BrowserSession = lambda: BrowserSession(_curl=curl)
    try:
        rows = dl.download_nse_corporate_actions_csv(date(2026, 12, 3), date(2026, 12, 3))
    finally:
        dl.BrowserSession = real
    assert rows and rows[0]["SYMBOL"] == "ABC"
    assert curl.calls[0][0] == dl.NSE_HOME_URL and curl.calls[1][1]["params"]["from_date"] == "03-12-2026"


class FakeConn:
    def __init__(self, answer):
        self.answer, self.sql = answer, None

    def cursor(self):
        conn = self

        class Cur:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, params):
                conn.sql, conn.params = sql, params

            def fetchone(self):
                return (conn.answer,)
        return Cur()


def test_r5_earliest_unrecovered_failure_reads_failed_ranges_not_covered_by_a_success():
    conn = FakeConn(date(2026, 12, 3))
    assert earliest_unrecovered_failure(conn, "NSE", date(2026, 11, 2)) == date(2026, 12, 3)
    assert "run_status = 'FAILED'" in conn.sql and "run_status = 'SUCCESS'" in conn.sql and "NOT EXISTS" in conn.sql
    assert conn.params == ("NSE", date(2026, 11, 2))
    assert earliest_unrecovered_failure(FakeConn(None), "NSE", date(2026, 11, 2)) is None


def test_r6_step3_window_reaches_back_to_the_failed_day():
    import bhavcopy_scheduler_main as bcs
    real_conn, real_fail = bcs.get_connection, bcs.earliest_unrecovered_failure

    class C:
        def close(self):
            pass
    bcs.get_connection = lambda env: C()
    try:
        bcs.earliest_unrecovered_failure = lambda conn, ex, since: date(2026, 12, 3)
        assert bcs._corporate_actions_start({}, "NSE", date(2026, 12, 4), today=date(2026, 12, 4)) == date(2026, 12, 3)
        bcs.earliest_unrecovered_failure = lambda conn, ex, since: None
        assert bcs._corporate_actions_start({}, "NSE", date(2026, 12, 4), today=date(2026, 12, 4)) == date(2026, 12, 4)
    finally:
        bcs.get_connection, bcs.earliest_unrecovered_failure = real_conn, real_fail


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"[PASS] {name}")
            except Exception as e:  # noqa: BLE001
                failures += 1
                print(f"[FAIL] {name}: {e!r}")
    print("ALL PASSED" if not failures else f"{failures} FAILED")
    sys.exit(1 if failures else 0)
