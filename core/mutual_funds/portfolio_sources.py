# core/mutual_funds/portfolio_sources.py -- TMT-MDL-US-0008
#
# Where each fund house publishes its monthly portfolio, and which files of that listing are the month's. One entry
# per fund house; adding a fund house = adding an entry here (the generic reader in portfolio_parser handles the SEBI
# layout) plus a test against a saved file. `amc` is the fund house name exactly as in AMFI's NAV file (mf_amc).
#
# listing -- how to get the month's file list (every string value is a template, see FIELDS):
#   {"url": ..., "method": "GET" | "POST", "json": {...} | "form": {...}, "parse": "hrefs" | "json_files"}
#   parse "hrefs":      the answer is HTML; every href is a candidate (matched on its URL-decoded URL).
#   parse "json_files": the answer is JSON; `files` is the key path to the list, `title` / `url_key` the key paths of
#                       one file's name and download URL (matched on the title).
#   parse "urls":       every absolute .xlsx / .xls / .zip URL anywhere in the answer's text (e.g. inside embedded
#                       JSON, escaped slashes included), matched on its URL-decoded URL.
#   "relative": True (parse "urls") -- also quoted relative paths ending .xlsx / .xls / .zip, joined to "base" (Bank of India);
#   parse "next_data":  the answer is a Next.js page; its embedded __NEXT_DATA__ JSON is read like "json_files".
#   "headers": extra request headers; "fallback": a second listing tried when the first fails or finds no file;
#   "url_prefix": put before a relative file URL of a JSON listing (spaces etc. are %-encoded);
#   "url_from" may also use "{{found2}}", "{{found3}}" ... for the regex's later groups (Taurus);
#   parse "regex": listing["pairs"] = a regex with two groups (title, url), run on the page text with \\" unescaped;
#   "unwrap": [key, ...] -- the answer is JSON and the HTML to read sits under that key (quant);
#   "url_replace": [[old, new], ...] -- text replaced in each file URL of a JSON listing (Aditya Birla: CDN host -> site host);
#   "token": {"url", "json", "path", "header", "prefix"} -- a public (no login) API token fetched first and sent in that
#            header (Axis);
#   "files": "*" walks the whole JSON for objects with the title key; "where": {key: value} keeps only matching ones;
#   parse "anchors":    the answer is HTML (or an AjaxPro JS string of HTML); every <a> whose visible TEXT matches is a
#                       file (Sundaram: the file names are only upload timestamps);
#   "body": a raw request body (str) for a POST; "url_from": {"page", "regex"} -- read the page first and put the
#           regex's first group where the URL / form / body has "{{found}}" (Sundaram's AjaxPro address changes with each
#           release; Bajaj's listing needs the page's WordPress nonce);
#   "each": [...] -- the URL has "{{each}}" and is read once per value, the files merged (Invesco: one listing per scheme
#           category -- equity, hybrid, index funds, ETFs);
#   "pages": N -- the URL has "{{page}}" (doubled braces: it survives the month fill) and pages 1..N are read until one
#            adds no new file.
# A file can be an .xlsx (whatever its name), a .zip of workbooks, or an old .xls -- portfolio_parser.parse_any.
# link -- a regex (str.format template: write regex braces doubled, e.g. \d{{1,2}}) every candidate must match.
# FIELDS: {month}="october", {Month}="October", {mon}="oct", {Mon}="Oct", {fy}="2026-27" (Indian financial year), {fyfull}="2026-2027", {year}="2026", {d}="31" (month-end day), {yy}="26", {mm}="10", {m}="10" (no
#         leading zero).
#
# Checked from Sashikant's browser on 28-Nov-2026 (Sep- and Oct-2026 files):
#   SBI  -- the portfolios page builds its file table with a script: POST JSON {FundId, PSYear, PSMonth} to
#           /ajaxcall/CMS/GetSchemePortfolioSheets returns that table as HTML (no login, no cookie). One .xlsx for all
#           schemes; its URL ends in "?sfvrsn=..." (CMS version), so the pattern allows a query string.
#   HDFC -- the page carries only the latest month; any month comes from cms.hdfcfund.com's disclosures API
#           (form POST year / type=monthly / month) as JSON. One .xlsx per scheme; some file URLs end in "_0.xlsx",
#           so the match is on the file title. The API answered Python 403 without the browser's Origin / Referer
#           headers (28-Nov-2026), so they are sent; if it still refuses, the page's own data (latest month only) is
#           the fallback.
#   Nippon -- one workbook for all schemes ("NIMF-MONTHLY-PORTFOLIO-31-Oct-26.xls" -- an .xlsx inside despite the
#           name; some months spell the month out, "31-July-26", so the month is matched as "jul[a-z]*"), linked in the downloads page's own HTML.
#   ICICI Prudential -- one .zip a month ("Monthly-Portfolio-Disclosure-October-2026.zip", ~26 MB), listed by the
#           downloads API apimf.icicipruamc.com/nms/v1/downloads/files (POST JSON, category "Monthly Portfolio
#           Disclosures"; no login, but the site's own headers sourceUrl=DOWNLOADS / env=api and Accept:
#           application/json are needed -- without Accept it answers its HTML page (probe 28-Nov-2026,
#           tests/probe_icici_listing_READONLY.py). File URLs are relative to https://www.icicipruamc.com/blob.
#   Mirae Asset -- one .xlsx per scheme (~100 a month), listed by POST JSON {"request": {"modulename":
#           "portfolio_tab1", "pgno": 1, "pgsize": N}} to /AjaxService/GetDownloadsData (newest first; titles
#           "Portfolio Details as on 31st October 2026 for <scheme>"); 300 rows reach back about three months.
#   PPFAS -- one .xlsx per scheme on the disclosure page's own HTML ("PPFCF_PPFAS_Monthly_Portfolio_Report_October_31_
#           2026.xlsx"); the combined "PPFAS_Monthly_Portfolio_Report_..." workbook repeats the same schemes, so only the
#           per-scheme files are matched. Links carry a "?09112026" stamp, so a query string is allowed.
#   Tata -- one workbook a month, one sheet per scheme ("Monthly Portfolio as on 31st October 2026....xlsx" -- file names
#           vary: "(1)", dots), named in the page's embedded Drupal JSON (not in hrefs); value column "MKT VAL(Rs. Lacs)".
#   Motilal Oswal -- one workbook a month, one sheet per scheme ("Scheme Portfolio Details October 2026.xlsx"), listed by
#           the AEM search API search-documents.json (GET, category "month end portfolio"; also lists fortnightly
#           files, which the title pattern leaves out).
#   Axis -- one consolidated workbook a month, one sheet per scheme ("Monthly Portfolio 31-10-2026"), listed by POST
#           /cms/get-scheme-documents {sdType yearMonthSchemeDocs, sdID sdMonthSchemePortfolio, year, month, schemeCode
#           Consolidated}; needs the site's public token (POST {} to /cms/token -> data.token, sent as Authorization).
#   Canara Robeco -- one .xlsx per scheme (~27), server-rendered list filtered by ?filteryear=&filtermonth= and paged by
#           &pagination=N (10 a page).
#   Franklin Templeton -- one old binary .xls a month ("Monthly-Portfolio-ISIN-30-Oct-2026.xls", BIFF -> xlrd), listed in
#           the 3 MB literature JSON /api/literature/v1/responseLitJson?type=report under id MONTHLY-PORTFOLIO-DSCLR
#           (title "ISIN as on 30 October 2026" -- the last business day, not always the month's last date); the
#           download URL is "/download" + literatureHref.
#   UTI (04-Dec-2026) -- one .zip a month from GET /api/get-consolidate-portfolio-disclosure?year=&month=October (JSON rows
#           [{name "Consolidated Portfolio October 2026", url}], CloudFront file uti_mf_scheme_portfolios_31.10.2026_1.zip).
#           The zip also has futures / dividend / risk-o-meter workbooks; the portfolios are "Sebi Exposure as on 31 Oct
#           2026_FINAL.xlsx" (`member`): ONE sheet with all 87 schemes stacked, each opened by "SCHEME CODE<nnn>STARTS"
#           and named "SCHEME: UTI - Large Cap Fund"; values in lakhs, stated only in the title line "(Market value in
#           Lacs)" -- portfolio_parser.parse_sheet / unit hint.
#   Sundaram (04-Dec-2026) -- the portfolio page builds its list with AjaxPro: POST "Catid=Monthly" to
#           /ajax/Modules_Disclosure_Monthly_Fortnightly_Adhoc_Portfolios,App_Web_<hash>.ashx?_method=GetCategory&_session=no
#           (the hash is read off the page each run). The answer is a JS string of HTML: per month two links, "Monthly
#           Portfolio Disclosure Equity & Fund of Funds - Oct 2026" and "... Fixed Income - Oct 2026", files named only by
#           upload time (/uploaddir/MonthlyPortfolio/monthlyportfolio_091126174611.xlsx) -- matched on the link text.
#   LIC (04-Dec-2026) -- "Consolidated Portfolio" tab: POST form id=639 (Monthly) & month=10 & year=2026 to
#           /downloads/consolidated-portfolio-files (X-Requested-With) returns HTML with two links, "LIC MF Monthly Equity
#           Portfolio_Oct-26.xlsx" and "... Debt Portfolio_Oct-26.xlsx"; one sheet per scheme (33 + an index sheet).
#   Bajaj Finserv (04-Dec-2026) -- WordPress: POST form action=bajaj_get_downloads, nonce (from the downloads page's
#           bajajDownloads -- since Dec-2026; the page's other nonce, ajax_obj, now gets HTTP 403), section_id=757 (Monthly Portfolio), year=2026-27 (financial year), month=October to
#           /wp-admin/admin-ajax.php; JSON {data: {html}} with one link "Bajaj-Finserv-Mutual-Fund_Monthly-Portfolio-as-on-
#           31-Oct-2026-1.xls" on media.bajajamc.com (an .xlsx inside), one sheet per scheme (25).
#   Baroda BNP Paribas (04-Dec-2026) -- one workbook a month (an .xlsx named .xls, ~15 MB, 48 sheets),
#           "BOBBNPMF_Monthly_Portfolio_31-10-2026_20825.xls" (from Nov-2026 "Monthly_Portfolio_BOBBNPMF_30th_Nov_21254.xls",
#           no year -- safe because the page lists only the latest month), linked in the monthly-portfolio page's own HTML -- only the
#           latest month is there, so a month is loaded while it is the latest.
#   PGIM India (04-Dec-2026) -- POST JSON {headerId: "", sectionId: "SECTION_747960037"} (Monthly Portfolio) to
#           /api/v1/brochure/published/disclosure returns every month's files grouped by tab (Equity tab 12, Debt, Fund of
#           Funds, Prior to June 2021); one .xlsx per scheme, title "PGIM INDIA SMALL CAP FUND Oct 2026", URL in pdfPath
#           (has spaces). Hybrid / multi-asset schemes are in the Equity tab.
#   360 ONE (04-Dec-2026) -- the downloads page's own HTML embeds every document as JSON (escaped), incl. "Monthly
#           Portfolio 2026" files on x-docket.360.one: "IN_MF_MONTHLY_PORTFOLIO_Oct2026_Final_fd3f005584.xlsx" (some months
#           .xls, "July2026", "Apr_2026"); one sheet per scheme, titles "360 ONE Liquid Fund - An open ended liquid ...".
#   WhiteOak Capital (04-Dec-2026) -- Strapi CMS: GET cms.whiteoakamc.com/api/scheme-portfolios?filters[period][$eq]=Monthly
#           (newest first, 100 a page = about three months); one .xlsx per scheme, doc_name "WhiteOak Capital Flexi Cap Fund
#           Monthly Portfolio Disclosure - 31st October2026" (no space before the year), file URL in
#           doc_file.data.attributes.url (content.whiteoakamc.com).
#   Aditya Birla Sun Life (19-Dec-2026) -- the portfolio page fills its list by script: GET
#           /postlogin/CustomApi/Resources/FactsheetAccordionById?id=<Monthly Portfolio item>&ctype=...&month=%20&year=0
#           (no cookie) returns JSON AccordionList, every month since years (214), title "Monthly Portfolios as on November
#           30, 2026", pdfUrl on abcscprod.azureedge.net: a .zip with one .xls workbook (file names change every month,
#           so the title is matched).
#   DSP (19-Dec-2026) -- every month's zip is linked in the portfolio-disclosures page's own HTML (debt fortnightly files
#           too, skipped by the "monthend-portfolio" prefix); names change form ("dsp-monthend-portfolio-as-on-30-november-
#           2026.zip", "monthend-portfolios_31_july_2026.zip", "monthend-portfolio-31march2026.zip"); the zip holds "DSP
#           Equity ISIN Portfolio as on 30 Nov 2026.xlsx" and a Debt one (both read; only equity holdings are kept).
#   Union (19-Dec-2026) -- every month's files are in the monthly-portfolio page's own HTML (~1,650 since 2022), inside a
#           script ({ Title: "Monthly Portfolio Report Union Gilt Fund 30-11-2026", Url: "https://..." }), not as hrefs: one .xlsx per scheme (32), in a folder per month: .../fund-portfolio/november-2026/monthly-portfolio-
#           report-union-small-cap-fund-30-11-2026.xlsx (older months "31.10.2022", "?sfvrsn=" suffix).
#   Quantum (19-Dec-2026) -- the combined-portfolio page's own HTML links one .xlsx a month for all funds, file name a
#           GUID (FileCDN/FactSheet/51ba6f00-....xlsx), link text "November 2026 - All Funds" (last 20 months).
#   Groww (19-Dec-2026) -- the portfolio page's own HTML (__NEXT_DATA__) carries every file URL on
#           assets-netstorage.growwmf.in: one .xlsx a month, ".../2026 -2027/Monthly Portfolio- Nov 30 2026.xlsx" (also
#           "Monthly Portfolio - September 30, 2026.xlsx"; fortnightly files skipped by the "Monthly" prefix).
#   Helios (19-Dec-2026) -- the portfolio-disclosure page's own HTML links one file per scheme and month (~235 monthly,
#           plus fortnightly ones, skipped): "helios-small-cap-fund-monthly-portfolio-as-on-30th-november-2026.xlsx" (case
#           and wording vary: "Helios-Small-Cap-Fund-28th-February-2026.xlsx"; some .xls).
#   Samco (19-Dec-2026) -- the statutory-disclosure page's own HTML links every document (~7,000 links, each twice:
#           media.samcomf.com/scomamc/amc_documents/ and an amc-document-download/ copy -- only the first is taken): one
#           .xlsx per scheme, "IN_MF_MONTHLY_PORTFOLIO_November_2026_Samco_Flexicap_Fund_1796878960.xlsx" (overnight fund's
#           monthly/fortnightly and half-yearly files skipped).
#   Shriram (19-Dec-2026) -- the statutory-disclosures page's own HTML links the current financial year's monthly
#           files: one .xls a month, ".../Monthly-Portfolio-for-the-Financial-Year/2026-2027/Monthly-Portfolio-Shriram-
#           Mutual-Fund-November-2026.xls".
#   Taurus (19-Dec-2026) -- Drupal view: GET /monthly-portfolio?field_monthly_portfolio_target_id=<year term id>&field_
#           month_target_id=<month term id> (2026 = 567, November = 291 -- read off the page's dropdowns each run) lists
#           one .xlsx per scheme (8): "Taurus_Mid_Cap_Fund_Monthly_Portfolio_Report_Performance_November_2026.xlsx".
#   Old Bridge (20-Dec-2026) -- the statutory-disclosures page's own HTML links one .xlsx per scheme (3):
#           "uploads/OBMF_Flexi_Cap_Portfolio_Nov_26_f09321650b.xlsx" (September is "Sept_26"; overlap, dashboard and
#           half-yearly files skipped).
#   Zerodha (20-Dec-2026) -- zerodhafundhouse.com/resources/disclosures (redirects to zerodhacasefunds.com): the page's
#           __NEXT_DATA__ lists every report {name, url}; monthly portfolios one .xlsx per scheme, name "ZE100- Monthly
#           Portfolio November 2026", url on assets.zerodhafundhouse.com with plain spaces (encoded by url_replace).
#   Unifi (20-Dec-2026) -- the statutory-documents page's own HTML links one .xlsx per scheme and month under "Monthly
#           Portfolio Disclosure": "fund-sheets/MP-Unifi-Flexi-Cap-Fund-30112026.xlsx" (FN- fortnightly, HY files skipped).
#   The Wealth Company (20-Dec-2026) -- the monthly portfolio-documents page carries its list in escaped Next.js data:
#           {"name":"Monthly - The Wealth Company Small Cap Fund - Nov 30, 2026\n", ..., "attachment":{"url":"/uploads/
#           Monthly_portfolio_Small_Cap_e30da1107d.xlsx"}} (latest month only, file names say nothing of the month) -- read
#           with parse "regex" (title, url pairs).
#   Angel One (20-Dec-2026) -- the downloads page's own HTML links one .xlsx per scheme (11, mostly index funds / ETFs) on
#           cms.angelonemf.com: ".../formidable/20/Monthly-Portfolio-November-2026-Angel-One-Nifty-50-Index-Fund.xlsx".
#   Capitalmind (20-Dec-2026) -- the statutory-disclosures page's own HTML links one .xlsx per scheme (4):
#           "uploads/CMFLEXI_Monthly_Portfolio_Disclosure_November_2026_3750730c77.xlsx" (some months "August_31_2026").
#   NJ (20-Dec-2026) -- GET /njmutualfundws/api/njmf-download?nme=127 (the "Monthly Portfolio Disclosure" downloads page)
#           answers JSON groups per financial year, one .xlsx per scheme: ".../api/download/NJ-MF-Monthly-Portfolio-NJFCP-
#           November-2026-20261209063413.xlsx" (older years use other names; only the current pattern is matched).
#   HSBC (20-Dec-2026) -- the information-library page's own HTML (~4.6 MB) links every document; monthly portfolios are
#           one .xlsx per scheme (45) in a folder per month-end, link without extension: ".../-/media/files/attachments/
#           india/mutual-funds/portfolios/document-30112026/hsbc-small-cap-fund-30-nov-2026" (text "HSBC Small Cap Fund 30
#           November 2026"); the file is an .xlsx (read by content).
#   Navi (22-Dec-2026) -- WordPress: Downloads -> Portfolio -> Monthly -> year / month: POST form financial_year=2026-2027
#           & value=November & category=884 & type=Monthly & order=DESC to /wp-json/nv/v1/documents with a Wp-Nonce header
#           (the page's WordPress nonce); JSON {success, data: [{title, url}]}, one .xlsx per scheme (19 for Nov-2026) on
#           public-assets.prod.navi-tech.in, title "Navi Flexi Cap Fund 1st &#8211; 30th November 2026". The fallback
#           sends no nonce, in case the page's nonce cannot be found.
#   Bank of India (22-Dec-2026) -- Investor Corner -> MONTHLY PORTFOLIO tab: POST JSON {pagno: 0, category: null, fromDate:
#           null, toDate: null, LibraryName: "InvestorCorner", folderName: "MONTHLY PORTFOLIO", CategoryValue: "no"} to
#           /AjaxService.asmx/GetDocuments (no cookie); newest first, 10 a page, titles "MONTHLY-PORTFOLIO - 30-NOVEMBER-2026"
#           (Sep: "30-SEP-2026"), one workbook a month ("monthly-portfolio---30-november-2026.xlsx").
#   Choice (22-Dec-2026) -- Disclosures -> Monthly Portfolio: POST JSON {} to /api/monthly-portfolio-report/portfolio-
#           website-list returns every month of every scheme: data[{scheme_name, reports[{report_date "2026-11-30",
#           financial_year, file_path "portfolio-reports/<upload time>-Choice_..._November_2026_Large_Midcap_Fund.xlsx"}]}];
#           files on doc.choicemf.com. One .xlsx per scheme (5 in Nov-2026; Gold ETF and Overnight hold no stocks). File
#           names change form month to month, so the report date is matched.
#   Abakkus (22-Dec-2026) -- Strapi site: the statutory-disclosures page's own HTML embeds every document as escaped
#           JSON, monthly portfolios titled "November 30, 2026" with downloadMedia.url "/uploads/<name>_<hash>.xls"; the file
#           names change form every month (Final_Monthly_Portfolio_30_Nov, Abakkus_MF_October_31_2026, ...), so the title
#           (month-end date) is matched. One workbook a month.
#   Carnelian (22-Dec-2026) -- the statutory-disclosures page lists the latest files: <h3>Monthly_Portfolio_Carnelian Small
#           Cap Fund_November 2026</h3> then <a download href="/api/documents/file/<name>.xlsx?prefix=documents/...">; file
#           names are free text ("...monthly portfolio Novemeber 26.xlsx"), so the heading is matched. Latest month only.
#   AlphaGrep (22-Dec-2026) -- Strapi CMS: GET cmsweb.alphagrepmf.ai/api/portfolios?populate=* -- titles have no year
#           ("November Report"), but every file name carries month and year ("..._Report_Nov_2026_<hash>.xls",
#           "October_2026_<hash>.xls"), relative "/uploads/..." on cmsweb. One .xls per scheme (3).
#   Trust (22-Dec-2026) -- Disclosures -> Portfolio Disclosures: POST JSON {systemQueryFileName: "disclosuresweb.xml",
#           tagName: "GetDisclosureByType", ..., replaceField: "_slug_", replaceValue: "portfolio-monthly-disclosure"} to
#           /api/api/Trust/GetData (the page asks for all four portfolio slugs; monthly alone is enough); JSON resultSetArray
#           [{title "TRUSTMF Monthly Portfolio Report as on 30.11.2026", fileurl (absolute, on trustmf.com)}], newest first,
#           every month since launch. One workbook a month. (21/22-Dec the site answered 204 No Content for a while.)
#   quant (20-Dec-2026) -- Statutory Disclosures -> MONTHLY PORTFOLIO -> year: ASP.NET page method POST
#           /statutorydisclosures.aspx/displaydisclouser body {id:'2026',cat:'MONTHLY PORTFOLIO'} (from Sashikant's DevTools)
#           answers {"d": "<html>"} with one .xlsx a month for all schemes, link text "November 2026" ->
#           /Admin/disclouser/Monthly_Portfolio_Nov_30112026.xlsx (names vary). ("MONTHLY PORTFOLIO - FUND - WISE" = per
#           scheme files, not used.)
#   Invesco (04-Dec-2026) -- one .xlsx per scheme, listed by GET /api/CompleteMonthlyHoldings?year=&classification= (one
#           call per category: equity 18, hybrid 5, index-funds 4, exchange-traded-fund 4; fund-of-funds hold overseas
#           funds, no Indian shares). Each JSON row is a scheme {Name, JanUrl .. DecUrl}: the month's file is "<Mon>Url"
#           (empty until published), so the title pattern matches any scheme name. Sheet 1 is the SEBI statement, sheet 2
#           a top-10 summary without ISINs (skipped).
#   Kotak (04-Dec-2026) -- one workbook a month, one sheet per scheme (123 sheets, titles "Portfolio of Kotak Flexicap Fund
#           as on 31-Oct-2026"), listed by GET /api/kotakapi/forms/user/getsubheaderList/417?option=51 (JSON subHeaderList,
#           newest first, fortnightly files too -- the title pattern keeps the monthly "Consolidated SEBI Portfolio as on
#           October 31, 2026"); file path in `content`, served from https://vatseelabs-s3.kotakmf.com/.

SOURCES = [
    {
        "amc": "SBI Mutual Fund",
        "listing": {
            "url": "https://www.sbimf.com/ajaxcall/CMS/GetSchemePortfolioSheets",
            "method": "POST",
            "json": {"FundId": "", "PSYear": "{year}", "PSMonth": "{Month}"},
            "parse": "hrefs",
            "base": "https://www.sbimf.com/portfolios",
        },
        "link": r"all-schemes-monthly-portfolio---as-on-\d{{1,2}}(st|nd|rd|th)?-{month}-{year}[0-9a-f-]*\.xlsx(\?.*)?$",
    },
    {
        "amc": "HDFC Mutual Fund",
        "listing": {
            "url": "https://cms.hdfcfund.com/en/hdfc/api/v2/disclosures/monthfortportfolio",
            "method": "POST",
            "form": {"year": "{year}", "type": "monthly", "month": "{m}"},
            "headers": {"Origin": "https://www.hdfcfund.com",
                        "Referer": "https://www.hdfcfund.com/statutory-disclosure/portfolio/monthly-portfolio",
                        "Accept": "application/json, text/plain, */*"},
            "parse": "json_files",
            "files": ["data", "files"],
            "title": ["title"],
            "url_key": ["file", "url"],
            "fallback": {
                "url": "https://www.hdfcfund.com/statutory-disclosure/portfolio/monthly-portfolio",
                "method": "GET",
                "parse": "next_data",
                "files": ["props", "pageProps", "portfolioDataResponse", "data", "files"],
                "title": ["title"],
                "url_key": ["file", "url"],
            },
        },
        "link": r"^Monthly .+ - \d{{1,2}} {Month} {year}\.xlsx$",
    },
    {
        "amc": "Nippon India Mutual Fund",
        "listing": {
            "url": "https://mf.nipponindiaim.com/investor-service/downloads/factsheet-portfolio-and-other-disclosures",
            "method": "GET",
            "parse": "hrefs",
        },
        "link": r"/NIMF-MONTHLY-PORTFOLIO-\d{{1,2}}-{mon}[a-z]*-{yy}\.xlsx?$",
    },
    {
        "amc": "ICICI Prudential Mutual Fund",
        "listing": {
            "url": "https://apimf.icicipruamc.com/nms/v1/downloads/files",
            "method": "POST",
            "headers": {"sourceUrl": "DOWNLOADS", "env": "api", "Accept": "application/json, text/plain, */*",
                        "Content-Type": "application/json", "Origin": "https://www.icicipruamc.com",
                        "Referer": "https://www.icicipruamc.com/"},
            "json": {"categoryId": "26a073d7-08d2-4a95-95fa-f83a4ee51e40", "schemeCategory": "", "userType": "Investor",
                     "fileType": "All", "page": "1", "size": "50", "filter": [], "categoryName": "OTHERS"},
            "parse": "json_files",
            "files": ["success", "data", "files"],
            "title": ["title", "text"],
            "url_key": ["url"],
            "url_prefix": "https://www.icicipruamc.com/blob",
        },
        "link": r"^Monthly Portfolio Disclosure {Month} {year}$",
    },
    {
        "amc": "Mirae Asset Mutual Fund",
        "listing": {
            "url": "https://www.miraeassetmf.co.in/AjaxService/GetDownloadsData",
            "method": "POST",
            "headers": {"Accept": "application/json, text/javascript, */*", "X-Requested-With": "XMLHttpRequest",
                        "Origin": "https://www.miraeassetmf.co.in", "Referer": "https://www.miraeassetmf.co.in/downloads/portfolio"},
            "json": {"request": {"modulename": "portfolio_tab1", "pgno": 1, "pgsize": 300}},
            "parse": "json_files",
            "files": ["Data"],
            "title": ["Title"],
            "url_key": ["URL"],
            "url_prefix": "https://www.miraeassetmf.co.in",
        },
        "link": r"^Portfolio Details as on \d{{1,2}}(st|nd|rd|th)? {Month},? {year} for ",
    },
    {
        "amc": "PPFAS Mutual Fund",
        "listing": {
            "url": "https://amc.ppfas.com/downloads/portfolio-disclosure/",
            "method": "GET",
            "parse": "hrefs",
        },
        "link": r"/[A-Z]+_PPFAS_Monthly_Portfolio_Report_{Month}_\d{{1,2}}_{year}\.xlsx?(\?.*)?$",
    },
    {
        "amc": "Tata Mutual Fund",
        "listing": {
            "url": "https://www.tatamutualfund.com/schemes-related/portfolio",
            "method": "GET",
            "parse": "urls",
        },
        "link": r"/Monthly Portfolio as on \d{{1,2}}(st|nd|rd|th)? {Month},? {year}[^/]*\.xlsx?$",
    },
    {
        "amc": "Motilal Oswal Mutual Fund",
        "listing": {
            "url": "https://www.motilaloswalmf.com/content/aem-cloud-dept-backend-motilal-oswal/api/search-documents.json"
                   "?year=&category=month%20end%20portfolio&month=&type=mf",
            "method": "GET",
            "headers": {"Accept": "application/json, text/plain, */*", "Referer": "https://www.motilaloswalmf.com/downloads/scheme-portfolio-details"},
            "parse": "json_files",
            "files": ["results"],
            "title": ["title"],
            "url_key": ["path"],
            "url_prefix": "https://www.motilaloswalmf.com",
        },
        "link": r"^scheme portfolio details {month},? {year}$",
    },
    {
        "amc": "Axis Mutual Fund",
        "listing": {
            "url": "https://www.axismf.com/cms/get-scheme-documents",
            "method": "POST",
            "token": {"url": "https://www.axismf.com/cms/token", "json": {}, "path": ["data", "token"], "header": "Authorization"},
            "headers": {"Accept": "application/json, text/plain, */*", "Origin": "https://www.axismf.com",
                        "Referer": "https://www.axismf.com/statutory-disclosures"},
            "json": {"sdType": "yearMonthSchemeDocs", "sdID": "sdMonthSchemePortfolio", "year": "{year}", "month": "{Month}",
                     "schemeCode": "Consolidated"},
            "parse": "json_files",
            "files": ["data", "documentList"],
            "title": ["documentName"],
            "url_key": ["docuementURL"],
        },
        "link": r"^Monthly Portfolio \d{{1,2}}-{mm}-{year}$",
    },
    {
        "amc": "Canara Robeco Mutual Fund",
        "listing": {
            "url": "https://www.canararobeco.com/documents/statutory-disclosures/scheme-dashboard/scheme-monthly-portfolio/"
                   "?filteryear={year}&filtermonth={mm}&pagination={{page}}",
            "method": "GET",
            "parse": "hrefs",
            "pages": 8,
        },
        "link": r"/wp-content/uploads/\d{{4}}/\d{{2}}/[^/]*{Month}-{year}\.xlsx$",
    },
    {
        "amc": "Franklin Templeton Mutual Fund",
        "listing": {
            "url": "https://www.franklintempletonindia.com/api/literature/v1/responseLitJson?type=report",
            "method": "GET",
            "headers": {"Accept": "application/json, text/plain, */*", "Referer": "https://www.franklintempletonindia.com/reports"},
            "parse": "json_files",
            "files": "*",
            "where": {"id": "MONTHLY-PORTFOLIO-DSCLR"},
            "title": ["dctermsTitle"],
            "url_key": ["literatureHref"],
            "url_prefix": "https://www.franklintempletonindia.com/download",
        },
        "link": r"^ISIN as on \d{{1,2}} {Month},? {year}$",
    },
    {
        "amc": "UTI Mutual Fund",
        "listing": {
            "url": "https://www.utimf.com/api/get-consolidate-portfolio-disclosure?year={year}&month={Month}",
            "method": "GET",
            "headers": {"Accept": "application/json, text/plain, */*",
                        "Referer": "https://www.utimf.com/downloads/consolidate-all-portfolio-disclosure"},
            "parse": "json_files",
            "files": ["rows"],
            "title": ["name"],
            "url_key": ["url"],
        },
        "link": r"^Consolidated Portfolio {Month},? {year}$",
        "member": r"sebi exposure",
    },
    {
        "amc": "Kotak Mahindra Mutual Fund",
        "listing": {
            "url": "https://www.kotakmf.com/api/kotakapi/forms/user/getsubheaderList/417?option=51&pagination=1&pageSize=120&pageNumber=1",
            "method": "GET",
            "headers": {"Accept": "application/json, text/plain, */*",
                        "Referer": "https://www.kotakmf.com/Information/forms-and-downloads"},
            "parse": "json_files",
            "files": ["subHeaderList"],
            "title": ["subHeaderTitle"],
            "url_key": ["content"],
            "url_prefix": "https://vatseelabs-s3.kotakmf.com/",
        },
        "link": r"^Consolidated SEBI Portfolio as on {Month} \d{{1,2}},? {year}$",
    },
    {
        "amc": "Invesco Mutual Fund",
        "listing": {
            "url": "https://www.invescomutualfund.com/api/CompleteMonthlyHoldings?year={year}&classification={{each}}",
            "each": ["equity", "hybrid", "index-funds", "exchange-traded-fund"],
            "method": "GET",
            "headers": {"Accept": "application/json, text/plain, */*",
                        "Referer": "https://www.invescomutualfund.com/literature-forms/monthly-holdings/equity"},
            "parse": "json_files",
            "files": [],
            "title": ["Name"],
            "url_key": ["{Mon}Url"],
        },
        "link": r"\S",
    },
    {
        "amc": "Sundaram Mutual Fund",
        "listing": {
            "url": "https://www.sundarammutual.com{{found}}?_method=GetCategory&_session=no",
            "url_from": {"page": "https://www.sundarammutual.com/Monthly-Fortnightly-Adhoc-Portfolios",
                         "regex": r"(/ajax/Modules_Disclosure_Monthly_Fortnightly_Adhoc_Portfolios,App_Web_[A-Za-z0-9.]+\.ashx)"},
            "method": "POST",
            "body": "Catid=Monthly",
            "headers": {"Content-Type": "text/plain; charset=utf-8",
                        "Referer": "https://www.sundarammutual.com/Monthly-Fortnightly-Adhoc-Portfolios"},
            "parse": "anchors",
            "base": "https://www.sundarammutual.com/",
        },
        "link": r"^Monthly Portfolio Disclosure .* - {Mon}[a-z]* {year}$",
    },
    {
        "amc": "LIC Mutual Fund",
        "listing": {
            "url": "https://www.licmf.com/downloads/consolidated-portfolio-files",
            "method": "POST",
            "form": {"id": "639", "month": "{m}", "year": "{year}"},
            "headers": {"Accept": "*/*", "X-Requested-With": "XMLHttpRequest",
                        "Referer": "https://www.licmf.com/downloads/monthly-portfolio"},
            "parse": "hrefs",
        },
        "link": r"LIC MF Monthly (Equity|Debt) Portfolio_{Mon}-{yy}\.xlsx$",
    },
    {
        "amc": "Bajaj Finserv Mutual Fund",
        "listing": {
            "url": "https://www.bajajamc.com/wp-admin/admin-ajax.php",
            "url_from": {"page": "https://www.bajajamc.com/downloads?portfolio=",
                         "regex": r'bajajDownloads\s*=\s*\{{[^}}]*"nonce"\s*:\s*"([A-Za-z0-9]+)"'},
            "method": "POST",
            "form": {"action": "bajaj_get_downloads", "nonce": "{{found}}", "section_id": "757", "year": "{fy}",
                     "month": "{Month}"},
            "headers": {"Accept": "*/*", "X-Requested-With": "XMLHttpRequest",
                        "Referer": "https://www.bajajamc.com/downloads?portfolio="},
            "parse": "urls",
        },
        "link": r"Monthly-Portfolio-as-on-\d{{1,2}}-{Mon}[a-z]*-{year}",
    },
    {
        "amc": "Baroda BNP Paribas Mutual Fund",
        "listing": {
            "url": "https://www.barodabnpparibasmf.in/downloads/monthly-portfolio-scheme",
            "method": "GET",
            "parse": "hrefs",
        },
        "link": r"(BOBBNPMF_Monthly_Portfolio_\d{{2}}-{mm}-{year}|Monthly_Portfolio_BOBBNPMF_\d{{1,2}}(st|nd|rd|th)?_{Mon}[a-z]*)_\w*\.xlsx?$",
    },
    {
        "amc": "PGIM India Mutual Fund",
        "listing": {
            "url": "https://www.pgimindia.com/api/v1/brochure/published/disclosure",
            "method": "POST",
            "json": {"headerId": "", "sectionId": "SECTION_747960037"},
            "headers": {"Accept": "application/json, text/plain, */*",
                        "Referer": "https://www.pgimindia.com/mutual-funds/disclosures/Portfolios/Monthly-Portfolio"},
            "parse": "json_files",
            "files": "*",
            "where": {"disclosureTab": 12},
            "title": ["title"],
            "url_key": ["pdfPath"],
        },
        "link": r" {Mon} {year}$",
    },
    {
        "amc": "360 ONE Mutual Fund",
        "listing": {
            "url": "https://www.360.one/asset/mutual-funds/downloads/",
            "method": "GET",
            "parse": "urls",
        },
        "link": r"/IN_MF_MONTHLY_PORTFOLIO_(\d{{1,2}}_)?{Mon}[a-z]*_?{year}[_\w]*\.xlsx?$",
    },
    {
        "amc": "WhiteOak Capital Mutual Fund",
        "listing": {
            "url": ("https://cms.whiteoakamc.com/api/scheme-portfolios?pagination[page]=1&pagination[pageSize]=100"
                    "&sort[0]=published_date:desc&populate=*&filters[period][$eq]=Monthly"),
            "method": "GET",
            "headers": {"Accept": "application/json", "Origin": "https://mf.whiteoakamc.com",
                        "Referer": "https://mf.whiteoakamc.com/"},
            "parse": "json_files",
            "files": ["data"],
            "title": ["attributes", "doc_name"],
            "url_key": ["attributes", "doc_file", "data", "attributes", "url"],
        },
        "link": r"Monthly Portfolio Disclosure\s*-\s*\d{{1,2}}(st|nd|rd|th)?\s*{Month}\s*{year}$",
    },
    {
        "amc": "Aditya Birla Sun Life Mutual Fund",
        "listing": {
            "url": ("https://mutualfund.adityabirlacapital.com/postlogin/CustomApi/Resources/FactsheetAccordionById"
                    "?id=3ccab227-9de5-4494-b78d-2b4f7c0c054a"
                    "&ctype=%2Fsitecore%2Fcontent%2FRoot%2FBSL%2FLibrary%2FLists%2FFAQ%2FCustomer%20Types%2FIndividual"
                    "&month=%20&year=0"),
            "method": "GET",
            "headers": {"Accept": "application/json, text/javascript, */*; q=0.01", "X-Requested-With": "XMLHttpRequest",
                        "Referer": "https://mutualfund.adityabirlacapital.com/forms-and-downloads/portfolio"},
            "parse": "json_files",
            "files": ["AccordionList"],
            "title": ["ResourceLink"],
            "url_key": ["pdfUrl"],
            # pdfUrl is on abcscprod.azureedge.net, which does not resolve everywhere (Azure CDN); the page links the same
            # path on the site's own host
            "url_replace": [["https://abcscprod.azureedge.net/", "https://mutualfund.adityabirlacapital.com/"]],
        },
        "link": r"^Monthly Portfolios? as on {Month} \d{{1,2}},? {year}$",
    },
    {
        "amc": "DSP Mutual Fund",
        "listing": {
            "url": "https://www.dspim.com/mandatory-disclosures/portfolio-disclosures",
            "method": "GET",
            "parse": "hrefs",
        },
        "link": r"monthend-portfolios?[^/]*{mon}[a-z]*[^/]*{year}[^/]*\.zip$",
    },
    {
        "amc": "Union Mutual Fund",
        "listing": {
            "url": "https://www.unionmf.com/about-us/downloads/monthly-portfolio",
            "method": "GET",
            "parse": "urls",   # the links are in a script (Url: "https://...xlsx"), not in hrefs
        },
        "link": r"/{month}-{year}/monthly-portfolio-report-[^/]+\.xlsx?(\?.*)?$",
    },
    {
        "amc": "Quantum Mutual Fund",
        "listing": {
            "url": "https://www.quantumamc.com/portfolio/combined/-1/1/0/0",
            "method": "GET",
            "parse": "anchors",   # file names are GUIDs; the link text says the month
        },
        "link": r"^{Month} {year} - All Funds$",
    },
    {
        "amc": "Groww Mutual Fund",
        "listing": {
            "url": "https://growwmf.in/statutory-disclosure/portfolio",
            "method": "GET",
            "parse": "urls",   # every file URL is in the page's __NEXT_DATA__
        },
        "link": r"/Monthly Portfolio\s*-\s*{Mon}[a-z]*\s+\d{{1,2}},?\s+{year}\.xlsx?$",
    },
    {
        "amc": "Helios Mutual Fund",
        "listing": {
            "url": "https://www.heliosmf.in/portfolio-disclosure/",
            "method": "GET",
            "parse": "hrefs",
        },
        "link": r"/helios-(?![^/]*fortnightly)[^/]*-\d{{1,2}}(st|nd|rd|th)?-{month}-{year}\.xlsx?$",
    },
    {
        "amc": "Samco Mutual Fund",
        "listing": {
            "url": "https://www.samcomf.com/StatutoryDisclosure",
            "method": "GET",
            "parse": "hrefs",
        },
        "link": r"/amc_documents/IN_MF_MONTHLY_PORTFOLIO_{Month}_{year}_[^/]+\.xlsx?$",
    },
    {
        "amc": "Shriram Mutual Fund",
        "listing": {
            "url": "https://www.shriramamc.in/investor-statutory-disclosures",
            "method": "GET",
            "parse": "hrefs",
        },
        "link": r"/Monthly-Portfolio-Shriram-Mutual-Fund-{Month}-{year}\.xlsx?$",
    },
    {
        "amc": "Taurus Mutual Fund",
        "listing": {
            "url": ("https://taurusmutualfund.com/monthly-portfolio"
                    "?field_monthly_portfolio_target_id={{found}}&field_month_target_id={{found2}}"),
            # Drupal term ids of the year and the month, read off the page's own two dropdowns (year first)
            "url_from": {"page": "https://taurusmutualfund.com/monthly-portfolio",
                         "regex": r'value="(\d+)"[^>]*>\s*{year}\s*<[\s\S]*?value="(\d+)"[^>]*>\s*{Month}\s*<'},
            "method": "GET",
            "parse": "hrefs",
        },
        "link": r"_Monthly_Portfolio_[^/]*_{Month}_{year}\.xlsx?$",
    },
    {
        "amc": "Old Bridge Mutual Fund",
        "listing": {
            "url": "https://oldbridgemf.com/statutory-disclosures.html",
            "method": "GET",
            "parse": "hrefs",
        },
        "link": r"/OBMF_[A-Za-z_]+?_Portfolio_{Mon}[a-z]*_{yy}_[0-9a-f]+\.xlsx?$",
    },
    {
        "amc": "Zerodha Mutual Fund",
        "listing": {
            "url": "https://www.zerodhafundhouse.com/resources/disclosures/",
            "method": "GET",
            "parse": "next_data",
            "files": "*",             # every {name, url} object in the page data (the report groups move around)
            "title": ["name"],
            "url_key": ["url"],
            "url_replace": [[" ", "%20"]],   # the file URLs carry plain spaces
        },
        "link": r"^[A-Z0-9]+\s*-\s*Monthly Portfolio {Month} {year}$",
    },
    {
        "amc": "Unifi Mutual Fund",
        "listing": {
            "url": "https://unifimf.com/statutorydocuments/",
            "method": "GET",
            "parse": "hrefs",
        },
        "link": r"/MP-[^/]+-\d{{2}}{mm}{year}\.xlsx?$",
    },
    {
        "amc": "The Wealth Company Mutual Fund",
        "listing": {
            "url": "https://www.wealthcompanyamc.in/literature-forms/portfolio-documents/monthly/",
            "method": "GET",
            "parse": "regex",
            "pairs": r'"name":"([^"]*)"[^{{}}]*?"attachment":\{{[^}}]*?"url":"([^"]+)"',
            "base": "https://www.wealthcompanyamc.in/",
        },
        "link": r"^Monthly - .+ - {Mon}[a-z]* \d{{1,2}}, {year}$",
    },
    {
        "amc": "Angel One Mutual Fund",
        "listing": {
            "url": "https://www.angelonemf.com/downloads",
            "method": "GET",
            "parse": "hrefs",
        },
        "link": r"/Monthly-Portfolio-{Month}-{year}-[^/]+\.xlsx?$",
    },
    {
        "amc": "Capitalmind Mutual Fund",
        "listing": {
            "url": "https://capitalmindmf.com/statutory-disclosures.html",
            "method": "GET",
            "parse": "hrefs",
        },
        "link": r"/CM[A-Z]+_Monthly_Portfolio_Disclosure_{Month}_(\d{{1,2}}_)?{year}_[0-9a-f]+\.xlsx?$",
    },
    {
        "amc": "NJ Mutual Fund",
        "listing": {
            "url": "https://www.njmutualfund.com/njmutualfundws/api/njmf-download?nme=127",
            "method": "GET",
            "headers": {"Accept": "application/json", "Referer": "https://www.njmutualfund.com/njmf-download?nme=127"},
            "parse": "urls",
        },
        "link": r"/NJ-MF-Monthly-Portfolio-[A-Z]+-{Month}-{year}-\d+\.xlsx?$",
    },
    {
        "amc": "HSBC Mutual Fund",
        "listing": {
            "url": "https://www.assetmanagement.hsbc.co.in/en/mutual-funds/investor-resources/information-library",
            "method": "GET",
            "parse": "hrefs",   # ~4.6 MB page, ~6,000 document links
            "timeout": 240,     # the page can take minutes to start answering (dev 20-Dec: two 75 s timeouts)
        },
        "link": r"/mutual-funds/portfolios/document-\d{{2}}{mm}{year}/[^/?]+$",
    },
    {
        "amc": "quant Mutual Fund",
        "listing": {
            "url": "https://quantmutual.com/statutorydisclosures.aspx/displaydisclouser",
            "method": "POST",
            "body": "{{id:'{year}',cat:'MONTHLY PORTFOLIO'}}",
            "headers": {"Content-Type": "application/json; charset=utf-8", "X-Requested-With": "XMLHttpRequest",
                        "Referer": "https://quantmutual.com/statutory-disclosures"},
            "unwrap": ["d"],
            "parse": "anchors",   # link text "November 2026"; file names vary ("Monthly_Portfolio_Nov_30112026.xlsx")
            "base": "https://quantmutual.com/",
        },
        "link": r"^{Month} {year}$",
    },
    {
        "amc": "Navi Mutual Fund",
        "listing": {
            "url": "https://navi.com/wp-json/nv/v1/documents",
            "url_from": {"page": "https://navi.com/mutual-fund/downloads/portfolio/",
                         "regex": r'(?i)nonce\\?["\']?\s*[:=]\s*\\?["\']([a-f0-9]{{10}})\\?["\']'},
            "method": "POST",
            "form": {"financial_year": "{fyfull}", "value": "{Month}", "category": "884", "type": "Monthly", "order": "DESC"},
            "headers": {"Accept": "application/json, text/javascript, */*; q=0.01", "X-Requested-With": "XMLHttpRequest",
                        "Origin": "https://navi.com", "Referer": "https://navi.com/mutual-fund/downloads/portfolio/",
                        "Wp-Nonce": "{{found}}"},
            "parse": "json_files",
            "files": ["data"],
            "title": ["title"],
            "url_key": ["url"],
            "fallback": {
                "url": "https://navi.com/wp-json/nv/v1/documents",
                "method": "POST",
                "form": {"financial_year": "{fyfull}", "value": "{Month}", "category": "884", "type": "Monthly", "order": "DESC"},
                "headers": {"Accept": "application/json, text/javascript, */*; q=0.01", "X-Requested-With": "XMLHttpRequest",
                            "Origin": "https://navi.com", "Referer": "https://navi.com/mutual-fund/downloads/portfolio/"},
                "parse": "json_files",
                "files": ["data"],
                "title": ["title"],
                "url_key": ["url"],
            },
        },
        "link": r"^Navi .+[ _]1st .+ \d{{1,2}}(st|nd|rd|th)? {Month},? {year}$",   # "...Index Fund_1st &#8211; 30th ..." too
    },
    {
        "amc": "Bank of India Mutual Fund",
        "listing": {
            "url": "https://www.boimf.in/AjaxService.asmx/GetDocuments",
            "method": "POST",
            "json": {"pagno": 0, "category": None, "fromDate": None, "toDate": None, "LibraryName": "InvestorCorner",
                     "folderName": "MONTHLY PORTFOLIO", "CategoryValue": "no"},
            "headers": {"Accept": "*/*", "X-Requested-With": "XMLHttpRequest", "Origin": "https://www.boimf.in",
                        "Referer": "https://www.boimf.in/investor-corner"},
            "parse": "urls",
            "relative": True,
            "base": "https://www.boimf.in/",
        },
        "link": r"monthly[-_ ]*portfolio[-_ ]*\d{{1,2}}[-_ ]*({month}|{mon})[-_ ]*{year}[^/]*\.(xlsx?|zip)$",
    },
    {
        "amc": "Choice Mutual Fund",
        "listing": {
            "url": "https://choicemf.com/api/monthly-portfolio-report/portfolio-website-list",
            "method": "POST",
            "json": {},
            "headers": {"Accept": "application/json, text/plain, */*", "Origin": "https://choicemf.com",
                        "Referer": "https://choicemf.com/disclosures/monthly-portfolio"},
            "parse": "json_files",
            "files": "*",
            "title": ["report_date"],
            "url_key": ["file_path"],
            "url_prefix": "https://doc.choicemf.com/",
        },
        "link": r"^{year}-{mm}-\d{{2}}$",
    },
    {
        "amc": "Abakkus Mutual Fund",
        "listing": {
            "url": "https://www.abakkusmf.com/statutory-disclosures.html",
            "method": "GET",
            "parse": "regex",
            "pairs": r'"title":"([^"]+)","downloadUrl":(?:null|"[^"]*"),"downloadMedia":\{{(?:(?!"title")[\s\S])*?"url":"((?!/uploads/[A-Za-z]{{3}}_\d{{1,2}}_\d{{4}}_)[^"]+)"',
            "base": "https://www.abakkusmf.com/",   # daily portfolios ("/uploads/Nov_30_2026_<hash>.xls") share the title
        },
        "link": r"^{Month} {d},? {year}$",
    },
    {
        "amc": "Carnelian Mutual Fund",
        "listing": {
            "url": "https://carnelianmf.com/statutory-disclosures",
            "method": "GET",
            "parse": "regex",
            "pairs": r'<h3[^>]*>(Monthly_Portfolio_[^<]+)</h3>(?:(?!<h3)[\s\S]){{0,800}}?<a download="" href="([^"]+)"',
            "base": "https://carnelianmf.com/",
        },
        "link": r"^Monthly_Portfolio_.+_{Month} {year}$",
    },
    {
        "amc": "AlphaGrep Mutual Fund",
        "listing": {
            "url": "https://cmsweb.alphagrepmf.ai/api/portfolios?populate=*&sort[0]=createdAt:desc&pagination[pageSize]=100",
            "method": "GET",
            "headers": {"Accept": "application/json", "Origin": "https://www.alphagrepmf.ai", "Referer": "https://www.alphagrepmf.ai/"},
            "parse": "json_files",
            "files": ["data"],
            "title": ["file", "url"],
            "url_key": ["file", "url"],
            "url_prefix": "https://cmsweb.alphagrepmf.ai",
        },
        "link": r"[/_]({Month}|{Mon})_{year}_[0-9a-f]+\.xlsx?$",
    },
    {
        "amc": "Trust Mutual Fund",
        "listing": {
            "url": "https://www.trustmf.com/api/api/Trust/GetData",
            "method": "POST",
            "json": {"systemQueryFileName": "disclosuresweb.xml", "tagName": "GetDisclosureByType", "searchField": "",
                     "searchValue": "", "sortField": "uploaddate", "sortDirection": "DESC", "replaceField": "_slug_",
                     "replaceValue": "portfolio-monthly-disclosure"},
            "headers": {"Accept": "*/*", "Origin": "https://www.trustmf.com",
                        "Referer": "https://www.trustmf.com/disclosures?activeTab=portfolio-disclosures"},
            "parse": "json_files",
            "files": ["resultSetArray"],
            "title": ["title"],
            "url_key": ["fileurl"],
        },
        "link": r"Monthly Portfolio Report as on {d}\.{mm}\.{year}$",
    },
]


def fields(month_end):
    return {"month": month_end.strftime("%B").lower(), "Month": month_end.strftime("%B"),
            "mon": month_end.strftime("%b").lower(), "year": str(month_end.year), "yy": f"{month_end.year % 100:02d}", "mm": f"{month_end.month:02d}",
            "m": str(month_end.month), "Mon": month_end.strftime("%b"), "d": str(month_end.day),
            "fy": (f"{month_end.year}-{(month_end.year + 1) % 100:02d}" if month_end.month >= 4
                   else f"{month_end.year - 1}-{month_end.year % 100:02d}"),
            "fyfull": (f"{month_end.year}-{month_end.year + 1}" if month_end.month >= 4
                       else f"{month_end.year - 1}-{month_end.year}")}


def fill(template, month_end):
    """Fills every string of a template (str / dict / list) with the month's fields."""
    f = fields(month_end)
    if isinstance(template, str):
        return template.format(**f)
    if isinstance(template, dict):
        return {k: fill(v, month_end) for k, v in template.items()}
    if isinstance(template, list):
        return [fill(v, month_end) for v in template]
    return template


def link_pattern(source, month_end):
    import re
    return re.compile(source["link"].format(**fields(month_end)), re.I)
