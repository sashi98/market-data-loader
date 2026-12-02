# TMT-MDL-BUG-0021: TradingView screener query without the tradingview-screener package (taken down 02-Dec-2026).
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.stock_universe import tradingview_client as tv  # noqa: E402


class FakeResp:
    def __init__(self, payload, status=200):
        self._payload, self.status_code = payload, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, resp):
        self.resp, self.calls = resp, []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append((url, json, headers))
        return self.resp


COLS = list(tv.FIELD_MAP.keys())
# live answer for NSE:TCS on 02-Dec-2026, in FIELD_MAP column order
TCS = ["Technology Services", "Information Technology Services", 9421499595703, 17.6620823632263, 142.6389,
       0.100297513993243, None, 45.7921659619966, 7.660605352936553]


def test_scan_one_builds_the_india_query_and_maps_columns():
    s = FakeSession(FakeResp({"totalCount": 1, "data": [{"s": "NSE:TCS", "d": TCS}]}))
    count, values = tv.scan_one("TCS", "NSE", COLS, session=s)
    url, payload, headers = s.calls[0]
    assert url == "https://scanner.tradingview.com/india/scan"
    assert payload["markets"] == ["india"] and payload["range"] == [0, 1] and payload["columns"] == COLS
    assert {"left": "name", "operation": "equal", "right": "TCS"} in payload["filter"]
    assert {"left": "exchange", "operation": "equal", "right": "NSE"} in payload["filter"]
    assert headers["Content-Type"] == "application/json"
    assert count == 1 and values["sector"] == "Technology Services" and values["price_book_fq"] == 7.660605352936553


def test_scan_one_no_match_and_bad_answers():
    assert tv.scan_one("NOSUCH", "NSE", COLS, session=FakeSession(FakeResp({"totalCount": 0, "data": []}))) == (0, {})
    with pytest.raises(ValueError):
        tv.scan_one("TCS", "NSE", COLS, session=FakeSession(FakeResp({"error": "bad"})))
    with pytest.raises(ValueError):
        tv.scan_one("TCS", "NSE", COLS, session=FakeSession(FakeResp({"totalCount": 1, "data": [{"d": [1]}]})))
    with pytest.raises(RuntimeError):
        tv.scan_one("TCS", "NSE", COLS, session=FakeSession(FakeResp({}, status=429)))


def test_fetch_fundamentals_maps_to_stock_universe_columns(monkeypatch):
    seen = {}

    def fake_scan(symbol, exchange, columns):
        seen["args"] = (symbol, exchange)
        return 1, dict(zip(columns, TCS))

    monkeypatch.setattr(tv, "scan_one", fake_scan)
    fields = tv.fetch_fundamentals_tradingview("TCS", "NSE SME")
    assert seen["args"] == ("TCS", "NSE")
    assert fields["sector"] == "Technology Services"
    assert fields["price_to_earnings_ratio"] == 17.6620823632263
    assert "dividend_yield" not in fields            # None from TradingView -> not filled
    assert set(fields) <= tv.TRADINGVIEW_COVERABLE_FIELDS
    monkeypatch.setattr(tv, "scan_one", lambda *a: (0, {}))
    assert tv.fetch_fundamentals_tradingview("NOSUCH", "BSE") == {}
