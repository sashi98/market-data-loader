# tests/test_mf_portfolio.py -- TMT-MDL-US-0008
# Generic portfolio reader (SBI- and HDFC-style layouts), scheme types, unit conversion, month link patterns.
# The SBI Oct-2026 file is used when present (data/mf_samples, not in git). Run: python tests/test_mf_portfolio.py

import pytest
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.mutual_funds import portfolio_parser as pp  # noqa: E402
from core.mutual_funds import portfolio_sources as ps  # noqa: E402
from core.mutual_funds.portfolio_loader import find_links  # noqa: E402

ADANI = "INE423A01024"

SBI_STYLE = [
    [None, "SBI Mutual Fund", "007", "Back to Index"],
    [None, "SCHEME NAME :", "SBI Aggressive Hybrid Fund (Erstwhile known as SBI Equity Hybrid Fund)"],
    [None, "PORTFOLIO STATEMENT AS ON :", "2026-10-31"],
    [None, "Name of the Instrument / Issuer", "ISIN", "Rating / Industry^", "Quantity", "Market value\n(Rs. in Lakhs)", "% to AUM"],
    [None, "EQUITY & EQUITY RELATED"],
    ["100418", "Adani Enterprises Ltd.", ADANI, "Metals & Minerals Trading", 7460874, 192445.78, 2.24],
    ["100001", "Some Bond 7.5% 2030", "INE001A07TM4", "CRISIL AAA", 500, 5100.0, 0.06],
    [None, "Total", None, None, None, 999999, 100],
]

HDFC_STYLE = [
    ["HDFC Flexi Cap Fund (An open ended equity scheme investing across large cap, mid cap & small cap stocks)"] * 3,
    ["Portfolio as on 31-Oct-2026"] * 3,
    ["ISIN", "Coupon (%)", "Name Of the Instrument", "Industry+ /Rating", "Quantity", "Market/ Fair Value (Rs. in Lacs.)", "% to NAV", "Yield"],
    ["EQUITY & EQUITY RELATED"],
    [ADANI, None, "ADANI ENTERPRISES LIMTIED", "Metals & Minerals Trading", "2029136", "52339.53", "0.47"],
    [ADANI, None, "ADANI ENTERPRISES LIMTIED", "Metals & Minerals Trading", "1000", "25.80", "0.01"],
]


NIPPON_STYLE = [
    ["RLMF001", "Nippon India Growth Mid Cap Fund (An open-ended equity scheme predominantly investing in mid cap stocks)", None, None, None, None, None, "Index"],
    [None, "Monthly Portfolio Statement as on October 31,2026"],
    [],
    [None, "ISIN", "Name of the Instrument", "Industry / Rating", "Quantity", "Market/Fair Value\n( Rs. in Lacs)", "% to NAV", "YIELD"],
    [None, None, "Equity & Equity related"],
    ["ADAN02", ADANI, "Adani Enterprises Limited", "Metals & Minerals Trading", 116291, 2999.61, 0.0082],
    ["MCEX02", "INE745G01043", "Multi Commodity Exchange of India Limited", "Capital Markets", 4901000, 156283.09, 0.032],
    [None, None, "Grand Total", None, None, 4883845.5, 1],
]


def test_nippon_style_sheet_code_title_and_fraction_pct():
    sp = pp.parse_rows("GF", NIPPON_STYLE)
    assert sp.scheme_name == "Nippon India Growth Mid Cap Fund", sp.scheme_name
    by = {h.isin: h for h in sp.holdings}
    assert by[ADANI].pct_of_aum == Decimal("0.82") and by["INE745G01043"].pct_of_aum == Decimal("3.2"), by
    assert by[ADANI].quantity == Decimal(116291) and by[ADANI].market_value_lakhs == Decimal("2999.61")


def test_sbi_style_sheet():
    sp = pp.parse_rows("SEHF", SBI_STYLE)
    assert sp.scheme_name == "SBI Aggressive Hybrid Fund", sp.scheme_name
    assert sp.scheme_type == "HYBRID"
    assert [h.isin for h in sp.holdings] == [ADANI]            # the bond (security code 07) is not equity
    h = sp.holdings[0]
    assert h.quantity == Decimal(7460874) and h.market_value_lakhs == Decimal("192445.78") and h.pct_of_aum == Decimal("2.24")


def test_hdfc_style_sheet_sums_duplicate_isin():
    sp = pp.parse_rows("HDFCEQ", HDFC_STYLE)
    assert sp.scheme_name == "HDFC Flexi Cap Fund", sp.scheme_name
    assert sp.scheme_type == "ACTIVE"
    h = sp.holdings[0]
    assert h.quantity == Decimal(2030136) and h.market_value_lakhs == Decimal("52365.33") and h.pct_of_aum == Decimal("0.48")


def test_units_and_types():
    assert pp._unit_factor("market value (rs. in crores)") == 100
    assert pp._unit_factor("market value (rs.)") == Decimal("0.00001")
    assert pp.scheme_type_of("Kotak Arbitrage Fund") == "ARBITRAGE"
    assert pp.scheme_type_of("SBI Nifty 50 ETF") == "INDEX_ETF"
    assert pp.scheme_type_of("UTI Nifty 50 Index Fund") == "INDEX_ETF"
    assert pp.scheme_type_of("SBI Equity Savings Fund") == "HYBRID"
    assert pp.scheme_type_of("Quant Small Cap Fund") == "ACTIVE"
    assert pp.parse_rows("Index", [["Index"], ["Scheme", "Sheet"]]) is None


def test_month_links():
    from core.mutual_funds.portfolio_loader import find_files
    oct26 = date(2026, 10, 31)
    # SBI: the HTML table its ajax call returns (28-Nov-2026), URLs carry "?sfvrsn=..."
    sbi = ps.SOURCES[0]
    listing = ps.fill(sbi["listing"], oct26)
    assert listing["json"] == {"FundId": "", "PSYear": "2026", "PSMonth": "October"}
    html = ('<a href="/docs/default-source/scheme-portfolios/all-schemes-monthly-portfolio---as-on-31st-october-2026.xlsx?sfvrsn=95fe7a7e_2">x</a>'
            '<a href="/docs/default-source/scheme-portfolios/all-schemes-monthly-portfolio---as-on-31st-october-2026.xlsx?sfvrsn=95fe7a7e_2">x</a>'
            '<a href="/docs/default-source/scheme-portfolios/all-schemes-monthly-portfolio---as-on-30th-september-2026.xlsx?sfvrsn=2a79126c_2">y</a>')
    assert find_files(listing, html.encode(), oct26, ps.link_pattern(sbi, oct26)) == [
        "https://www.sbimf.com/docs/default-source/scheme-portfolios/all-schemes-monthly-portfolio---as-on-31st-october-2026.xlsx?sfvrsn=95fe7a7e_2"]
    # HDFC: the disclosures API's JSON (28-Nov-2026); Sep-2026 files can end in "_0.xlsx", the title does not
    hdfc = ps.SOURCES[1]
    sep26 = date(2026, 9, 30)
    listing = ps.fill(hdfc["listing"], sep26)
    assert listing["form"] == {"year": "2026", "type": "monthly", "month": "9"}
    body = ('{"data":{"files":['
            '{"file_id":"1","title":"Monthly HDFC Retirement Fund - Equity Plan - 30 September 2026.xlsx",'
            '"file":{"filename":"a","url":"https://files.hdfcfund.com/s3fs-public/2026-10/Monthly%20HDFC%20Retirement%20Fund%20-%20Equity%20Plan%20-%2030%20September%202026_0.xlsx"}},'
            '{"file_id":"2","title":"Monthly HDFC Value Fund - 31 October 2026.xlsx",'
            '"file":{"filename":"b","url":"https://files.hdfcfund.com/s3fs-public/2026-11/Monthly%20HDFC%20Value%20Fund%20-%2031%20October%202026.xlsx"}}'
            ']},"code":200,"message":"success"}')
    got = find_files(listing, body.encode(), sep26, ps.link_pattern(hdfc, sep26))
    assert len(got) == 1 and got[0].endswith("2030%20September%202026_0.xlsx"), got
    # HDFC fallback: the page's __NEXT_DATA__ (latest month only)
    page = ('<html><script id="__NEXT_DATA__" type="application/json">{"props":{"pageProps":{"portfolioDataResponse":'
            + body.replace('{"data":', '{"data":', 1) + '}}}</script></html>')
    got = find_files(listing["fallback"], page.encode(), oct26, ps.link_pattern(hdfc, oct26))
    assert len(got) == 1 and got[0].endswith("2031%20October%202026.xlsx"), got


def test_nippon_month_link():
    nip = next(s for s in ps.SOURCES if s["amc"] == "Nippon India Mutual Fund")
    base = "https://mf.nipponindiaim.com/InvestorServices/FactsheetsDocuments/"
    html = "".join(f'<a href="{base}{f}">D</a>' for f in [
        "NIMF-MONTHLY-PORTFOLIO-31-Oct-26.xls", "NIMF-FORTNIGHTLY-PORTFOLIO-31-Oct-26.xls", "NIMF-MONTHLY-PORTFOLIO-30-Sep-26.xls",
        "NIMF-MONTHLY-PORTFOLIO-31-July-26.xls", "NIMF-MONTHLY-PORTFOLIO-31-Oct-25.xls"])
    assert find_links(html, nip["listing"]["url"], ps.link_pattern(nip, date(2026, 10, 31))) == [base + "NIMF-MONTHLY-PORTFOLIO-31-Oct-26.xls"]
    assert find_links(html, nip["listing"]["url"], ps.link_pattern(nip, date(2026, 7, 31))) == [base + "NIMF-MONTHLY-PORTFOLIO-31-July-26.xls"]


def test_icici_listing_relative_url():
    from core.mutual_funds.portfolio_loader import find_files
    ic = next(s for s in ps.SOURCES if s["amc"] == "ICICI Prudential Mutual Fund")
    oct26 = date(2026, 10, 31)
    body = ('{"success":{"data":{"files":['
            '{"title":{"code":"x","text":"Monthly Portfolio Disclosure October 2026"},'
            '"url":"/downloads/Files/Monthly Portfolio Disclosures/2026/Oct/Monthly-Portfolio-Disclosure-October-2026.zip"},'
            '{"title":{"code":"y","text":"Monthly Portfolio Disclosure October 2025"},"url":"/downloads/x.zip"}],"isNext":true}}}')
    got = find_files(ps.fill(ic["listing"], oct26), body.encode(), oct26, ps.link_pattern(ic, oct26))
    assert got == ["https://www.icicipruamc.com/blob/downloads/Files/Monthly%20Portfolio%20Disclosures/2026/Oct/"
                   "Monthly-Portfolio-Disclosure-October-2026.zip"], got


def test_mirae_and_ppfas_links():
    from core.mutual_funds.portfolio_loader import find_files
    oct26 = date(2026, 10, 31)
    mi = next(s for s in ps.SOURCES if s["amc"] == "Mirae Asset Mutual Fund")
    body = ('{"Data":[{"Title":"Portfolio Details as on 31st October 2026 for Mirae Asset Large Cap Fund","URL":"/docs/default-source/portfolios/lc_oct2026.xlsx"},'
            '{"Title":"Portfolio Details as on 30th September 2026 for Mirae Asset Large Cap Fund","URL":"/docs/default-source/portfolios/lc_sep2026.xlsx"}],'
            '"DataCount":2,"ReturnCode":"0"}')
    assert find_files(ps.fill(mi["listing"], oct26), body.encode(), oct26, ps.link_pattern(mi, oct26)) == [
        "https://www.miraeassetmf.co.in/docs/default-source/portfolios/lc_oct2026.xlsx"]
    pp_ = next(s for s in ps.SOURCES if s["amc"] == "PPFAS Mutual Fund")
    base = "https://amc.ppfas.com/downloads/portfolio-disclosure/2026/"
    html = "".join(f'<a href="{base}{f}">x</a>' for f in [
        "PPFAS_Monthly_Portfolio_Report_October_31_2026.xls", "PPFCF_PPFAS_Monthly_Portfolio_Report_October_31_2026.xlsx",
        "PPLF_PPFAS_Monthly_Portfolio_Report_October_31_2026.xlsx?09112026", "PPFCF_PPFAS_Monthly_Portfolio_Report_September_30_2026.xlsx"])
    got = find_links(html, pp_["listing"]["url"], ps.link_pattern(pp_, oct26))
    assert [g.rsplit("/", 1)[1].split("_")[0] for g in got] == ["PPFCF", "PPLF"], got
    assert got[1].endswith("?09112026"), got


def test_tata_urls_in_json_and_mkt_val_header():
    from core.mutual_funds.portfolio_loader import find_files
    oct26 = date(2026, 10, 31)
    ta = next(s for s in ps.SOURCES if s["amc"] == "Tata Mutual Fund")
    page = ('{"field_document_title":"Portfolio as on 31st October, 2026","field_media_document":'
            '"https:\\/\\/www.tatamutualfund.com\\/system\\/files\\/2026-11\\/Monthly%20Portfolio%20as%20on%2031st%20October%202026....xlsx",'
            '"x":"https://www.tatamutualfund.com/system/files/2026-10/Monthly%20Portfolio%20as%20on%2030th%20September%202026%20(1).xlsx",'
            '"y":"https://www.tatamutualfund.com/system/files/2026-11/Debt%20Index%20Replication%20Factor.xlsx"}')
    got = find_files(ps.fill(ta["listing"], oct26), page.encode(), oct26, ps.link_pattern(ta, oct26))
    assert got == ["https://www.tatamutualfund.com/system/files/2026-11/Monthly%20Portfolio%20as%20on%2031st%20October%202026....xlsx"], got
    rows = [["Index", "TATA SMALL CAP FUND"], [None, "Tata Small Cap Fund"], [None, "(An open ended equity scheme predominantly investing in small cap stocks)"],
            [None, "NAME OF THE INSTRUMENT", "YIELD ( IN % )", "INDUSTRY", "ISIN CODE", "QUANTITY", "MKT VAL(Rs. Lacs)", "% to NAV"],
            [None, "USHA MARTIN LTD", "NA", "Industrial Products", "INE228A01035", 11609989, 51768.94, 4.38],
            [None, "EQUITY & EQUITY RELATED TOTAL", None, None, None, None, 1080683.93, 91.36]]
    sp = pp.parse_rows("10", rows)
    assert sp.scheme_name == "TATA SMALL CAP FUND" and sp.holdings[0].market_value_lakhs == Decimal("51768.94") and sp.holdings[0].pct_of_aum == Decimal("4.38"), sp


def test_motilal_name_after_statement_line_and_listing():
    rows = [["Back to Index"], ["Motilal Oswal Asset Management Company Limited"], ["(Investment Manager for Motilal Oswal Mutual Fund)"],
            ["Registered Office: 10th Floor, Motilal Oswal Tower, Mumbai - 400 025."], ["   CIN: U67120MH2008PLC188186  Email: amc@x.com"],
            ["MONTHLY PORTFOLIO STATEMENT AS ON OCTOBER 31, 2026"], ["Motilal Oswal Midcap Fund"],
            ["(An open ended equity scheme predominantly investing in mid cap stocks)"],
            ["Sr. No.", "Name of the Instrument", "ISIN", "Industry", "Quantity", "Market/Fair Value (Rs. in Lakhs)", "% to Net Assets", None, None, "Sector / Rating", "Percent"],
            ["(A)", "Equity & Equity related", None, None, None, None, None, None, None, "Banks", 0.1037],
            ["1", "Laurus Labs Limited", "INE947Q01028", "Pharmaceuticals", 100152, 2409.16, 2.97, None, None, "Retailing", 0.068],
            [None, "Sub Total", None, None, None, 81026.41, 99.98]]
    sp = pp.parse_rows("2", rows)
    assert sp.scheme_name == "Motilal Oswal Midcap Fund", sp.scheme_name
    assert sp.holdings[0].pct_of_aum == Decimal("2.97")
    from core.mutual_funds.portfolio_loader import find_files
    oct26 = date(2026, 10, 31)
    mo = next(s for s in ps.SOURCES if s["amc"] == "Motilal Oswal Mutual Fund")
    body = ('{"totalMatches":3,"results":['
            '{"path":"/content/dam/motilal-mf/downloads/mf/month-end-portfolio/2026/nov/Scheme Portfolio Details October 2026.xlsx","title":"scheme portfolio details october 2026"},'
            '{"path":"/content/dam/x/Fortnightly Portfolio Report 31st Oct 2026.xlsx","title":"fortnightly portfolio report 31st oct 2026"},'
            '{"path":"/content/dam/x/Scheme Portfolio Details September 2026.xlsx","title":"scheme portfolio details september 2026"}]}')
    got = find_files(ps.fill(mo["listing"], oct26), body.encode(), oct26, ps.link_pattern(mo, oct26))
    assert got == ["https://www.motilaloswalmf.com/content/dam/motilal-mf/downloads/mf/month-end-portfolio/2026/nov/"
                   "Scheme%20Portfolio%20Details%20October%202026.xlsx"], got


def test_axis_token_and_listing():
    from core.mutual_funds import portfolio_loader as pl
    oct26 = date(2026, 10, 31)
    ax = next(s for s in ps.SOURCES if s["amc"] == "Axis Mutual Fund")
    listing = ps.fill(ax["listing"], oct26)
    assert listing["json"]["month"] == "October" and listing["json"]["year"] == "2026"
    body = ('{"status":"success","data":{"documentList":['
            '{"docuementURL":"https://www.axismf.com/1/5/Final_Monthly_Portfolio_31_10_2026_53a5.xlsx","documentName":"Monthly Portfolio 31-10-2026"},'
            '{"docuementURL":"https://www.axismf.com/1/5/Weekly_Debt_Portfolios_30_Oct26.xlsx","documentName":"Weekly Debt Portfolios and Quants - 30Oct26"}]}}')
    assert pl.find_files(listing, body.encode(), oct26, ps.link_pattern(ax, oct26)) == [
        "https://www.axismf.com/1/5/Final_Monthly_Portfolio_31_10_2026_53a5.xlsx"]

    class R:
        status_code = 200
        content = b'{"status":"success","data":{"token":"abc123"}}'
    seen = {}

    def fake_post(url, headers=None, json=None, data=None, timeout=None):
        if url.endswith("/cms/token"):
            return R()
        seen.update(headers or {})

        class L:
            status_code = 200
            content = body.encode()
        return L()
    orig = pl.browser_post
    pl.browser_post = fake_post
    try:
        assert len(pl._read_listing(listing)) > 0 and seen["Authorization"] == "abc123", seen
    finally:
        pl.browser_post = orig


def test_canara_pages():
    from core.mutual_funds import portfolio_loader as pl
    oct26 = date(2026, 10, 31)
    cr = next(s for s in ps.SOURCES if s["amc"] == "Canara Robeco Mutual Fund")
    listing = ps.fill(cr["listing"], oct26)
    assert listing["url"].endswith("?filteryear=2026&filtermonth=10&pagination={page}"), listing["url"]
    base = "https://www.canararobeco.com/wp-content/uploads/2026/11/"
    pages = {1: ["LC-–-Canara-Robeco-Large-Cap-Fund-–-October-2026.xlsx", "SC-–-Canara-Robeco-Small-Cap-Fund-–-October-2026.xlsx"],
             2: ["MD-Canara-Robeco-Mid-Cap-Fund-–-October-2026.xlsx"], 3: []}

    def fake_read(one):
        n = int(one["url"].rsplit("=", 1)[1])
        return "".join(f'<a href="{base}{f}">x</a>' for f in pages.get(n, [])).encode()
    orig = pl._read_listing
    pl._read_listing = fake_read
    try:
        got = pl._read_pages(listing, oct26, ps.link_pattern(cr, oct26))
    finally:
        pl._read_listing = orig
    assert len(got) == 3 and got[2].endswith("MD-Canara-Robeco-Mid-Cap-Fund-–-October-2026.xlsx"), got


def test_franklin_walk_and_where():
    from core.mutual_funds.portfolio_loader import find_files
    oct26 = date(2026, 10, 31)
    fr = next(s for s in ps.SOURCES if s["amc"] == "Franklin Templeton Mutual Fund")
    body = ('{"FirstDropDown":[{"dataRecords":{"linkdata":['
            '{"id":"FORTNIGHT-PORTFOLIO-DEBT-SCHEMES","dctermsTitle":"ISIN as on 30 October 2026","literatureHref":"/en-in/x/Fortnightly.xls"}]}},'
            '{"dataRecords":{"linkdata":['
            '{"id":"MONTHLY-PORTFOLIO-DSCLR","dctermsTitle":"ISIN as on 30 October 2026","literatureHref":"/en-in/monthly-portfolio-dsclr/2e3e/Monthly-Portfolio-ISIN-30-Oct-2026.xls"},'
            '{"id":"MONTHLY-PORTFOLIO-DSCLR","dctermsTitle":"ISIN as on 30 September 2026","literatureHref":"/en-in/monthly-portfolio-dsclr/79c9/MF-Monthly-Portfolio-ISIN-30-Sep-2026.xlsx"}]}}]}')
    got = find_files(ps.fill(fr["listing"], oct26), body.encode(), oct26, ps.link_pattern(fr, oct26))
    assert got == ["https://www.franklintempletonindia.com/download/en-in/monthly-portfolio-dsclr/2e3e/Monthly-Portfolio-ISIN-30-Oct-2026.xls"], got


def test_original_file_kept():
    import hashlib
    import os
    import tempfile
    from core.mutual_funds import portfolio_loader as pl
    oct26 = date(2026, 10, 31)
    with tempfile.TemporaryDirectory() as d:
        url = "https://files.hdfcfund.com/s3fs-public/2026-11/Monthly%20HDFC%20Value%20Fund%20-%2031%20October%202026.xlsx?v=1"
        data = b"PK-first"
        sha = hashlib.sha256(data).hexdigest()
        path = pl.save_original(d, "HDFC Mutual Fund", oct26, url, data, sha)
        assert path == os.path.join(d, "2026-10", "HDFC Mutual Fund", "Monthly HDFC Value Fund - 31 October 2026.xlsx"), path
        assert open(path, "rb").read() == data
        data2 = b"PK-second"
        pl.save_original(d, "HDFC Mutual Fund", oct26, url, data2, hashlib.sha256(data2).hexdigest())
        assert open(path, "rb").read() == data2 and not os.path.exists(path + ".part")
        assert pl.save_original(None, "x", oct26, url, data, sha) is None
        p2 = pl.archive_name("ICICI Prudential Mutual Fund", oct26, "https://x/api/download", "abcdef1234567890")
        assert p2.endswith(os.path.join("ICICI Prudential Mutual Fund", "download_abcdef123456.bin")), p2


def _xlsx_bytes(rows):
    import io
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def test_parse_any_xlsx_zip_and_rejects_other():
    import io
    import zipfile
    one = _xlsx_bytes(NIPPON_STYLE)
    assert [s.scheme_name for s in pp.parse_any(one, "NIMF.xls")] == ["Nippon India Growth Mid Cap Fund"]
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("Oct-2026/Growth.xlsx", one)
        zf.writestr("Oct-2026/Hybrid.xlsx", _xlsx_bytes(SBI_STYLE))
        zf.writestr("Oct-2026/readme.txt", "x")
    names = sorted(s.scheme_name for s in pp.parse_any(z.getvalue(), "icici.zip"))
    assert names == ["Nippon India Growth Mid Cap Fund", "SBI Aggressive Hybrid Fund"], names
    try:
        pp.parse_any(b"<!DOCTYPE html>", "x.zip")
        assert False, "html must be rejected"
    except ValueError:
        pass


def test_fallback_listing_used_when_first_fails():
    from core.mutual_funds import portfolio_loader as pl
    calls = []

    def fake_read(listing):
        calls.append(listing["url"])
        if listing.get("method") == "POST":
            raise RuntimeError("HTTP 403")
        return ('<script id="__NEXT_DATA__">{"props":{"pageProps":{"portfolioDataResponse":{"data":{"files":['
                '{"title":"Monthly HDFC Value Fund - 31 October 2026.xlsx","file":{"url":"https://f/x.xlsx"}}]}}}}}</script>').encode()
    orig_read, orig_retry = pl._read_listing, pl.call_with_retry
    pl._read_listing = fake_read
    try:
        assert pl.fetch_listing(ps.SOURCES[1], date(2026, 10, 31)) == ["https://f/x.xlsx"]
        assert len(calls) == 2
    finally:
        pl._read_listing, pl.call_with_retry = orig_read, orig_retry


def test_real_sbi_file_when_present():
    f = Path(__file__).resolve().parents[3] / "data" / "mf_samples" / "SBI_2026-10.xlsx"
    if not f.exists():
        print("  (SBI sample file not present -- skipped)")
        return
    schemes = pp.parse_workbook(f)
    holders = {s.scheme_name: h for s in schemes for h in s.holdings if h.isin == ADANI}
    assert len(holders) == 23, len(holders)
    assert holders["SBI Nifty 50 ETF"].quantity == 6586404
    assert round(holders["SBI Aggressive Hybrid Fund"].market_value_lakhs / 100, 2) == Decimal("1924.46")


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError as e:
                fails += 1
                print(f"FAIL {name}: {e}")
    print("all passed" if not fails else f"{fails} failed")
    sys.exit(1 if fails else 0)


def test_uti_stacked_schemes_unit_hint_and_zip_member():
    """UTI (04-Dec-2026): one sheet, every scheme opened by "SCHEME CODE<nnn>STARTS" and named "SCHEME: ...", values in
    lakhs only per the title line; the zip's other workbooks are left out by the source's `member`."""
    import io
    import zipfile
    import openpyxl

    def block(code, name, rows):
        out = [[f"SCHEME CODE{code}STARTS"], ["UTI MUTUAL FUND"], [f"SCHEME: {name}"],
               ["PROVISIONAL AND UNAUDITED PORTFOLIO DISCLOSURE AS OF 31/10/2026 (Market value in Lacs)"],
               ["NAME OF THE INSTRUMENT", "RATING/INDUSTRY", "QUANTITY", "MARKET-VALUE", "% TO NAV", None, None, "ISIN"],
               ["EQUITY AND EQUITY RELATED"]]
        return out + rows + [["GRAND TOTAL", None, None, 100, 100]]
    rows = (block("002", "UTI - Unit Linked Insurance Plan",
                  [["EQ - ETERNAL LIMITED", "Retailing", 4450000, 15292.43, 3.13, None, None, "INE758T01015"],
                   ["EQ - ICICI BANK LTD", "Banks", 945000, 13211.1, 2.7, None, None, "INE090A01021"]])
            + block("011", "UTI - Flexi Cap Fund.",
                    [["EQ - HDFC BANK LIMITED", "Banks", 1435000, 9941.68, 2.03, None, None, "INE040A01034"]]))
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "exposure"
    for r in rows:
        ws.append(r)
    x = io.BytesIO()
    wb.save(x)
    fut = openpyxl.Workbook()
    fut.active.append(["SCHEME: UTI - Flexi Cap Fund"])
    fut.active.append(["NAME OF THE INSTRUMENT", "QUANTITY", "MARKET VALUE", "ISIN"])
    fut.active.append(["NIFTY FUT", 100, 5, "INE040A01034"])
    f = io.BytesIO()
    fut.save(f)
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as zz:
        zz.writestr("Fut Disclo-Fut Exposure Sebi Format-01-Oct-2026-31-Oct-2026_FINAL.xlsx", f.getvalue())
        zz.writestr("Sebi Exposure as on 31 Oct 2026_FINAL.xlsx", x.getvalue())
    got = pp.parse_any(z.getvalue(), "uti.zip", r"sebi exposure")
    assert [s.scheme_name for s in got] == ["UTI - Unit Linked Insurance Plan", "UTI - Flexi Cap Fund."]
    eternal = got[0].holdings[0]
    assert eternal.isin == "INE758T01015" and eternal.quantity == 4450000
    assert float(eternal.market_value_lakhs) == pytest.approx(15292.43)   # lakhs, from the title line -- not rupees
    assert [h.isin for h in got[1].holdings] == ["INE040A01034"] and got[1].holdings[0].quantity == 1435000
    src = next(s for s in ps.SOURCES if s["amc"] == "UTI Mutual Fund")
    assert ps.link_pattern(src, date(2026, 10, 31)).search("Consolidated Portfolio October 2026")


def test_kotak_title_and_listing():
    """Kotak (04-Dec-2026): sheet title "Portfolio of <scheme> as on 31-Oct-2026"; JSON listing with relative paths."""
    rows = [["KOTAK MAHINDRA MUTUAL FUND"], [None, None, "Portfolio of Kotak Flexicap Fund as on 31-Oct-2026"],
            ["Name of Instrument", None, None, "ISIN Code", "Industry", "Yield", "Quantity", "Market Value (Rs.in Lacs)",
             "% to Net Assets"],
            [None, None, "HDFC Bank Ltd.", "INE040A01034", "Banks", None, 1000, 690.5, 4.1]]
    sp = pp.parse_rows("FLX", rows)
    assert sp.scheme_name == "Kotak Flexicap Fund"
    assert float(sp.holdings[0].market_value_lakhs) == pytest.approx(690.5)
    assert pp.clean_scheme_name("Portfolio of KOTAK NIFTY ALPHA 50 ETF as on 31-Oct-2026") == "KOTAK NIFTY ALPHA 50 ETF"
    from core.mutual_funds.portfolio_loader import find_files
    src = next(s for s in ps.SOURCES if s["amc"] == "Kotak Mahindra Mutual Fund")
    body = (b'{"subHeaderList": [{"subHeaderTitle": "Fortnightly Portfolio as on October 31, 2026", "content": "a/F.xlsx"},'
            b' {"subHeaderTitle": "Consolidated SEBI Portfolio as on October 31, 2026",'
            b' "content": "FormsDownloads/Portfolios/Consolidated-SEBI-Portfolio-as-on-October-2026/ConsolidatedSEBIPortfolioOctober2026.xlsx"}]}')
    assert find_files(src["listing"], body, date(2026, 10, 31), ps.link_pattern(src, date(2026, 10, 31))) == [
        "https://vatseelabs-s3.kotakmf.com/FormsDownloads/Portfolios/Consolidated-SEBI-Portfolio-as-on-October-2026/"
        "ConsolidatedSEBIPortfolioOctober2026.xlsx"]


def test_invesco_each_category_and_month_key(monkeypatch):
    """Invesco (04-Dec-2026): one listing per category ({each}); a row per scheme with "<Mon>Url" for the month."""
    from core.mutual_funds import portfolio_loader as pl
    src = next(s for s in ps.SOURCES if s["amc"] == "Invesco Mutual Fund")
    seen = []

    def fake(listing):
        seen.append(listing["url"])
        if "classification=equity" in listing["url"]:
            return (b'[{"Name": "Invesco India Contra Fund", "SepUrl": "https://x/contra_sep.xlsx", '
                    b'"OctUrl": "https://x/contra4d15.xlsx?sfvrsn=b5", "NovUrl": ""}]')
        if "classification=hybrid" in listing["url"]:
            return b'[{"Name": "Invesco India Arbitrage Fund", "OctUrl": "https://x/arb.xlsx", "NovUrl": ""}]'
        return b"[]"
    monkeypatch.setattr(pl, "_read_listing", fake)
    assert pl.fetch_listing(src, date(2026, 10, 31)) == ["https://x/contra4d15.xlsx?sfvrsn=b5", "https://x/arb.xlsx"]
    assert len(seen) == 4 and all("year=2026" in u for u in seen)
    assert pl.fetch_listing(src, date(2026, 11, 30)) == []          # not published yet: empty NovUrl
    rows = [["RCF", "INVESCO MUTUAL FUND"], [None, "Monthly Portfolio Statement as on October 31, 2026"],
            [None, "Invesco India Contra Fund\r\n(An open ended equity scheme following contrarian investment strategy)"],
            [None, "Name of the Instrument", "ISIN", "Industry*", "Quantity", "Market/Fair Value (Rs. in Lakhs)",
             "% to Net Assets", "YTM"],
            ["IBCL05", "ICICI Bank Limited", "INE090A01021", "Banks", 9315177, 130226.17, 6.77]]
    sp = pp.parse_rows("RCF", rows)
    assert sp.scheme_name == "Invesco India Contra Fund" and sp.holdings[0].quantity == 9315177


def test_sundaram_anchor_text_and_discovered_url(monkeypatch):
    """Sundaram (04-Dec-2026): AjaxPro address read off the page; files matched on the link text, not the file name."""
    from core.mutual_funds import portfolio_loader as pl
    src = next(s for s in ps.SOURCES if s["amc"] == "Sundaram Mutual Fund")

    class R:
        def __init__(self, body):
            self.status_code, self.content = 200, body
    page = b'<script src="/ajax/Modules_Disclosure_Monthly_Fortnightly_Adhoc_Portfolios,App_Web_rhhbe0qb.ashx"></script>'
    answer = (b"'<div class=\\'row\\'><a href=\\'/uploaddir/MonthlyPortfolio/monthlyportfolio_091126174611.xlsx\\' "
              b"target=\\'_blank\\'><span>Monthly Portfolio Disclosure Equity &amp; Fund of Funds - Oct 2026</span></a>"
              b"<a href=\\'/uploaddir/MonthlyPortfolio/monthlyportfolio_091126174648.xlsx\\'>Monthly Portfolio Disclosure "
              b"Fixed Income - Oct 2026</a><a href=\\'/uploaddir/MonthlyPortfolio/monthlyportfolio_091026155031.xlsx\\'>"
              b"Monthly Portfolio Disclosure Equity &amp; Fund of Funds - Sep 2026</a></div>'")
    posted = []
    monkeypatch.setattr(pl, "browser_get", lambda url, **k: R(page))

    def post(url, **k):
        posted.append((url, k.get("data")))
        return R(answer)
    monkeypatch.setattr(pl, "browser_post", post)
    got = pl.fetch_listing(src, date(2026, 10, 31))
    assert got == ["https://www.sundarammutual.com/uploaddir/MonthlyPortfolio/monthlyportfolio_091126174611.xlsx",
                   "https://www.sundarammutual.com/uploaddir/MonthlyPortfolio/monthlyportfolio_091126174648.xlsx"]
    assert posted[0] == ("https://www.sundarammutual.com/ajax/Modules_Disclosure_Monthly_Fortnightly_Adhoc_Portfolios,"
                         "App_Web_rhhbe0qb.ashx?_method=GetCategory&_session=no", "Catid=Monthly")


def test_lic_links():
    src = next(s for s in ps.SOURCES if s["amc"] == "LIC Mutual Fund")
    html = ("<a href='/assets/pdf/statuary_disclosure_new/21/LIC%20MF%20Monthly%20Debt%20Portfolio_Oct-26.xlsx'>Debt</a>"
            "<a href='/assets/pdf/statuary_disclosure_new/21/LIC%20MF%20Monthly%20Equity%20Portfolio_Oct-26.xlsx'>Eq</a>"
            "<a href='/assets/pdf/statuary_disclosure_new/21/LIC%20MF%20Monthly%20Equity%20Portfolio_Sep-26.xlsx'>Eq</a>")
    got = find_links(html, src["listing"]["url"], ps.link_pattern(src, date(2026, 10, 31)))
    assert [u.rsplit("/", 1)[1] for u in got] == ["LIC%20MF%20Monthly%20Debt%20Portfolio_Oct-26.xlsx",
                                                 "LIC%20MF%20Monthly%20Equity%20Portfolio_Oct-26.xlsx"]
    assert ps.fill(src["listing"], date(2026, 10, 31))["form"] == {"id": "639", "month": "10", "year": "2026"}


def test_bajaj_nonce_fy_and_urls(monkeypatch):
    """Bajaj Finserv (04-Dec-2026): WordPress nonce read off the page into the form; financial year field."""
    from core.mutual_funds import portfolio_loader as pl
    src = next(s for s in ps.SOURCES if s["amc"] == "Bajaj Finserv Mutual Fund")
    assert ps.fields(date(2026, 10, 31))["fy"] == "2026-27" and ps.fields(date(2027, 2, 28))["fy"] == "2026-27"

    class R:
        def __init__(self, body):
            self.status_code, self.content = 200, body
    # since Dec-2026 the page has two nonces: ajax_obj's now gets HTTP 403, the listing needs bajajDownloads'
    page = (b'<script>var ajax_obj = {"ajax_url":"https:\\/\\/www.bajajamc.com\\/wp-admin\\/admin-ajax.php","nonce":"0000000000"};</script>'
            b'<script>var bajajDownloads = {"ajaxUrl":"https:\\/\\/www.bajajamc.com\\/wp-admin\\/admin-ajax.php","nonce":"a1b2c3d4e5"};</script>')
    answer = (b'{"success":true,"data":{"html":"<span>Bajaj Finserv Mutual Fund_Monthly Portfolio as on 31 Oct 2026<\\/span>'
              b'<a href=\\"https:\\/\\/media.bajajamc.com\\/wp-content\\/uploads\\/2026\\/11\\/Bajaj-Finserv-Mutual-'
              b'Fund_Monthly-Portfolio-as-on-31-Oct-2026-1.xls\\" download>"}}')
    sent = []
    monkeypatch.setattr(pl, "browser_get", lambda url, **k: R(page))

    def post(url, **k):
        sent.append(k.get("data"))
        return R(answer)
    monkeypatch.setattr(pl, "browser_post", post)
    assert pl.fetch_listing(src, date(2026, 10, 31)) == [
        "https://media.bajajamc.com/wp-content/uploads/2026/11/Bajaj-Finserv-Mutual-Fund_Monthly-Portfolio-as-on-31-Oct-2026-1.xls"]
    assert sent[0] == {"action": "bajaj_get_downloads", "nonce": "a1b2c3d4e5", "section_id": "757", "year": "2026-27",
                       "month": "October"}


def test_baroda_bnp_link():
    src = next(s for s in ps.SOURCES if s["amc"] == "Baroda BNP Paribas Mutual Fund")
    html = ('<a href="/assets/download_documents/BOBBNPMF_Monthly_Portfolio_31-10-2026_20825.xls">DOWNLOAD</a>'
            '<a href="/assets/download_documents/YR56_20824.xlsx">DOWNLOAD</a>')
    got = find_links(html, src["listing"]["url"], ps.link_pattern(src, date(2026, 10, 31)))
    assert got == ["https://www.barodabnpparibasmf.in/assets/download_documents/BOBBNPMF_Monthly_Portfolio_31-10-2026_20825.xls"]
    # from Nov-2026 the name has no year and puts the month as "30th_Nov"
    html = ('<a href="https://www.barodabnpparibasmf.in/assets/download_documents/Monthly_Portfolio_BOBBNPMF_30th_Nov_21254.xls">D</a>'
            '<a href="/assets/download_documents/YR56_21253.xlsx">D</a>')
    nov = ps.link_pattern(src, date(2026, 11, 30))
    assert find_links(html, src["listing"]["url"], nov) == [
        "https://www.barodabnpparibasmf.in/assets/download_documents/Monthly_Portfolio_BOBBNPMF_30th_Nov_21254.xls"]
    assert find_links(html, src["listing"]["url"], ps.link_pattern(src, date(2026, 10, 31))) == []


def test_sbi_id_glued_after_year():
    """SBI's Nov-2026 file name has a GUID right after the year; debt fortnightly files stay out."""
    from core.mutual_funds.portfolio_loader import find_files
    sbi = ps.SOURCES[0]
    nov = date(2026, 11, 30)
    listing = ps.fill(sbi["listing"], nov)
    html = ('<a href="/docs/default-source/scheme-portfolios/all-schemes-monthly-portfolio---as-on-30th-november-2026'
            '178a56e5-b4b8-4f5f-9e4d-94d0d77aaa7c.xlsx?sfvrsn=1891a80e_2">x</a>'
            '<a href="/docs/default-source/scheme-portfolios/debt-schemes-fortnightly-portfolio---as-on-30th-november-2026.xlsx">y</a>')
    got = find_files(listing, html.encode(), nov, ps.link_pattern(sbi, nov))
    assert len(got) == 1 and "november-2026178a56e5" in got[0], got


def test_pgim_equity_tab_only():
    from core.mutual_funds.portfolio_loader import find_files
    src = next(s for s in ps.SOURCES if s["amc"] == "PGIM India Mutual Fund")
    body = (b'{"resultInfo": {"resultCodeId": "1"}, "data": [{"tabName": "Equity", "tabId": 12, "content": ['
            b'{"disclosureTab": 12, "title": "PGIM INDIA SMALL CAP FUND Oct 2026", '
            b'"pdfPath": "https://www.pgimindia.com/api/v1/brochure/about-us/image/PGIM INDIA SMALL CAP FUND Oct 2026.xlsx"},'
            b'{"disclosureTab": 12, "title": "PGIM INDIA SMALL CAP FUND Sep 2026", "pdfPath": "https://x/sep.xlsx"}]},'
            b'{"tabName": "Debt", "tabId": 13, "content": [{"disclosureTab": 13, "title": "PGIM INDIA GILT FUND Oct 2026",'
            b' "pdfPath": "https://x/gilt.xlsx"}]}]}')
    got = find_files(src["listing"], body, date(2026, 10, 31), ps.link_pattern(src, date(2026, 10, 31)))
    assert got == ["https://www.pgimindia.com/api/v1/brochure/about-us/image/PGIM INDIA SMALL CAP FUND Oct 2026.xlsx"]


def test_360one_urls_and_dash_description():
    from core.mutual_funds.portfolio_loader import find_files
    src = next(s for s in ps.SOURCES if s["amc"] == "360 ONE Mutual Fund")
    body = (b'{\\"documents\\":[{\\"fileName\\":\\"October\\",\\"fileUrl\\":\\"https:\\/\\/x-docket.360.one\\/'
            b'IN_MF_MONTHLY_PORTFOLIO_Oct2026_Final_fd3f005584.xlsx\\"},{\\"fileUrl\\":\\"https:\\/\\/x-docket.360.one\\/'
            b'IN_MF_MONTHLY_PORTFOLIO_Oct2025_0cdb896b7c.xls\\"},{\\"fileUrl\\":\\"https:\\/\\/x-docket.360.one\\/'
            b'MF_Portfolio_Overlap_Oct_2026_Monthly_98535454fd.xlsx\\"}]}')
    assert find_files(src["listing"], body, date(2026, 10, 31), ps.link_pattern(src, date(2026, 10, 31))) == [
        "https://x-docket.360.one/IN_MF_MONTHLY_PORTFOLIO_Oct2026_Final_fd3f005584.xlsx"]
    jul = ps.link_pattern(src, date(2026, 7, 31))
    assert jul.search("https://x/IN_MF_MONTHLY_PORTFOLIO_July2026_94296a0535.xls")
    assert ps.link_pattern(src, date(2026, 4, 30)).search("https://x/IN_MF_MONTHLY_PORTFOLIO_Apr_2026_final_f3e5d29a9b.xlsx")
    assert pp.clean_scheme_name("360 ONE Liquid Fund - An open ended liquid scheme. A relatively low") == "360 ONE Liquid Fund"
    assert pp.clean_scheme_name("Invesco India Contra Fund\r\n(An open ended equity scheme)") == "Invesco India Contra Fund"
    assert pp.clean_scheme_name("Kotak Equity Savings Fund - Regular") == "Kotak Equity Savings Fund - Regular"


def test_whiteoak_strapi_listing():
    from core.mutual_funds.portfolio_loader import find_files
    src = next(s for s in ps.SOURCES if s["amc"] == "WhiteOak Capital Mutual Fund")
    body = (b'{"data": [{"attributes": {"doc_name": "WhiteOak Capital Flexi Cap Fund Monthly Portfolio Disclosure - 31st '
            b'October2026", "doc_file": {"data": {"attributes": {"url": "https://content.whiteoakamc.com/WOC_Flexicap_Fund_Oct_2026_642142296d.xlsx"}}}}},'
            b'{"attributes": {"doc_name": "WhiteOak Capital Flexi Cap Fund Monthly Portfolio Disclosure - 30th September 2026",'
            b' "doc_file": {"data": {"attributes": {"url": "https://content.whiteoakamc.com/sep.xlsx"}}}}}]}')
    assert find_files(src["listing"], body, date(2026, 10, 31), ps.link_pattern(src, date(2026, 10, 31))) == [
        "https://content.whiteoakamc.com/WOC_Flexicap_Fund_Oct_2026_642142296d.xlsx"]
    assert find_files(src["listing"], body, date(2026, 9, 30), ps.link_pattern(src, date(2026, 9, 30))) == [
        "https://content.whiteoakamc.com/sep.xlsx"]



def test_aditya_birla_title_match():
    """Aditya Birla (19-Dec-2026): JSON AccordionList, matched on the title (file names change every month)."""
    from core.mutual_funds.portfolio_loader import find_files
    src = next(s for s in ps.SOURCES if s["amc"] == "Aditya Birla Sun Life Mutual Fund")
    body = ('{"ReturnCode":"1","ReturnMsg":"Record Retrived Successfully!","AccordionList":['
            '{"ResourceLink":"Monthly Portfolios as on November 30, 2026","pdfUrl":"https://abcscprod.azureedge.net/-/media/bsl/files/'
            'resources/monthly-portfolio/2026/30112026_abslmf_monthlydisclosure.zip"},'
            '{"ResourceLink":"Monthly Portfolios as on October 31, 2026","pdfUrl":"https://abcscprod.azureedge.net/-/media/bsl/files/'
            'resources/monthly-portfolio/2026/31102026_abslmf--monthlydisclosure.zip"},'
            '{"ResourceLink":"Monthly Portfolios as on November 30, 2025","pdfUrl":"https://abcscprod.azureedge.net/x/sebi_monthly_portfolio-30-nov-2025.zip"}]}')
    nov = date(2026, 11, 30)
    got = find_files(src["listing"], body.encode(), nov, ps.link_pattern(src, nov))
    assert got == ["https://mutualfund.adityabirlacapital.com/-/media/bsl/files/resources/monthly-portfolio/2026/30112026_abslmf_monthlydisclosure.zip"]
    oct26 = date(2026, 10, 31)
    assert find_files(src["listing"], body.encode(), oct26, ps.link_pattern(src, oct26))[0].endswith("31102026_abslmf--monthlydisclosure.zip")


def test_dsp_month_end_zip_names():
    """DSP (19-Dec-2026): month-end zips in the page HTML, names change form; fortnightly debt files skipped."""
    src = next(s for s in ps.SOURCES if s["amc"] == "DSP Mutual Fund")
    base = "/media/pages/mandatory-disclosures/portfolio-disclosures/x-1/"
    names = ["dsp-monthend-portfolio-as-on-30-november-2026.zip", "dsp-monthend-portfolio-as-on-31-aug-2026.zip",
             "monthend-portfolios_31_july_2026.zip", "monthend-portfolio-31march2026.zip",
             "monthend-portfolio-february-28-2026.zip", "monthend-portfolio-november-2025.zip",
             "dsp-isin-debt-fortnightly-portfolio-as-on-30-nov-2026.xlsx"]
    html = "".join(f'<a href="{base}{n}">x</a>' for n in names)
    pick = lambda d: [u.rsplit("/", 1)[-1] for u in find_links(html, src["listing"]["url"], ps.link_pattern(src, d))]  # noqa: E731
    assert pick(date(2026, 11, 30)) == ["dsp-monthend-portfolio-as-on-30-november-2026.zip"]
    assert pick(date(2026, 8, 31)) == ["dsp-monthend-portfolio-as-on-31-aug-2026.zip"]
    assert pick(date(2026, 7, 31)) == ["monthend-portfolios_31_july_2026.zip"]
    assert pick(date(2026, 3, 31)) == ["monthend-portfolio-31march2026.zip"]
    assert pick(date(2026, 2, 28)) == ["monthend-portfolio-february-28-2026.zip"]


def test_union_month_folder():
    """Union (19-Dec-2026): one .xlsx per scheme in a folder per month, listed in a script of the page (not hrefs)."""
    from core.mutual_funds.portfolio_loader import find_files
    src = next(s for s in ps.SOURCES if s["amc"] == "Union Mutual Fund")
    base = "https://www.unionmf.com/docs/default-source/funddetail-downloads/fund-portfolio/"
    page = ('<script>items.push({ Title: "Monthly Portfolio Report Union Small Cap Fund 30-11-2026", Url: "'
            f'{base}november-2026/monthly-portfolio-report-union-small-cap-fund-30-11-2026.xlsx" }});'
            f'items.push({{ Title: "x", Url: "{base}november-2026/monthly-portfolio-report-union-gilt-fund-30-11-2026.xlsx?sfvrsn=1" }});'
            f'items.push({{ Title: "x", Url: "{base}october-2026/monthly-portfolio-report-union-liquid-fund-31-10-2026.xlsx" }});'
            f'items.push({{ Title: "x", Url: "{base}november-2025/monthly-portfolio-report-union-midcap-fund-30.11.2025.xlsx" }});</script>')
    nov = date(2026, 11, 30)
    got = find_files(src["listing"], page.encode(), nov, ps.link_pattern(src, nov))
    assert [u.rsplit("/", 1)[-1] for u in got] == ["monthly-portfolio-report-union-small-cap-fund-30-11-2026.xlsx",
                                                   "monthly-portfolio-report-union-gilt-fund-30-11-2026.xlsx"]  # "?sfvrsn=" dropped


def test_quantum_anchor_text():
    """Quantum (19-Dec-2026): GUID file names, the month is in the link text."""
    from core.mutual_funds.portfolio_loader import find_files
    src = next(s for s in ps.SOURCES if s["amc"] == "Quantum Mutual Fund")
    html = ('<li> <a href="https://www.quantumamc.com/FileCDN/FactSheet/51ba6f00-8c66-4786-b970-b33df69f383a.xlsx" '
            'class="policy-btn" target="_blank" onclick="GTMcodeforxml(\'x\', \'y\')"> November 2026 - All Funds </a></li>'
            '<li> <a href="https://www.quantumamc.com/FileCDN/FactSheet/d7640e47-e38d-4ad9-8737-30e8ec2bafff.xlsx"> October 2026 - All Funds</a></li>')
    nov = date(2026, 11, 30)
    assert find_files(src["listing"], html.encode(), nov, ps.link_pattern(src, nov)) == [
        "https://www.quantumamc.com/FileCDN/FactSheet/51ba6f00-8c66-4786-b970-b33df69f383a.xlsx"]


def test_groww_urls():
    """Groww (19-Dec-2026): file URLs in __NEXT_DATA__, name forms vary; fortnightly skipped."""
    from core.mutual_funds.portfolio_loader import find_files
    src = next(s for s in ps.SOURCES if s["amc"] == "Groww Mutual Fund")
    b = "https://assets-netstorage.growwmf.in/compliance_docs/Statutory%20Disclosure/Portfolio/2026%20-2027/"
    page = ('<script id="__NEXT_DATA__">{"f":["' + b + 'Monthly%20Portfolio-%20Nov%2030%202026.xlsx","'
            + b + 'Fortnightly%20Portfolio%20-%20November%2030,%202026.xlsx","'
            + b + 'Monthly%20Portfolio%20-%20September%2030,%202026.xlsx","'
            + b + 'Monthly%20Portfolio-%20May%2031,%202026.xlsx"]}</script>')
    pick = lambda d: find_files(src["listing"], page.encode(), d, ps.link_pattern(src, d))  # noqa: E731
    assert pick(date(2026, 11, 30)) == [b + "Monthly%20Portfolio-%20Nov%2030%202026.xlsx"]
    assert pick(date(2026, 9, 30)) == [b + "Monthly%20Portfolio%20-%20September%2030,%202026.xlsx"]
    assert pick(date(2026, 5, 31)) == [b + "Monthly%20Portfolio-%20May%2031,%202026.xlsx"]


def test_helios_scheme_files():
    """Helios (19-Dec-2026): one file per scheme in the page HTML; fortnightly files skipped."""
    src = next(s for s in ps.SOURCES if s["amc"] == "Helios Mutual Fund")
    b = "/wp-content/uploads/2026/12/"
    names = ["helios-small-cap-fund-monthly-portfolio-as-on-30th-november-2026.xlsx",
             "helios-overnight-fund-fortnightly-portfolio-as-on-30th-november-2026.xls",
             "helios-overnight-fund-monthly-portfolio-as-on-30th-november-2026.xlsx",
             "Helios-Small-Cap-Fund-28th-February-2026.xlsx"]
    html = "".join(f'<a href="{b}{n}">x</a>' for n in names)
    pick = lambda d: [u.rsplit("/", 1)[-1] for u in find_links(html, src["listing"]["url"], ps.link_pattern(src, d))]  # noqa: E731
    assert pick(date(2026, 11, 30)) == [names[0], names[2]]
    assert pick(date(2026, 2, 28)) == [names[3]]


def test_samco_monthly_files():
    """Samco (19-Dec-2026): one .xlsx per scheme, two copies of each link -- only amc_documents/ taken."""
    src = next(s for s in ps.SOURCES if s["amc"] == "Samco Mutual Fund")
    names = ["amc_documents/IN_MF_MONTHLY_PORTFOLIO_November_2026_Samco_Flexicap_Fund_1796878960.xlsx",
             "amc-document-download/IN_MF_MONTHLY_PORTFOLIO_November_2026_Samco_Flexicap_Fund_1796878960.xlsx",
             "amc_documents/IN_MF_Portfolio_Monthly_Fortnightly_OvernightFund_30112026_1796362055.xlsx",
             "amc_documents/IN_MF_HY_PORTFOLIO_March_2026_SAMCOMULTIASSETALLOCATIONFUND_1775806369.xlsx",
             "amc_documents/IN_MF_MONTHLY_PORTFOLIO_October_2026_Samco_Special_Opportunities_Fund_1794226838.xlsx"]
    html = "".join(f'<a href="https://media.samcomf.com/scomamc/{n}">x</a>' for n in names)
    got = find_links(html, src["listing"]["url"], ps.link_pattern(src, date(2026, 11, 30)))
    assert got == ["https://media.samcomf.com/scomamc/" + names[0]]


def test_shriram_monthly_file():
    src = next(s for s in ps.SOURCES if s["amc"] == "Shriram Mutual Fund")
    b = ("https://www.shriramamc.in/uploads/Statutory-disclosure/Monthly--Fortnightly--Weekly-Portfolio-of-Scheme(s)/"
         "Monthly-Portfolio-for-the-Financial-Year/2026-2027/")
    html = (f'<a id="x" target="_blank" title="Download" href="{b}Monthly-Portfolio-Shriram-Mutual-Fund-November-2026.xls">D</a>'
            f'<a href="{b}Monthly-Portfolio-Shriram-Mutual-Fund-October-2026.xls">D</a>')
    assert find_links(html, src["listing"]["url"], ps.link_pattern(src, date(2026, 11, 30))) == [
        b + "Monthly-Portfolio-Shriram-Mutual-Fund-November-2026.xls"]


def test_taurus_two_ids_from_page(monkeypatch):
    """Taurus (19-Dec-2026): year and month Drupal term ids both read off the page into the listing URL."""
    from core.mutual_funds import portfolio_loader as pl
    src = next(s for s in ps.SOURCES if s["amc"] == "Taurus Mutual Fund")

    class R:
        def __init__(self, body):
            self.status_code, self.content = 200, body
    page = (b'<select name="field_monthly_portfolio_target_id"><option value="All">Select Year</option>'
            b'<option value="567">2026</option><option value="558">2025</option></select>'
            b'<select name="field_month_target_id"><option value="All">Select Month</option>'
            b'<option value="290">October</option><option value="291">November</option></select>')
    answer = (b'<a href="/sites/default/files/downloads/Taurus_Mid_Cap_Fund_Monthly_Portfolio_Report_Performance_November_2026.xlsx">D</a>'
              b'<a href="/sites/default/files/downloads/SAI.pdf">D</a>')
    asked = []

    def get(url, **k):
        asked.append(url)
        return R(answer if "target_id" in url else page)
    monkeypatch.setattr(pl, "browser_get", get)
    got = pl.fetch_listing(src, date(2026, 11, 30))
    assert asked[-1].endswith("?field_monthly_portfolio_target_id=567&field_month_target_id=291"), asked
    assert got == ["https://taurusmutualfund.com/sites/default/files/downloads/"
                   "Taurus_Mid_Cap_Fund_Monthly_Portfolio_Report_Performance_November_2026.xlsx"]


def test_old_bridge_scheme_files():
    src = next(s for s in ps.SOURCES if s["amc"] == "Old Bridge Mutual Fund")
    names = ["OBMF_Flexi_Cap_Portfolio_Nov_26_f09321650b.xlsx", "OBMF_Focused_Portfolio_Nov_26_b353bc96cf.xlsx",
             "Monthly_Overlap_November_2026_368a7605cf.xlsx", "Scheme_Dashboard_Nov_26_b69d184c50.xlsx",
             "OBMF_Flexi_Cap_Portfolio_Sept_26_0cfdd46aac.xlsx", "OBMF_Half_Yearly_Financials_Sept_26_d321798b04.xlsx"]
    html = "".join(f'<a href="https://oldbridgemf.com/uploads/{n}">Download</a>' for n in names)
    pick = lambda d: [u.rsplit("/", 1)[-1] for u in find_links(html, src["listing"]["url"], ps.link_pattern(src, d))]  # noqa: E731
    assert pick(date(2026, 11, 30)) == names[:2]
    assert pick(date(2026, 9, 30)) == [names[4]]


def test_zerodha_next_data_names():
    """Zerodha (20-Dec-2026): every report in __NEXT_DATA__, matched on name; spaces in the URL encoded."""
    from core.mutual_funds.portfolio_loader import find_files
    src = next(s for s in ps.SOURCES if s["amc"] == "Zerodha Mutual Fund")
    a = "https://assets.zerodhafundhouse.com/statutory-reports/portfolio-disclosures/"
    page = ('<script id="__NEXT_DATA__" type="application/json">{"props":{"pageProps":{"initialReports":[{"data":[]},'
            '{"data":[{"files":['
            '{"id":"1","name":"ZE100- Monthly Portfolio November 2026","url":"' + a + 'ZE100- Monthly Portfolio November 2026.xlsx"},'
            '{"id":"2","name":"ZELSS - Monthly Portfolio November 2026","url":"' + a + 'ZELSS - Monthly Portfolio November 2026.xlsx"},'
            '{"id":"3","name":"ZELSS - Monthly Portfolio October 2026","url":"' + a + 'ZELSS - Monthly Portfolio October 2026.xlsx"},'
            '{"id":"4","name":"Top 10 Holdings by Issuer as on November 30 2026","url":"x.xlsx"}]}]}]}}}</script>')
    nov = date(2026, 11, 30)
    assert find_files(src["listing"], page.encode(), nov, ps.link_pattern(src, nov)) == [
        a + "ZE100-%20Monthly%20Portfolio%20November%202026.xlsx", a + "ZELSS%20-%20Monthly%20Portfolio%20November%202026.xlsx"]


def test_unifi_mp_files():
    src = next(s for s in ps.SOURCES if s["amc"] == "Unifi Mutual Fund")
    names = ["MP-Unifi-Dynamic-Asset-Allocation-Fund-30112026.xlsx", "MP-Unifi-Flexi-Cap-Fund-30112026.xlsx",
             "FN-Unifi-Liquid-Fund-30112026.xlsx", "MP-Unifi-Flexi-Cap-Fund-31102026.xlsx",
             "Unifi-Flexi-Cap-Fund-HY-31032026.xlsx"]
    html = "".join(f'<a href="https://unifimf.com/wp-content/uploads/fund-sheets/{n}">x</a>' for n in names)
    got = find_links(html, src["listing"]["url"], ps.link_pattern(src, date(2026, 11, 30)))
    assert [u.rsplit("/", 1)[-1] for u in got] == names[:2]


def test_wealth_company_regex_pairs():
    """The Wealth Company (20-Dec-2026): (name, attachment url) pairs in escaped Next.js data."""
    from core.mutual_funds.portfolio_loader import find_files
    src = next(s for s in ps.SOURCES if s["amc"] == "The Wealth Company Mutual Fund")
    page = (r'self.__next_f.push([1,"{\"downloads\":[{\"uploadDate\":\"2026-12-08\",\"id\":3642,'
            r'\"name\":\"Monthly - The Wealth Company Small Cap Fund - Nov 30, 2026\\n\",\"email_trigger\":true,'
            r'\"attachment\":{\"id\":7208,\"url\":\"/uploads/Monthly_portfolio_Small_Cap_e30da1107d.xlsx\"}},'
            r'{\"id\":3624,\"name\":\"Monthly - The Wealth Company Large \u0026 Mid Cap Fund - Nov 30, 2026\",'
            r'\"attachment\":{\"id\":7209,\"url\":\"/uploads/Monthly_portfolio_Large_and_M_Id_Cap_99061234af.xlsx\"}},'
            r'{\"id\":3500,\"name\":\"Monthly - The Wealth Company Small Cap Fund - Oct 31, 2026\",'
            r'\"attachment\":{\"id\":7100,\"url\":\"/uploads/Monthly_portfolio_Small_Cap_old.xlsx\"}}]}"])')
    nov = date(2026, 11, 30)
    assert find_files(ps.fill(src["listing"], nov), page.encode(), nov, ps.link_pattern(src, nov)) == [
        "https://www.wealthcompanyamc.in/uploads/Monthly_portfolio_Small_Cap_e30da1107d.xlsx",
        "https://www.wealthcompanyamc.in/uploads/Monthly_portfolio_Large_and_M_Id_Cap_99061234af.xlsx"]


def test_angel_one_scheme_files():
    src = next(s for s in ps.SOURCES if s["amc"] == "Angel One Mutual Fund")
    b = "https://cms.angelonemf.com/amc-cms/wp-content/uploads/formidable/20/"
    names = ["Monthly-Portfolio-November-2026-Angel-One-Nifty-50-Index-Fund.xlsx", "Monthly-AAUM-Nov-2025.xls",
             "Monthly-Portfolio-October-2026-Angel-One-Nifty-50-Index-Fund.xlsx"]
    html = "".join(f'<a href="{b}{n}">Download</a>' for n in names)
    assert find_links(html, src["listing"]["url"], ps.link_pattern(src, date(2026, 11, 30))) == [b + names[0]]


def test_capitalmind_scheme_files():
    src = next(s for s in ps.SOURCES if s["amc"] == "Capitalmind Mutual Fund")
    names = ["CMFLEXI_Monthly_Portfolio_Disclosure_November_2026_3750730c77.xlsx",
             "CMLIQ_Monthly_Portfolio_Disclosure_November_2026_719a8adffe.xlsx",
             "CMFLEXI_Monthly_Portfolio_Disclosure_August_31_2026_305f4f8af1.xlsx",
             "Product_Dashboard_November_2026_53a265eede.xlsx"]
    html = "".join(f'<a href="https://capitalmindmf.com/uploads/{n}">Download</a>' for n in names)
    pick = lambda d: [u.rsplit("/", 1)[-1] for u in find_links(html, src["listing"]["url"], ps.link_pattern(src, d))]  # noqa: E731
    assert pick(date(2026, 11, 30)) == names[:2]
    assert pick(date(2026, 8, 31)) == [names[2]]


def test_nj_json_urls():
    from core.mutual_funds.portfolio_loader import find_files
    src = next(s for s in ps.SOURCES if s["amc"] == "NJ Mutual Fund")
    a = "https://www.njmutualfund.com/njmutualfundws/api/download/"
    body = ('[{"id":221,"name":"Monthly Portfolio Disclosure 2026-2027","files":['
            '{"id":1197,"label":"NJ_MF_Monthly_Portfolio_NJFCP_November_2026","linkType":"file","url":"'
            + a + 'NJ-MF-Monthly-Portfolio-NJFCP-November-2026-20261209063413.xlsx"},'
            '{"id":1190,"label":"x","linkType":"file","url":"' + a + 'NJ-MF-Monthly-Portfolio-NJFCP-October-2026-20261108063413.xlsx"}]}]')
    nov = date(2026, 11, 30)
    assert find_files(ps.fill(src["listing"], nov), body.encode(), nov, ps.link_pattern(src, nov)) == [
        a + "NJ-MF-Monthly-Portfolio-NJFCP-November-2026-20261209063413.xlsx"]


def test_hsbc_month_folder():
    src = next(s for s in ps.SOURCES if s["amc"] == "HSBC Mutual Fund")
    b = "/en/mutual-funds/investor-resources/-/media/files/attachments/india/mutual-funds/portfolios/"
    links = [b + "document-30112026/hsbc-small-cap-fund-30-nov-2026", b + "document-31102026/hsbc-small-cap-fund-31-oct-2026",
             b + "document-30112026/hsbc-arbitrage-fund-30-nov-2026", "/en/x/factsheet-30112026.pdf"]
    html = "".join(f'<a href="{u}">x</a>' for u in links)
    got = find_links(html, src["listing"]["url"], ps.link_pattern(src, date(2026, 11, 30)))
    assert [u.rsplit("/", 1)[-1] for u in got] == ["hsbc-small-cap-fund-30-nov-2026", "hsbc-arbitrage-fund-30-nov-2026"]


def test_quant_page_method_unwrap(monkeypatch):
    """quant (20-Dec-2026): POST body with the year, JSON {"d": html} unwrapped, matched on the link text."""
    import json as _json
    from core.mutual_funds import portfolio_loader as pl
    src = next(s for s in ps.SOURCES if s["amc"] == "quant Mutual Fund")

    class R:
        def __init__(self, body):
            self.status_code, self.content = 200, body
    html = ("<ul><li><a href='/Admin/disclouser/Monthly_Portfolio_Nov_30112026.xlsx' target='_blank'>November 2026</a></li>"
            "<li><a href='/Admin/disclouser/Monthly_Portfolio_30102026.xlsx'>October 2026</a></li></ul>")
    answer = _json.dumps({"d": html}).replace("<", "\\u003c").replace(">", "\\u003e").encode()
    sent = []

    def post(url, **k):
        sent.append(k.get("data"))
        return R(answer)
    monkeypatch.setattr(pl, "browser_post", post)
    assert pl.fetch_listing(src, date(2026, 11, 30)) == ["https://quantmutual.com/Admin/disclouser/Monthly_Portfolio_Nov_30112026.xlsx"]
    assert "id:'2026',cat:'MONTHLY PORTFOLIO'" in str(sent[0])


def test_discover_puts_found_into_headers(monkeypatch):
    """Navi (22-Dec-2026): the page's WordPress nonce goes into the Wp-Nonce header; the page itself is read without it."""
    from core.mutual_funds import portfolio_loader as pl
    seen = {}

    class R:
        status_code = 200
        content = b'<script>var nv = {"nonce":"0e95c9a0a1"};</script>'

    def fake_get(url, headers=None, timeout=None):
        seen["page_headers"] = headers
        return R()

    monkeypatch.setattr(pl, "browser_get", fake_get)
    listing = {"url": "https://x/api", "url_from": {"page": "https://x/page", "regex": r'"nonce":"([a-f0-9]{10})"'},
               "form": {"a": "1"}, "headers": {"Wp-Nonce": "{found}", "Accept": "application/json"}}
    url, form, body, headers = pl._discover(listing)
    assert headers == {"Wp-Nonce": "0e95c9a0a1", "Accept": "application/json"}
    assert seen["page_headers"] == {"Accept": "application/json"}
    assert url == "https://x/api" and form == {"a": "1"}


def test_bank_of_india_relative_file_paths():
    """Bank of India (22-Dec-2026): GetDocuments may give the workbook as a relative path; "relative" joins it to the site."""
    from core.mutual_funds import portfolio_loader as pl
    src = next(s for s in ps.SOURCES if s["amc"] == "Bank of India Mutual Fund")
    me = date(2026, 11, 30)
    listing, pattern = ps.fill(src["listing"], me), ps.link_pattern(src, me)
    body = (b'{"d":"[{\\"Title\\":\\"MONTHLY-PORTFOLIO - 30-NOVEMBER-2026\\",\\"Url\\":\\"\\/Uploads\\/'
            b'monthly-portfolio---30-november-2026.xlsx\\"},{\\"Url\\":\\"\\/Uploads\\/monthly-portfolio---31-october-2026.xlsx\\"}]"}')
    assert pl.find_files(listing, body, me, pattern) == ["https://www.boimf.in/Uploads/monthly-portfolio---30-november-2026.xlsx"]


def test_choice_report_date_listing():
    """Choice (22-Dec-2026): every scheme's reports in one answer; the month's files are picked by report_date."""
    import json
    from core.mutual_funds import portfolio_loader as pl
    src = next(s for s in ps.SOURCES if s["amc"] == "Choice Mutual Fund")
    me = date(2026, 11, 30)
    listing, pattern = ps.fill(src["listing"], me), ps.link_pattern(src, me)
    body = json.dumps({"data": [
        {"scheme_name": "Choice Nifty 50 Index Fund", "reports": [
            {"report_date": "2026-11-30", "financial_year": "2026-27",
             "file_path": "portfolio-reports/1796712315-Choice_Mutual_Fund_Monthly_Portfolio_Report_November_2026_Nifty-50.xlsx"},
            {"report_date": "2026-10-31", "financial_year": "2026-27",
             "file_path": "portfolio-reports/1794039966-Choice_Mutual_Fund_Monthly_Portfolio_Report_October_2026_Nifty-50.xlsx"}]},
        {"scheme_name": "Choice Large & Mid Cap Fund", "reports": [
            {"report_date": "2026-11-30", "financial_year": "2026-27",
             "file_path": "portfolio-reports/1796725688-Choice_Mutual_Fund_Monthly_Portfolio_Report_November_2026_Large_Midcap_Fund.xlsx"}]},
    ], "filter_count": 2, "total_count": 3}).encode()
    assert sorted(pl.find_files(listing, body, me, pattern)) == [
        "https://doc.choicemf.com/portfolio-reports/1796712315-Choice_Mutual_Fund_Monthly_Portfolio_Report_November_2026_Nifty-50.xlsx",
        "https://doc.choicemf.com/portfolio-reports/1796725688-Choice_Mutual_Fund_Monthly_Portfolio_Report_November_2026_Large_Midcap_Fund.xlsx"]


def _files_of(amc, body, me=date(2026, 11, 30)):
    from core.mutual_funds import portfolio_loader as pl
    src = next(s for s in ps.SOURCES if s["amc"] == amc)
    return pl.find_files(ps.fill(src["listing"], me), body, me, ps.link_pattern(src, me))


def test_abakkus_month_end_title():
    """Abakkus (22-Dec-2026): titles are month-end dates; a mid-month (fortnightly) title is not the month's file."""
    body = ('x\\"title\\":\\"November 30, 2026\\",\\"downloadUrl\\":null,\\"downloadMedia\\":{\\"id\\":1475,\\"name\\":\\"a.xls\\",'
            '\\"url\\":\\"/uploads/Final_Monthly_Portfolio_30_Nov_5ce44bf36a.xls\\"}},{\\"title\\":\\"November 15, 2026\\",'
            '\\"downloadUrl\\":null,\\"downloadMedia\\":{\\"id\\":2,\\"url\\":\\"/uploads/Fortnightly_15_Nov.xls\\"}},'
            '{\\"title\\":\\"November 30, 2026\\",\\"downloadUrl\\":null,\\"downloadMedia\\":{\\"id\\":3,'
            '\\"url\\":\\"/uploads/Nov_30_2026_ff2c43f339.xls\\"}}').encode()   # the daily file of the same date
    assert _files_of("Abakkus Mutual Fund", body) == ["https://www.abakkusmf.com/uploads/Final_Monthly_Portfolio_30_Nov_5ce44bf36a.xls"]


def test_carnelian_heading_then_link():
    """Carnelian (22-Dec-2026): the <h3> heading names scheme and month; the file name is free text."""
    body = ('<h3 class="h">Monthly_Portfolio_Carnelian Liquid Fund_October 2026</h3><p>x</p><a download="" href="/api/documents/file/a.xlsx?prefix=documents%2Fa">'
            '<h3 class="h">Monthly_Portfolio_Carnelian Small Cap Fund_November 2026</h3><p>x</p><a download="" '
            'href="/api/documents/file/Carnelian%20Small%20Cap%20Fund%20monthly%20portfolio%20Novemeber%2026.xlsx?prefix=documents%2Fb">').encode()
    assert _files_of("Carnelian Mutual Fund", body) == [
        "https://carnelianmf.com/api/documents/file/Carnelian%20Small%20Cap%20Fund%20monthly%20portfolio%20Novemeber%2026.xlsx?prefix=documents%2Fb"]


def test_alphagrep_month_in_file_name():
    """AlphaGrep (22-Dec-2026): titles have no year ("November Report"); the file name has month and year."""
    import json
    body = json.dumps({"data": [
        {"title": "November Report", "file": {"url": "/uploads/Alpha_Grep_Mutual_Fund_Flexi_Cap_Fund_Monthly_Portfolio_Report_Nov_2026_042fd96a29.xls"}},
        {"title": "October Report", "file": {"url": "/uploads/October_2026_f0f15b88df.xls"}}]}).encode()
    assert _files_of("AlphaGrep Mutual Fund", body) == [
        "https://cmsweb.alphagrepmf.ai/uploads/Alpha_Grep_Mutual_Fund_Flexi_Cap_Fund_Monthly_Portfolio_Report_Nov_2026_042fd96a29.xls"]


def test_trust_monthly_title():
    """Trust (22-Dec-2026): GetData resultSetArray, title "... as on 30.11.2026", absolute fileurl."""
    import json
    body = json.dumps({"resultSetObject": None, "resultSetArray": [
        {"title": "TRUSTMF Monthly Portfolio Report as on 30.11.2026", "fileurl": "https://www.trustmf.com/docs/Monthly Port_20261209161431.xlsx"},
        {"title": "TRUSTMF Monthly Portfolio Report as on 31.10.2026", "fileurl": "https://www.trustmf.com/docs/Monthly Port_20261109132549.xlsx"}]}).encode()
    assert _files_of("Trust Mutual Fund", body) == ["https://www.trustmf.com/docs/Monthly Port_20261209161431.xlsx"]
