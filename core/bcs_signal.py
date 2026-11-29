# core/bcs_signal.py -- TMT-MDL-US-0007 (29-Nov-2026)
#
# "BCS finished" signal, so the MF scheduler starts right after the bhav copy scheduler's evening cycle instead of
# guessing a time (Sashikant: "when BCS finishes a signal should be raised to run mf").
#   - BCS calls notify_cycle_finished() right after it records a completed cycle
#     (maintenance_status.scheduler_last_cycle_completed_at): Postgres NOTIFY on CHANNEL, payload = cycle date.
#   - The MF scheduler LISTENs on CHANNEL (wait_for_signal). A NOTIFY is not stored -- one sent while the MF scheduler
#     was down or reconnecting is lost -- so bcs_finished_since() reads that same timestamp as the durable record, and
#     the MF scheduler re-checks it every few minutes while it waits (same LISTEN + fallback-poll pattern as
#     stock_universe_update_listener.py).
# Both sides fail soft: a signal that cannot be sent or received never stops BCS or the MF scheduler.

import logging
import select

from core.db_client import get_connection, DbConnectionError

CHANNEL = "bcs_cycle_finished"
logger = logging.getLogger("bcs_signal")


def notify_cycle_finished(env_values, cycle_date):
    """BCS side: NOTIFY bcs_cycle_finished '<YYYY-MM-DD>'. Never raises."""
    try:
        conn = get_connection(env_values)
        try:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("SELECT pg_notify(%s, %s)", (CHANNEL, cycle_date.isoformat() if cycle_date else ""))
        finally:
            conn.close()
        logger.info(f"  Signalled '{CHANNEL}' -- the MF scheduler can start now.")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"  Could not send the '{CHANNEL}' signal ({e}) -- the MF scheduler will notice from "
                       f"maintenance_status within a few minutes.")


def bcs_finished_since(env_values, since):
    """True when BCS recorded a completed cycle at or after `since` (aware datetime). The durable twin of the NOTIFY."""
    conn = get_connection(env_values)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT scheduler_last_cycle_completed_at FROM maintenance_status WHERE id = 1")
            row = cur.fetchone()
    finally:
        conn.close()
    done_at = row[0] if row else None
    if done_at is None:
        return False
    if done_at.tzinfo is None:            # TIMESTAMP column written in IST (BCS passes datetime.now(IST))
        done_at = done_at.replace(tzinfo=since.tzinfo)
    return done_at >= since


def open_listener(env_values):
    """A dedicated autocommit connection LISTENing on CHANNEL, or None (never raises) -- the caller then just polls."""
    try:
        conn = get_connection(env_values)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(f"LISTEN {CHANNEL};")
        return conn
    except (DbConnectionError, Exception) as e:  # noqa: BLE001
        logger.warning(f"  Could not LISTEN on '{CHANNEL}' ({e}) -- checking maintenance_status every few minutes instead.")
        return None


def wait_for_signal(listen_conn, timeout_seconds):
    """Blocks until a NOTIFY arrives on listen_conn or the timeout passes. True = signal received."""
    if listen_conn is None:
        import time
        time.sleep(timeout_seconds)
        return False
    try:
        ready, _, _ = select.select([listen_conn], [], [], timeout_seconds)
        if not ready:
            return False
        listen_conn.poll()
        got = bool(listen_conn.notifies)
        listen_conn.notifies.clear()
        return got
    except Exception as e:  # noqa: BLE001
        logger.warning(f"  LISTEN connection failed ({e}) -- falling back to checking maintenance_status.")
        return False
