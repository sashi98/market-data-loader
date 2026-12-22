# core/mutual_funds/portfolio_loader.py -- TMT-MDL-US-0008
#
# Loads one month of scheme portfolios for every fund house in portfolio_sources: listing (page or API) -> the month's
# file links -> download -> parse (portfolio_parser) -> save (one transaction per file). A file already loaded with the same
# checksum is skipped; a changed file is reloaded. One fund house failing never stops the others. Returns a coverage
# summary for the log and mf_scheduler_run.

import hashlib
import io
import json
import os
import logging
import re
from html import unescape
from urllib.parse import quote, unquote, urljoin

from core.browser_identity import browser_get, browser_post
from core.retry import call_with_retry
from core.mutual_funds import portfolio_parser, portfolio_sources
from core.mutual_funds import persistence as mfdb

logger = logging.getLogger("mf_portfolio_loader")
_NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
_ANY_URL = re.compile(r"""https?://[^\s"'<>\\]+?\.(?:xlsx|xlsm|xls|zip)(?=[\s"'<>\\?#]|$)""", re.I)
_ANY_PATH = re.compile(r'["\'=>]\s*((?!https?:)[^"\'<>\\\r\n]+?\.(?:xlsx|xls|zip))(?=["\'<\\\s?#])', re.I)
_HREF = re.compile(r"""href\s*=\s*["']([^"']+)["']""", re.I)
_ANCHOR = re.compile(r"""<a\b[^>]*?href\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""", re.I | re.S)


def find_anchor_links(html, base_url, pattern):
    """Absolute URLs of every <a> whose visible text matches the month pattern -- for fund houses whose file names say
    nothing about the month (Sundaram: monthlyportfolio_091126174611.xlsx, titled "... Equity & Fund of Funds - Oct
    2026"). An AjaxPro answer is a JS string, so its \\' quotes are undone first."""
    html = html.replace("\\'", "'").replace('\\"', '"')
    out = []
    for raw, inner in _ANCHOR.findall(html):
        text = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", inner))).strip()
        url = urljoin(base_url, unescape(raw.strip()))
        if pattern.search(text) and url not in out:
            out.append(url)
    return out


def find_links(html, base_url, pattern):
    """Absolute URLs of every href in the page whose decoded URL matches the month pattern (de-duplicated, in order)."""
    out = []
    for raw in _HREF.findall(html):
        url = urljoin(base_url, unescape(raw.strip()))
        if pattern.search(unquote(url)) and url not in out:
            out.append(url)
    return out


def _get(url, timeout=(15, 180)):
    url = quote(url, safe=":/?&=%#+,;@!$'()*~[]")   # spaces etc. in a file URL (PGIM: ".../PGIM INDIA SMALL CAP FUND Oct 2026.xlsx")

    def once():
        r = browser_get(url, timeout=timeout)
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code} for {url}")
        return r.content
    return call_with_retry(once, on_retry=lambda n, e: logger.warning(f"    [retry {n}] {e}"))


def _walk_dicts(obj, key):
    """Every dict anywhere inside obj that has `key`."""
    stack = [obj]
    while stack:
        o = stack.pop()
        if isinstance(o, dict):
            if key in o:
                yield o
            stack.extend(o.values())
        elif isinstance(o, list):
            stack.extend(reversed(o))


def _dig(obj, path):
    for k in path:
        obj = obj.get(k) if isinstance(obj, dict) else None
        if obj is None:
            return None
    return obj


def find_files(listing, body, month_end, pattern):
    """The month's file URLs from one listing answer (bytes), per listing["parse"]."""
    if listing.get("unwrap"):   # JSON answer whose HTML sits in one key (quant's ASP.NET page method: {"d": "<a ...>"})
        body = (_dig(json.loads(body.decode("utf-8", errors="replace")), listing["unwrap"]) or "").encode("utf-8")
    if listing.get("parse") == "anchors":
        return find_anchor_links(body.decode("utf-8", errors="replace"), listing.get("base") or listing["url"], pattern)
    if listing.get("parse", "hrefs") == "hrefs":
        base = listing.get("base") or listing["url"]
        return find_links(body.decode("utf-8", errors="replace"), base, pattern)
    if listing["parse"] == "urls":   # file URLs anywhere in the page text, e.g. inside embedded JSON (Tata)
        text = body.decode("utf-8", errors="replace").replace("\\/", "/")
        out = []
        found = _ANY_URL.findall(text)
        if listing.get("relative"):   # also quoted relative paths ending .xlsx / .xls / .zip, joined to the base (Bank of India)
            base = listing.get("base") or listing["url"]
            found += [urljoin(base, quote(p.strip(), safe="/:%?=&")) for p in _ANY_PATH.findall(text)]
        for url in found:
            if pattern.search(unquote(url)) and url not in out:
                out.append(url)
        return out
    if listing["parse"] == "regex":   # (title, url) pairs found by listing["pairs"] in the page text, \" unescaped first
        text = body.decode("utf-8", errors="replace").replace('\\"', '"').replace("\\/", "/")
        out = []
        for title, url in re.findall(listing["pairs"], text):
            title = re.sub(r"\\+([nrt]|$)", " ", title).strip()   # escaped \n / trailing backslashes
            url = urljoin(listing.get("base") or listing["url"], unescape(url))
            if pattern.search(title) and url not in out:
                out.append(url)
        return out
    text = body.decode("utf-8", errors="replace")
    if listing["parse"] == "next_data":
        m = _NEXT_DATA.search(text)
        if not m:
            raise RuntimeError("no __NEXT_DATA__ in the page")
        text = m.group(1)
    data = json.loads(text)
    out = []
    if listing["files"] == "*":   # every object anywhere in the JSON that has the title key (Franklin: one 3 MB tree)
        items = list(_walk_dicts(data, listing["title"][0]))
    else:
        items = _dig(data, listing["files"]) or []
    where = listing.get("where") or {}
    for f in items:
        if any(str(f.get(k)) != str(v) for k, v in where.items()):
            continue
        title, url = _dig(f, listing["title"]), _dig(f, listing["url_key"])
        if not (title and url and pattern.search(str(title).strip())):
            continue
        if listing.get("url_prefix") and not str(url).lower().startswith("http"):
            url = listing["url_prefix"] + quote(str(url), safe="/:%")
        for old, new in listing.get("url_replace") or []:   # e.g. Aditya Birla: CDN host that does not resolve -> site host
            url = str(url).replace(old, new)
        if url not in out:
            out.append(url)
    return out


def _public_token(spec):
    """A fund house's public (no login) API token, e.g. Axis: POST {} to /cms/token -> data.token."""
    r = browser_post(spec["url"], headers={"Content-Type": "application/json"}, json=spec.get("json", {}), timeout=(15, 30))
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code} for the token at {spec['url']}")
    tok = _dig(json.loads(r.content.decode("utf-8", errors="replace")), spec["path"])
    if not tok:
        raise RuntimeError(f"no token in the answer of {spec['url']}")
    return spec.get("prefix", "") + str(tok)


def _discover(listing):
    """The listing request when a part of it must first be read off a page: GET url_from["page"], take
    url_from["regex"]'s first group and put it wherever the URL, form, body or a header has "{found}" -- Sundaram's
    AjaxPro address carries a build hash that changes with every release of their site; Bajaj's WordPress listing needs
    the page's nonce (bajajDownloads.nonce); Navi's sends its nonce in a Wp-Nonce header."""
    spec = listing.get("url_from")
    url, form, body = listing["url"], listing.get("form"), listing.get("body")
    headers = dict(listing.get("headers") or {})
    if not spec:
        return url, form, body, headers
    page_headers = {k: v for k, v in headers.items() if "{found" not in str(v)}
    r = browser_get(spec["page"], headers=page_headers, timeout=(15, 60))
    m = re.search(spec["regex"], r.content.decode("utf-8", errors="replace")) if r.status_code == 200 else None
    if not m:
        raise RuntimeError(f"could not find {spec['regex']!r} on {spec['page']} (HTTP {r.status_code})")
    def put(v):   # "{found}" = the regex's first group; "{found2}", "{found3}" ... = its later groups (Taurus: year + month ids)
        if not isinstance(v, str):
            return v
        for i in range(len(m.groups()), 1, -1):
            v = v.replace("{found%d}" % i, m.group(i) or "")
        return v.replace("{found}", m.group(1))
    return (put(url), ({k: put(v) for k, v in form.items()} if isinstance(form, dict) else form), put(body),
            {k: put(v) for k, v in headers.items()})


def _read_listing(listing):
    def once():
        url, form, body, headers = _discover(listing)
        if listing.get("token"):
            headers[listing["token"].get("header", "Authorization")] = _public_token(listing["token"])
        if listing.get("method", "GET").upper() == "POST":
            r = browser_post(url, headers=headers, json=listing.get("json"),
                             data=form if form is not None else body,
                             timeout=(15, listing.get("timeout", 60)))
        else:   # listing["timeout"]: seconds to wait for a slow listing page (HSBC: ~4.6 MB)
            r = browser_get(url, headers=headers, timeout=(15, listing.get("timeout", 60)))
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code} for {url}")
        return r.content
    return call_with_retry(once, on_retry=lambda n, e: logger.warning(f"    [retry {n}] {e}"))


def _read_pages(listing, month_end, pattern):
    """One listing's files; a listing with "pages": N has "{page}" in its URL and is read page 1..N until a page adds
    no new file (Canara Robeco: 10 files a page); one with "each": [...] has "{each}" and is read once per value, the
    files merged (Invesco: one listing per scheme category)."""
    if listing.get("each"):
        out = []
        for v in listing["each"]:
            one = {k: x for k, x in listing.items() if k != "each"}
            one["url"] = listing["url"].replace("{each}", str(v))
            out.extend(u for u in _read_pages(one, month_end, pattern) if u not in out)
        return out
    if not listing.get("pages"):
        return find_files(listing, _read_listing(listing), month_end, pattern)
    out = []
    for page in range(1, int(listing["pages"]) + 1):
        one = dict(listing, url=listing["url"].replace("{page}", str(page)))
        new = [u for u in find_files(one, _read_listing(one), month_end, pattern) if u not in out]
        if not new:
            break
        out.extend(new)
    return out


def fetch_listing(source, month_end):
    """The month's file URLs of one fund house: its listing, then its fallback listing (if any) when the first one
    fails or has no file for the month. Raises when no listing could be read."""
    pattern = portfolio_sources.link_pattern(source, month_end)
    listing = portfolio_sources.fill(source["listing"], month_end)
    error = None
    while listing:
        try:
            links = _read_pages(listing, month_end, pattern)
            if links or not listing.get("fallback"):
                return links
        except Exception as e:  # noqa: BLE001
            error = e
            if not listing.get("fallback"):
                break
            logger.warning(f"    listing failed ({e}); trying the fallback listing")
        listing = listing.get("fallback")
    if error:
        raise error
    return []


_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def archive_name(amc, month_end, url, sha):
    """Relative path of a downloaded file in the archive: <YYYY-MM>/<fund house>/<file name from the URL>
    (unsafe characters replaced; the file's checksum prefix added when the URL has no usable name)."""
    house = _UNSAFE.sub("_", amc).strip(" ._") or "unknown"
    name = unquote(url.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1])
    name = _UNSAFE.sub("_", name).strip(" ._")[:180]
    if not name or "." not in name:
        name = f"{name or 'file'}_{sha[:12]}.bin"
    return os.path.join(f"{month_end:%Y-%m}", house, name)


def save_original(archive_dir, amc, month_end, url, content, sha):
    """Keeps the downloaded file as it came (TMT-MDL-US-0008: original kept for audit / re-reading). Written to a
    temp name and renamed, so a half-written file is never left under the real name; a file already there with the
    same content is left alone, a changed one is replaced. Never raises -- the database load does not depend on it."""
    if not archive_dir:
        return None
    path = os.path.join(archive_dir, archive_name(amc, month_end, url, sha))
    try:
        if os.path.exists(path):
            with open(path, "rb") as f:
                if hashlib.sha256(f.read()).hexdigest() == sha:
                    return path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".part"
        with open(tmp, "wb") as f:
            f.write(content)
        os.replace(tmp, path)
        return path
    except OSError as e:
        logger.warning(f"    could not keep a copy of {os.path.basename(path)} -- {e}")
        return None


def load_month(conn_factory, month_end, sources=None, force=False, archive_dir=None):
    """
    conn_factory() -> a new DB connection (closed here). force=True reloads files even when unchanged (after a reader fix).
    archive_dir: where each downloaded file is also kept (DATA_MARKET_DATA_LOADER_MF_PORTFOLIO_DIR); None = not kept. Returns {amc: {"files", "loaded", "unchanged", "failed",
    "schemes", "holdings", "error"}}.
    """
    summary = {}
    for src in sources or portfolio_sources.SOURCES:
        amc = src["amc"]
        s = summary.setdefault(amc, {"files": 0, "loaded": 0, "unchanged": 0, "failed": 0, "schemes": 0, "holdings": 0, "error": None})
        try:
            links = fetch_listing(src, month_end)
        except Exception as e:  # noqa: BLE001
            s["error"] = f"listing page: {e}"
            logger.error(f"  {amc}: could not read the file listing -- {e}")
            continue
        s["files"] = len(links)
        if not links:
            s["error"] = "no file for this month in the listing yet"
            logger.info(f"  {amc}: no {month_end:%b-%Y} file in the listing yet.")
            continue
        for url in links:
            try:
                content = _get(url)
                sha = hashlib.sha256(content).hexdigest()
                save_original(archive_dir, amc, month_end, url, content, sha)
                conn = conn_factory()
                try:
                    if not force and mfdb.portfolio_file_unchanged(conn, amc, month_end, url, sha):
                        s["unchanged"] += 1
                        continue
                    schemes = portfolio_parser.parse_any(content, url, src.get("member"))
                    n_sch, n_hold = mfdb.save_portfolio_file(conn, amc, month_end, url, sha, schemes)
                finally:
                    conn.close()
                s["loaded"] += 1
                s["schemes"] += n_sch
                s["holdings"] += n_hold
            except Exception as e:  # noqa: BLE001 -- recorded; the next run retries this file
                s["failed"] += 1
                s["error"] = str(e)[:300]
                logger.error(f"  {amc}: {unquote(url.rsplit('/', 1)[-1])} failed -- {e}")
                try:
                    conn = conn_factory()
                    try:
                        mfdb.record_portfolio_failure(conn, amc, month_end, url, str(e))
                    finally:
                        conn.close()
                except Exception:  # noqa: BLE001
                    pass
        logger.info(f"  {amc}: {s['files']} file(s) -- {s['loaded']} loaded, {s['unchanged']} unchanged, {s['failed']} failed; "
                    f"{s['schemes']} schemes, {s['holdings']} equity holdings.")
    return summary
