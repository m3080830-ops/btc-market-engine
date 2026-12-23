"""Small, testable helpers for idempotent M15 close-event scheduling."""

M15_INTERVAL_SECONDS = 900


def last_claimed_m15_close(conn, symbol):
    """Return the persisted UTC close boundary already processed for a symbol."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS m15_signal_cursor (
            symbol TEXT PRIMARY KEY,
            candle_close_ts INTEGER NOT NULL,
            source TEXT NOT NULL,
            triggered_at INTEGER NOT NULL
        )
        """
    )
    row = conn.execute(
        "SELECT candle_close_ts FROM m15_signal_cursor WHERE symbol=?",
        (str(symbol),),
    ).fetchone()
    return int(row[0]) if row else 0


def claim_m15_close(conn, symbol, candle_close_ts, *, source, triggered_at):
    """Persistently claim a strictly newer UTC M15 close for one symbol.

    SQLite's conditional UPSERT makes the claim atomic across REST and WS
    callbacks, and survives process restarts.
    """
    candle_close_ts = int(candle_close_ts)
    if not symbol or candle_close_ts <= 0:
        return False
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS m15_signal_cursor (
            symbol TEXT PRIMARY KEY,
            candle_close_ts INTEGER NOT NULL,
            source TEXT NOT NULL,
            triggered_at INTEGER NOT NULL
        )
        """
    )
    cursor = conn.execute(
        """
        INSERT INTO m15_signal_cursor(symbol, candle_close_ts, source, triggered_at)
        VALUES(?, ?, ?, ?)
        ON CONFLICT(symbol) DO UPDATE SET
            candle_close_ts=excluded.candle_close_ts,
            source=excluded.source,
            triggered_at=excluded.triggered_at
        WHERE excluded.candle_close_ts > m15_signal_cursor.candle_close_ts
        """,
        (str(symbol), candle_close_ts, str(source), int(triggered_at)),
    )
    return cursor.rowcount == 1


def m15_poll_interval_seconds(now_utc_ts, *, fast_interval=8, slow_interval=25, fast_window=90):
    """Poll more often in the 90s before/after each UTC M15 boundary."""
    phase = int(now_utc_ts) % M15_INTERVAL_SECONDS
    if phase <= fast_window or phase >= M15_INTERVAL_SECONDS - fast_window:
        return int(fast_interval)
    return int(slow_interval)


def claim_m15_close_after_success(
    conn, symbol, candle_close_ts, *, source, triggered_at, analysis_succeeded
):
    """Advance the durable cursor only after the candle analysis completed."""
    if not analysis_succeeded:
        return False
    return claim_m15_close(
        conn, symbol, candle_close_ts,
        source=source, triggered_at=triggered_at,
    )
