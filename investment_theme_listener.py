# investment_theme_listener.py -- TMT-MDL-US-0010
#
# Watches the investment theme inbox and publishes each Gemini JSON report in TMT for every user
# ("TMT Research", TMT-US-0050). See core/investment_themes/loader.py for the rules.
#
# Folder: DATA_MARKET_DATA_LOADER_INVESTMENT_THEMES_DIR in config/.env if set, else
# <root>/data/market_data_loader/investment_themes (the same <root> config/.env sits in). Under it:
#   inbox/      Sashikant drops the .json files saved from Gemini here
#   processed/  published files
#   failed/     rejected files, each with <name>.reason.txt (fix and drop again)
#
# python investment_theme_listener.py           poll every POLL_INTERVAL_SECONDS, forever
# python investment_theme_listener.py --once    one pass, then exit

import argparse
import logging
import os
import sys
import time
from pathlib import Path

from core.env_validator import load_and_validate_env, EnvValidationError, ENV_FILE_PATH, _parse_env_file
from core.logging_setup import start_run_logging
from core.investment_themes.loader import process_inbox, describe
from core.investment_themes.publisher import ThemePublisher

POLL_INTERVAL_SECONDS = 30
DIR_KEY = "DATA_MARKET_DATA_LOADER_INVESTMENT_THEMES_DIR"

logger = logging.getLogger("investment_theme_listener")


def resolve_themes_dir():
    configured = os.environ.get(DIR_KEY)
    if not configured:
        try:
            configured = _parse_env_file(ENV_FILE_PATH).get(DIR_KEY)
        except OSError:
            configured = None
    if configured:
        return Path(configured)
    return ENV_FILE_PATH.parent.parent / "data" / "market_data_loader" / "investment_themes"


def poll_once(publisher, themes_dir, last_state):
    """One pass; returns the (waiting, stopped) state so repeated identical messages are logged once."""
    try:
        result = process_inbox(themes_dir, publisher)
    except Exception as e:
        logger.error(f"  [ERROR] Investment theme pass failed, files stay in the inbox: {e}")
        return last_state

    for name, body in result.published:
        logger.info(f"  [OK] {describe(name, body)}")
    for name, reason in result.failed:
        logger.warning(f"  [FAILED] {reason} (moved to failed/)")
    state = (tuple(sorted(set(result.waiting))), result.stopped)
    if state != last_state:
        if result.stopped:
            logger.warning(f"  [WAIT] {result.stopped} -- {len(set(result.waiting))} file(s) stay in the inbox, "
                           f"retrying every {POLL_INTERVAL_SECONDS}s.")
        elif result.waiting:
            logger.info(f"  Waiting for: {', '.join(sorted(set(result.waiting)))}")
    return state


def run():
    parser = argparse.ArgumentParser(description="Investment theme publisher (watched folder)")
    parser.add_argument("--once", action="store_true", help="One pass over the inbox, then exit.")
    args = parser.parse_args()

    with start_run_logging("investment_theme_listener"):
        try:
            env_values = load_and_validate_env()
        except EnvValidationError as e:
            logger.error(f"[FAILED] {e}")
            sys.exit(1)

        themes_dir = resolve_themes_dir()
        for sub in ("inbox", "processed", "failed"):
            (themes_dir / sub).mkdir(parents=True, exist_ok=True)
        publisher = ThemePublisher(env_values)
        logger.info(f"Investment theme listener -- watching {themes_dir / 'inbox'} every {POLL_INTERVAL_SECONDS}s.")

        state = ((), None)
        if args.once:
            poll_once(publisher, themes_dir, state)
            return
        try:
            while True:
                state = poll_once(publisher, themes_dir, state)
                time.sleep(POLL_INTERVAL_SECONDS)
        except KeyboardInterrupt:
            logger.info("Shutting down investment theme listener.")


if __name__ == "__main__":
    run()
