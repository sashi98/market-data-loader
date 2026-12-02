# TMT-MDL-US-0005-004: MA 9 / 50 / 200 INCREMENTAL equals FULL -- no DB: the persistence calls are replaced by an
# in-memory source table and workbook (same row-selection rules as the SQL).
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.ma import ma_recompute as mr  # noqa: E402
from core.ma.ma_calculator import compute_ma  # noqa: E402
from core.recompute import queue as recompute_queue  # noqa: E402


def _source(n_days=260, start=date(2025, 1, 1), seed=3):
    rng = np.random.default_rng(seed)
    rows, d = [], start
    days = []
    while len(days) < n_days:
        if d.weekday() < 5:
            days.append(d)
        d += timedelta(days=1)
    for sid in ("S1", "S2", "S3", "S4"):
        price = 100.0
        for i, td in enumerate(days):
            if sid == "S4" and i < n_days - 3:      # S4: listed 3 days before the end (new stock)
                continue
            price *= 1 + rng.normal(0, 0.02)
            rows.append({"security_id": sid, "isin": f"IN{sid}", "exchange": "NSE", "symbol": sid,
                         "trade_date": td, "close": round(price, 2)})
    return pd.DataFrame(rows), days


class FakeDb:
    """Source table + stored workbook in memory; mirrors ma_persistence's SQL selection."""

    def __init__(self, source, stored):
        self.source, self.stored = source, stored

    def plan(self, conn, src, tgt, exchange, since):
        stocks = self.source[self.source["trade_date"] >= since]["security_id"].unique()
        out = []
        for sid in stocks:
            st = self.stored[(self.stored["security_id"] == sid) & (self.stored["trade_date"] < since)]["trade_date"]
            pr = self.source[(self.source["security_id"] == sid) & (self.source["trade_date"] < since)]["trade_date"]
            out.append({"security_id": sid, "anchor_date": st.max() if len(st) else None,
                        "prev_source_date": pr.max() if len(pr) else None})
        return pd.DataFrame(out, columns=["security_id", "anchor_date", "prev_source_date"])

    def closes(self, conn, src, exchange, start, end, window):
        in_range = self.source[(self.source["trade_date"] >= start) & (self.source["trade_date"] <= end)]
        frames = [in_range]
        for sid in in_range["security_id"].unique():
            before = self.source[(self.source["security_id"] == sid) & (self.source["trade_date"] < start)]
            frames.append(before.sort_values("trade_date").tail(window - 1))
        return pd.concat(frames, ignore_index=True).sort_values(["security_id", "trade_date"]).reset_index(drop=True)

    def history(self, conn, src, exchange, sids):
        return self.source[self.source["security_id"].isin(set(sids))].sort_values(["security_id", "trade_date"])


def _patch(monkeypatch, db):
    monkeypatch.setattr(mr.mp, "fetch_incremental_plan", db.plan)
    monkeypatch.setattr(mr.mp, "fetch_closes_for_ma", db.closes)
    monkeypatch.setattr(mr.mp, "fetch_full_history_for_ma", db.history)


def _cfg(window):
    return {"source_table": "bhav_copy_adjusted", "target_table": f"ma{window}d_workbook", "target": f"MA{window}D",
            "window": window, "column": f"MA{window}"}


def _assert_equal_to_full(result, full, column, since):
    want = full[full["trade_date"] >= since].set_index(["security_id", "trade_date"])[column]
    got = result[result["trade_date"] >= since].set_index(["security_id", "trade_date"])[column]
    assert set(got.index) == set(want.index)
    both = pd.concat([got.rename("got"), want.rename("want")], axis=1)
    nan_ok = both["got"].isna() == both["want"].isna()
    assert nan_ok.all()
    assert np.allclose(both["got"].dropna(), both["want"].dropna(), atol=1e-9)


def test_needs_whole_history():
    d1, d2 = date(2026, 11, 27), date(2026, 11, 30)
    assert mr.needs_whole_history(d2, d2) is False
    assert mr.needs_whole_history(d1, d2) is True        # stored MA rows stop before the last close
    assert mr.needs_whole_history(None, d2) is True      # closes but no stored MA row
    assert mr.needs_whole_history(None, None) is False   # new listing: nothing before `since`
    assert mr.needs_whole_history(pd.NaT, pd.NaT) is False


def test_incremental_equals_full_for_9_50_200(monkeypatch):
    source, days = _source()
    since = days[-2]                                     # workbook latest = yesterday (recomputed again) + today
    for window in (9, 50, 200):
        full = compute_ma(source, window, f"MA{window}")
        stored = full[full["trade_date"] <= since]        # what last night's run left
        _patch(monkeypatch, FakeDb(source, stored))
        result, list_a, fallback = mr.compute_incremental(None, _cfg(window), "NSE", since, days[-1], set())
        _assert_equal_to_full(result, full, f"MA{window}", since)
        assert list_a == 4 and fallback == 0             # S4 (new listing) needs no history before `since`


def test_gap_in_stored_rows_falls_back_to_whole_history(monkeypatch):
    source, days = _source()
    since = days[-1]
    full = compute_ma(source, 9, "MA9")
    stored = full[full["trade_date"] < since]
    stored = stored[~((stored["security_id"] == "S2") & (stored["trade_date"] == days[-2]))]   # a missed row
    _patch(monkeypatch, FakeDb(source, stored))
    result, list_a, fallback = mr.compute_incremental(None, _cfg(9), "NSE", since, days[-1], set())
    assert fallback == 1 and list_a == 3
    s2 = result[result["security_id"] == "S2"]
    assert s2["trade_date"].min() == days[0]              # rebuilt from the start, so the missed row is written
    _assert_equal_to_full(result, full, "MA9", since)


def test_list_b_stock_with_changed_history_is_rebuilt(monkeypatch):
    source, days = _source()
    since = days[-1]
    stored = compute_ma(source, 50, "MA50")
    stored = stored[stored["trade_date"] < since]
    adjusted = source.copy()                              # corporate action: S1's whole history halved (split)
    adjusted.loc[adjusted["security_id"] == "S1", "close"] /= 2
    full = compute_ma(adjusted, 50, "MA50")
    _patch(monkeypatch, FakeDb(adjusted, stored))
    result, list_a, fallback = mr.compute_incremental(None, _cfg(50), "NSE", since, days[-1], {"S1"})
    s1 = result[result["security_id"] == "S1"].set_index("trade_date")["MA50"].dropna()
    want = full[full["security_id"] == "S1"].set_index("trade_date")["MA50"].dropna()
    assert len(s1) == len(want) and np.allclose(s1.values, want.loc[s1.index].values)
    assert list_a == 3


def test_ma_targets_are_fed_by_step4_and_the_rollups():
    assert {"MA9D", "MA50D", "MA200D"} <= set(recompute_queue.DOWNSTREAM_OF_PRICE_ADJUSTMENT)
    assert set(recompute_queue.DOWNSTREAM_OF_ROLLUP["WEEKLY_ROLLUP"]) == {"RSI14W", "MA9W", "MA50W", "MA200W"}
    assert set(recompute_queue.DOWNSTREAM_OF_ROLLUP["MONTHLY_ROLLUP"]) == {"RSI14M", "MA9M", "MA50M", "MA200M"}


def test_runner_configs():
    from runners.technicals import ma9_runner, ma50_runner, ma200_runner
    assert ma9_runner.config("ma9w") == {"source_table": "bhav_copy_w", "target_table": "ma9w_workbook",
                                         "target": "MA9W", "window": 9, "column": "MA9"}
    assert ma200_runner.config("ma200m")["source_table"] == "bhav_copy_m"
    assert ma50_runner.config("ma50d")["target"] == "MA50D"
