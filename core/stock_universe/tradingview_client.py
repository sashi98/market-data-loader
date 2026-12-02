# core/stock_universe/tradingview_client.py
#
# Third-tier fallback for stock_universe enrichment -- used only when
# BOTH the NSE and BSE yfinance attempts (yfinance_client.
# fetch_fundamentals_for_isin) returned nothing for an isin. Queries
# TradingView's own screener API directly (no HTML scraping, no
# bot-detection issues like NSE's Akamai-blocked quote-equity endpoint).
#
# TMT-MDL-BUG-0021 (02-Dec-2026): this used to go through the
# tradingview-screener package, which was taken down from PyPI and GitHub
# that morning -- every market-data-loader image build failed on
# `pip install` (prod Jenkins #106/#107). The one query we used is now a
# plain POST to the same endpoint (https://scanner.tradingview.com/india/scan,
# the payload the package built: markets / symbols / options / columns /
# filter / range). Response checked live 02-Dec-2026 (TCS):
# {"totalCount": 1, "data": [{"s": "NSE:TCS", "d": [values in column order]}]}.
#
# Field names below are confirmed against real sources -- most against
# tradingview-screener's own official documentation
# (https://shner-elmo.github.io/TradingView-Screener/fields/stocks.html),
# and price_book_fq against an actual code example from a related
# library (tradingview-scraper) after the original guess for that field
# (price_to_book_ratio) was tested live against ACCPL and came back
# missing -- 7 of 8 expected fields worked, that one didn't. ONE field
# remains genuinely unconfirmed: return_on_equity_fq (a plausible guess
# following the same _fq suffix pattern as debt_to_equity/price_book_fq,
# but never independently verified -- it DID come back for ACCPL's live
# test, 27.6%, a plausible value, so treat it as corroborated by that
# one result rather than fully confirmed by documentation). If it's
# ever wrong for some other symbol, that field will simply never
# populate -- it will not raise an error, since the field-extraction
# loop below only reads whatever columns actually come back.
#
# CONFIRMED WORKING via a real live test against ACCPL (an NSE SME
# stock yfinance had zero data for) -- returned sector, industry,
# market cap, P/E, EPS, debt-to-equity, and ROE, all matching real
# published values (NSE's own site, TradingView's own screener UI).
#
# RETRY ADDED 2026-08-19: the screener call below (scan_one) now goes
# through core.retry.call_with_retry first, so a transient network blip
# (e.g. `curl: (16)`, an HTTP2 framing-layer error observed in a real
# production run -- see core/retry.py's own header comment for the full
# incident) gets a couple of extra attempts before this function's own
# exception finally propagates to the caller. This does NOT change what
# happens once every attempt is exhausted -- this function's existing
# contract (raises, never swallows) is unchanged; callers
# (stock_universe_update_listener.py's _resolve_nse_side) already wrap
# this call in their own try/except.

import requests

from core.browser_identity import BROWSER_USER_AGENT
from core.retry import call_with_retry, MAX_ATTEMPTS

SCAN_URL = "https://scanner.tradingview.com/india/scan"
SCAN_HEADERS = {
    "User-Agent": BROWSER_USER_AGENT,
    "Content-Type": "application/json",
    "Origin": "https://www.tradingview.com",
    "Referer": "https://www.tradingview.com/",
}
SCAN_TIMEOUT = (10, 30)


# Maps TradingView's own field name -> our stock_universe column name.
FIELD_MAP = {
    "sector": "sector",
    "industry": "industry",
    "market_cap_basic": "market_capitalization",
    "price_earnings_ttm": "price_to_earnings_ratio",
    "earnings_per_share_diluted_ttm": "eps",
    "debt_to_equity": "debt_to_equity_ratio",
    # "Dividend Yield Forward" per TradingView's own field label -- a
    # real semantic difference from yfinance's trailing dividendYield,
    # not just a naming quirk. Both end up in the same dividend_yield
    # column regardless of which tier populated it -- worth remembering
    # if the two ever look inconsistent for the same stock.
    "dividend_yield_recent": "dividend_yield",
    # UNCONFIRMED field name -- see this file's header comment.
    "return_on_equity_fq": "return_on_equity",
    # CONFIRMED via an actual code example from a related library
    # (tradingview-scraper's own README) after "price_to_book_ratio"
    # turned out wrong on a real live test -- ACCPL returned 7 of 8
    # expected fields with that guess, missing exactly this one.
    "price_book_fq": "price_to_book_ratio",
}

# The set of stock_universe columns TradingView can EVER fill, derived
# directly from FIELD_MAP above -- used by callers (
# stock_universe_update_listener.py's _resolve_nse_side/_resolve_bse_side)
# to decide whether TradingView is worth attempting even when official
# API + yfinance already returned SOME data, not just when the result
# is completely empty. CONFIRMED REAL gap this fixes: REXPIPES (NSE SME)
# got 6 fields from official+yfinance combined and TradingView was never
# even tried, despite being missing eps/return_on_equity/
# debt_to_equity_ratio/dividend_yield -- all fields TradingView actually
# covers. date_of_listing/earnings_date/index_list are deliberately NOT
# in this set -- TradingView never covers those regardless of how the
# gap-check is written, so there's no point treating a missing
# date_of_listing as a reason to spend a TradingView request.
TRADINGVIEW_COVERABLE_FIELDS = frozenset(FIELD_MAP.values())


def fetch_fundamentals_tradingview(symbol, exchange):
    """
    Queries TradingView's screener API for ONE specific symbol.

    symbol should be whichever text symbol is available for this isin
    (nse_symbol preferred, bse_symbol otherwise -- see
    stock_universe_update_listener.py's _worker for how the caller
    decides which to pass). exchange should be the STOCK_UNIVERSE
    exchange value ("NSE", "NSE SME", "BSE", "BSE SME") -- collapsed
    here to plain "NSE"/"BSE" for TradingView's own exchange filter,
    matching yfinance_client.build_ticker's identical NSE-family/
    BSE-family collapsing logic.

    Returns an empty dict (never None) if nothing came back, matching
    yfinance_client.fetch_fundamentals's own contract -- callers can
    treat "found nothing" the same way regardless of which tier answered.

    Raises whatever HTTP / network exception occurs, AFTER
    retrying a couple of times first (see core/retry.py and this file's
    own header comment) -- same design as yfinance_client.fetch_fundamentals:
    callers catch and log per-stock, this function does not swallow
    errors itself once retries are exhausted.
    """
    tv_exchange = "BSE" if (exchange or "").upper().startswith("BSE") else "NSE"

    tv_columns = list(FIELD_MAP.keys())

    def _run_query():
        # India market scope matters: a query without it scans only the
        # 'america' market and matches nothing for NSE / BSE symbols
        # (confirmed on the first live test of the old package version).
        return scan_one(symbol, tv_exchange, tv_columns)

    count, values = call_with_retry(
        _run_query,
        on_retry=lambda attempt, e: print(
            f"    [retry {attempt}/{MAX_ATTEMPTS}] TradingView {symbol}/{tv_exchange} -- {e}"
        ),
    )

    if count == 0 or not values:
        return {}

    fields = {}
    for tv_field, our_column in FIELD_MAP.items():
        value = values.get(tv_field)
        # None = TradingView has no value; NaN never comes from JSON but is
        # still dropped (value == value is False only for NaN).
        if value is not None and value == value:
            fields[our_column] = value

    return fields


def scan_one(symbol, tv_exchange, columns, session=None):
    """
    One TradingView screener query: the stock whose name == symbol on
    tv_exchange ("NSE" / "BSE"), India market. Returns (total_count,
    {column: value}) -- an empty dict when nothing matched. Raises on HTTP
    errors (requests.HTTPError) or an unexpected answer (ValueError), so
    call_with_retry / the caller handle it like any network failure.
    """
    payload = {
        "markets": ["india"],
        "symbols": {"query": {"types": []}, "tickers": []},
        "options": {"lang": "en"},
        "columns": list(columns),
        "filter": [
            {"left": "name", "operation": "equal", "right": symbol},
            {"left": "exchange", "operation": "equal", "right": tv_exchange},
        ],
        "range": [0, 1],
    }
    http = session or requests
    resp = http.post(SCAN_URL, json=payload, headers=SCAN_HEADERS, timeout=SCAN_TIMEOUT)
    resp.raise_for_status()
    answer = resp.json()
    if not isinstance(answer, dict) or "data" not in answer:
        raise ValueError(f"unexpected TradingView answer: {str(answer)[:200]}")
    rows = answer.get("data") or []
    if not rows:
        return int(answer.get("totalCount") or 0), {}
    values = rows[0].get("d") or []
    if len(values) != len(columns):
        raise ValueError(f"TradingView returned {len(values)} values for {len(columns)} columns")
    return int(answer.get("totalCount") or len(rows)), dict(zip(columns, values))
