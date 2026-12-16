# core/investment_themes/loader.py -- TMT-MDL-US-0010
#
# Publishes the admin's investment theme research (Gemini JSON, TMT-US-0050) for every TMT user.
#
# Sashikant gives TMT's Investment Theme JSON prompt to Gemini, saves the answer as a .json file
# (e.g. INVESTMENT_THEME_NUCLEAR_INDIA.json) and drops it into <themes dir>/inbox. Each poll of
# investment_theme_listener.py calls process_inbox():
#   - a file still being written (changed in the last STABLE_SECONDS, or a browser .crdownload/.part) waits;
#   - any other file that is not .json -> failed/ with <name>.reason.txt;
#   - each .json, oldest first, is POSTed to tmt (POST /api/admin/investment-themes/published) by `publish(path)`,
#     which returns (HTTP status, response body). tmt checks the file against the Investment Theme template and
#     publishes it: a new theme, or a new version of the theme with the same themeName ("skipped" when this exact
#     file is already a version);
#       2xx          -> processed/ (tmt's answer is logged: theme, version, stocks, not matched, warnings);
#       400/409/413/415/422 -> failed/ with tmt's reason in <name>.reason.txt (fix the file and drop it again);
#       anything else (backend down, starting, in maintenance, 5xx) -> publish raises TransientError: the file and
#       every later one stay in the inbox for the next poll. Nothing is ever lost.
# A browser's duplicate-download suffix ("... (1).json") needs nothing special: the same content is "skipped" by tmt.
# The theme's name comes from the JSON (frontMatter.themeName), never from the file name.

import json
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime

PARTIAL_SUFFIXES = (".crdownload", ".part", ".tmp", ".download")
STABLE_SECONDS = 10
REJECTED_STATUSES = (400, 409, 413, 415, 422)


class TransientError(Exception):
    """tmt could not be reached or could not take the file right now -- try again on the next poll."""


@dataclass
class InboxResult:
    published: list = field(default_factory=list)  # (file name, tmt response dict) -- includes "skipped" ones
    failed: list = field(default_factory=list)     # (file name, reason)
    waiting: list = field(default_factory=list)    # file names left for the next poll
    stopped: str = None                             # why the pass stopped early (TransientError text), if it did


def describe(name, body):
    """One log line for tmt's answer."""
    if not isinstance(body, dict):
        return f"{name}: published"
    theme = body.get("themeName") or "?"
    if body.get("skipped"):
        return f"{name}: already version {body.get('versionNo')} of '{theme}' -- nothing new, skipped"
    what = "new theme" if body.get("newTheme") else "new version"
    parts = [f"{name}: '{theme}' v{body.get('versionNo')} published ({what}), {body.get('stockCount', 0)} stock(s)"]
    if body.get("stocksAdded") or body.get("stocksRemoved"):
        parts.append(f"+{body.get('stocksAdded', 0)} -{body.get('stocksRemoved', 0)}")
    unmatched = body.get("unmatched") or []
    if unmatched:
        parts.append(f"not in the stock universe: {', '.join(unmatched[:10])}{' ...' if len(unmatched) > 10 else ''}")
    warnings = body.get("warnings") or []
    if warnings:
        parts.append(f"{len(warnings)} warning(s), status {body.get('status')}")
    return "; ".join(parts)


def reason_from(status, body, text=""):
    """tmt's error message for failed/<name>.reason.txt."""
    msg = None
    if isinstance(body, dict):
        msg = body.get("message") or body.get("error") or body.get("detail")
    if not msg:
        msg = (text or "").strip()[:2000] or "no details"
    return f"TMT rejected the file (HTTP {status}): {msg}"


def _move(path, folder):
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / path.name
    if target.exists():
        target = folder / f"{path.stem}_{datetime.now().strftime('%Y%m%d_%H%M%S')}{path.suffix}"
    shutil.move(str(path), str(target))
    return target


def _fail(path, folder, reason):
    moved = _move(path, folder)
    moved.with_name(moved.name + ".reason.txt").write_text(reason + "\n", encoding="utf-8")


def _local_check(path):
    """Cheap checks before sending (tmt does the real validation). Returns a reason, or None when it looks sendable."""
    try:
        size = path.stat().st_size
    except OSError as e:
        return f"{path.name} could not be read: {e}"
    if size == 0:
        return f"{path.name} is empty"
    if size > 1024 * 1024:
        return f"{path.name} is {size // 1024} KB; the limit is 1 MB"
    return None


def process_inbox(themes_dir, publish, now=None):
    """
    One pass over <themes_dir>/inbox. `publish(path)` sends one file to tmt and returns (status, body) -- body is the
    parsed JSON answer (or None) -- or raises TransientError. Returns an InboxResult.
    """
    now = time.time() if now is None else now
    inbox, processed, failed = themes_dir / "inbox", themes_dir / "processed", themes_dir / "failed"
    inbox.mkdir(parents=True, exist_ok=True)
    result = InboxResult()

    ready = []
    for p in sorted(inbox.iterdir()):
        if not p.is_file() or p.name.startswith(".") or p.name.endswith(".reason.txt"):
            continue
        lower = p.name.lower()
        if lower.endswith(PARTIAL_SUFFIXES):
            result.waiting.append(p.name)
            continue
        if not lower.endswith(".json"):
            reason = f"{p.name} is not a .json file (save Gemini's answer as <name>.json)"
            _fail(p, failed, reason)
            result.failed.append((p.name, reason))
            continue
        if now - p.stat().st_mtime < STABLE_SECONDS:
            result.waiting.append(p.name)
            continue
        ready.append(p)

    # Oldest first: a later file for the same theme becomes the later version.
    ready.sort(key=lambda p: (p.stat().st_mtime, p.name))
    for i, p in enumerate(ready):
        problem = _local_check(p)
        if problem:
            _fail(p, failed, problem)
            result.failed.append((p.name, problem))
            continue
        try:
            status, body = publish(p)
        except TransientError as e:
            result.stopped = str(e)
            result.waiting.extend(q.name for q in ready[i:])
            break
        if 200 <= status < 300:
            _move(p, processed)
            result.published.append((p.name, body if isinstance(body, dict) else {}))
        elif status in REJECTED_STATUSES:
            reason = reason_from(status, body)
            _fail(p, failed, reason)
            result.failed.append((p.name, reason))
        else:
            result.stopped = f"TMT answered HTTP {status} for {p.name}"
            result.waiting.extend(q.name for q in ready[i:])
            break
    return result


def parse_body(response_text):
    try:
        return json.loads(response_text) if response_text else None
    except ValueError:
        return None
