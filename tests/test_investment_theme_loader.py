# TMT-MDL-US-0010 -- investment theme inbox rules and the tmt publisher, no database or network needed.
# Run: python tests/test_investment_theme_loader.py   (or: python -m pytest tests/test_investment_theme_loader.py)

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import auth_client  # noqa: E402
from core.investment_themes.loader import process_inbox, describe, TransientError, STABLE_SECONDS  # noqa: E402
from core.investment_themes.publisher import ThemePublisher, PUBLISH_PATH  # noqa: E402

OK_BODY = {"themeId": 7, "themeName": "Nuclear India", "newTheme": True, "skipped": False, "versionNo": 1,
           "status": "READY", "stockCount": 12, "stocksAdded": 12, "stocksRemoved": 0,
           "unmatched": ["NPCIL (UNKNOWN)"], "warnings": [], "releaseNote": "New investment theme: Nuclear India."}


def _dir():
    d = Path(tempfile.mkdtemp())
    (d / "inbox").mkdir()
    return d


def _write(d, name, text='{"frontMatter": {"themeName": "Nuclear India"}}', age=600):
    p = d / "inbox" / name
    p.write_text(text, encoding="utf-8")
    t = time.time() - age
    os.utime(p, (t, t))
    return p


def _names(folder):
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def test_published_files_move_to_processed_oldest_first():
    d = _dir()
    _write(d, "B.json", age=100)
    _write(d, "A.json", age=200)
    sent = []

    def publish(p):
        sent.append(p.name)
        return 200, OK_BODY

    r = process_inbox(d, publish)
    assert sent == ["A.json", "B.json"], sent
    assert [n for n, _ in r.published] == ["A.json", "B.json"]
    assert _names(d / "processed") == ["A.json", "B.json"]
    assert _names(d / "inbox") == []
    assert r.failed == [] and r.stopped is None


def test_rejected_by_tmt_goes_to_failed_with_tmts_reason():
    d = _dir()
    _write(d, "BAD.json")
    r = process_inbox(d, lambda p: (400, {"message": "BAD.json: frontMatter.themeName is missing."}))
    assert _names(d / "failed") == ["BAD.json", "BAD.json.reason.txt"]
    reason = (d / "failed" / "BAD.json.reason.txt").read_text(encoding="utf-8")
    assert "HTTP 400" in reason and "themeName is missing" in reason
    assert r.failed[0][0] == "BAD.json"


def test_conflict_409_also_failed():
    d = _dir()
    _write(d, "X.json")
    process_inbox(d, lambda p: (409, {"message": "You have a private theme named 'X'."}))
    assert "X.json" in _names(d / "failed")


def test_backend_down_keeps_this_and_later_files_in_the_inbox():
    d = _dir()
    _write(d, "A.json", age=300)
    _write(d, "B.json", age=200)

    def publish(p):
        raise TransientError("TMT not reachable: connection refused")

    r = process_inbox(d, publish)
    assert _names(d / "inbox") == ["A.json", "B.json"]
    assert sorted(r.waiting) == ["A.json", "B.json"]
    assert "not reachable" in r.stopped
    assert _names(d / "processed") == [] and _names(d / "failed") == []


def test_server_error_stops_the_pass_without_losing_files():
    d = _dir()
    _write(d, "A.json", age=300)
    _write(d, "B.json", age=200)
    r = process_inbox(d, lambda p: (500, None))
    assert _names(d / "inbox") == ["A.json", "B.json"]
    assert "HTTP 500" in r.stopped


def test_downloads_in_progress_and_fresh_files_wait():
    d = _dir()
    _write(d, "A.json.crdownload")
    _write(d, "B.json", age=1)
    sent = []
    r = process_inbox(d, lambda p: (sent.append(p.name), (200, OK_BODY))[1])
    assert sent == []
    assert sorted(r.waiting) == ["A.json.crdownload", "B.json"]
    assert STABLE_SECONDS >= 5


def test_non_json_and_empty_files_fail_locally():
    d = _dir()
    _write(d, "report.md", "# not json")
    _write(d, "EMPTY.json", "")
    sent = []
    r = process_inbox(d, lambda p: (sent.append(p.name), (200, OK_BODY))[1])
    assert sent == []
    assert _names(d / "failed") == ["EMPTY.json", "EMPTY.json.reason.txt", "report.md", "report.md.reason.txt"]
    assert len(r.failed) == 2


def test_same_name_again_does_not_overwrite_in_processed():
    d = _dir()
    _write(d, "A.json")
    process_inbox(d, lambda p: (200, OK_BODY))
    _write(d, "A.json", '{"frontMatter": {"themeName": "Nuclear India"}, "x": 2}')
    process_inbox(d, lambda p: (200, OK_BODY))
    names = _names(d / "processed")
    assert len(names) == 2 and "A.json" in names, names


def test_describe_lines():
    assert "'Nuclear India' v1 published (new theme), 12 stock(s)" in describe("A.json", OK_BODY)
    assert "not in the stock universe: NPCIL (UNKNOWN)" in describe("A.json", OK_BODY)
    skipped = dict(OK_BODY, skipped=True, versionNo=3)
    assert "already version 3 of 'Nuclear India'" in describe("A.json", skipped)


# ── publisher ────────────────────────────────────────────────────────────────

class _Resp:
    def __init__(self, status, text=""):
        self.status_code = status
        self.text = text


ENV = {"TMT_APP_BASE_URL": "http://backend:8080/", "TMT_ADMIN_USER_ID": "admin", "TMT_ADMIN_PASSWORD": "x"}


def _file():
    d = _dir()
    return _write(d, "A.json")


def test_publisher_logs_in_once_posts_multipart_and_parses_the_answer():
    calls, logins = [], []

    def post(url, files=None, headers=None, timeout=None):
        calls.append((url, files["file"][0], headers["Authorization"]))
        return _Resp(200, '{"themeName": "Nuclear India", "versionNo": 1}')

    pub = ThemePublisher(ENV, post=post, login=lambda *a: logins.append(a) or "tok")
    p = _file()
    assert pub(p) == (200, {"themeName": "Nuclear India", "versionNo": 1})
    assert pub(p)[0] == 200
    assert len(logins) == 1, "token kept between files"
    assert calls[0] == ("http://backend:8080" + PUBLISH_PATH, "A.json", "Bearer tok")


def test_publisher_renews_an_expired_token_once():
    tokens = iter(["old", "new"])
    seen = []

    def post(url, files=None, headers=None, timeout=None):
        seen.append(headers["Authorization"])
        return _Resp(401) if headers["Authorization"] == "Bearer old" else _Resp(200, "{}")

    pub = ThemePublisher(ENV, post=post, login=lambda *a: next(tokens))
    assert pub(_file())[0] == 200
    assert seen == ["Bearer old", "Bearer new"]


def test_publisher_login_failure_and_5xx_are_transient():
    def bad_login(*a):
        raise auth_client.AuthError("Login failed: Scheduled maintenance is underway")

    pub = ThemePublisher(ENV, post=lambda *a, **k: _Resp(200, "{}"), login=bad_login)
    try:
        pub(_file())
        assert False, "expected TransientError"
    except TransientError as e:
        assert "maintenance" in str(e)

    pub = ThemePublisher(ENV, post=lambda *a, **k: _Resp(503, "busy"), login=lambda *a: "t")
    try:
        pub(_file())
        assert False, "expected TransientError"
    except TransientError as e:
        assert "503" in str(e)


def test_publisher_rejection_is_returned_not_raised():
    pub = ThemePublisher(ENV, post=lambda *a, **k: _Resp(400, '{"message": "no themeName"}'), login=lambda *a: "t")
    assert pub(_file()) == (400, {"message": "no themeName"})


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  [OK]   {name}")
            except Exception as e:  # noqa: BLE001
                failures += 1
                print(f"  [FAIL] {name}: {e!r}")
    print("all passed" if failures == 0 else f"{failures} failed")
    sys.exit(1 if failures else 0)
