import os
import time
import json
import html
import sqlite3
import threading
import urllib.error
import urllib.request
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

from strategy import (
    find_latest_setup,
    find_historical_setups,
    choose_structural_sl,
    planned_trade,
    build_entry,
    MIN_RR as STRATEGY_MIN_RR,
)
from m15_polling import claim_m15_close_after_success, last_claimed_m15_close, m15_poll_interval_seconds

try:
    from mexc_futures_live import MexcFuturesLive
except Exception as _mexc_live_import_exc:
    MexcFuturesLive = None
    MEXC_LIVE_IMPORT_ERROR = type(_mexc_live_import_exc).__name__
else:
    MEXC_LIVE_IMPORT_ERROR = None

LIVE_EXECUTORS = {}
LIVE_REFRESH_LOCK = threading.Lock()
M15_WS_LAST_CANDLE = {}
# One-time per position: deep M1 recovery when the position predates the
# normal 2,000-candle window and its recorded max-R never reached protection.
M1_TRAIL_BACKFILL_DONE = set()


# ============================================================
# CONFIG
# ============================================================

SYMBOLS = ["BTC_USDT", "ETH_USDT"]
SYMBOL_LABELS = {"BTC_USDT": "BTC", "ETH_USDT": "ETH"}

BASE_URL = "https://api.mexc.com/api/v1/contract/kline"

POLL_SECONDS = 30  # M1 trailing and position reconciliation; M15 signals use independent REST/WS close events.

DB_FILE = os.environ.get("DB_FILE", "/data/market_history.db")

# At +0.5R protect -0.5R; M1 swing trailing starts at +0.7R.
SL_PROTECT_ACTIVATION_R = 0.5
SL_PROTECT_LOCK_R = -0.5
TRAIL_ACTIVATION_R = 0.7
M1_SWING_LEFT = 2
M1_SWING_RIGHT = 2
M1_HISTORY = 30000
DEFAULT_RISK_USD = 100.0
# Hide website history dated 10 October 2026 and earlier (UTC).
HISTORY_CUTOFF_TS = int(datetime(2026, 10, 11, tzinfo=timezone.utc).timestamp())

H4_HISTORY = 200
H1_HISTORY = 300
D1_HISTORY = 120
M15_HISTORY = 2000
M5_HISTORY = 2000

M15_CONFIRM_CANDLES = 16
M5_ENTRY_CANDLES = 8
MIN_SETUP_RR = 1.0

PORT = int(
    os.environ.get(
        "PORT",
        "3000"
    )
)


# ============================================================
# BASIC HELPERS
# ============================================================

BTC_MIN_STOP_DISTANCE_PCT = 0.005
ETH_MIN_STOP_DISTANCE_PCT = 0.005
MIN_STOP_DISTANCE_PCT_BY_SYMBOL = {
    "BTC_USDT": BTC_MIN_STOP_DISTANCE_PCT,
    "ETH_USDT": ETH_MIN_STOP_DISTANCE_PCT,
}


def passes_minimum_stop_distance(symbol, entry_price, stop_price):
    """Apply the configured initial Entry-to-SL minimum to BTC and ETH."""
    min_distance_pct = MIN_STOP_DISTANCE_PCT_BY_SYMBOL.get(symbol)
    if min_distance_pct is None:
        return True
    try:
        entry = float(entry_price)
        stop = float(stop_price)
    except (TypeError, ValueError):
        return False
    if entry <= 0:
        return False
    return abs(entry - stop) >= entry * min_distance_pct


def now_ts():
    return int(time.time())


def fmt_ts(ts):

    if not ts:
        return "—"

    return datetime.fromtimestamp(
        int(ts),
        tz=timezone.utc
    ).strftime(
        "%Y-%m-%d %H:%M UTC"
    )


def fmt_num(v, d=2):

    if v is None:
        return "—"

    return f"{float(v):,.{d}f}"


def fmt_r(v):

    if v is None:
        return "—"

    return f"{float(v):+.2f}R"


# ============================================================
# DATABASE
# ============================================================

def db_conn():

    db_dir = os.path.dirname(DB_FILE)
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)

    c = sqlite3.connect(
        DB_FILE,
        timeout=30
    )

    c.row_factory = sqlite3.Row

    return c


def init_db():
    with db_conn() as c:
        existing = {row[1] for row in c.execute("PRAGMA table_info(setups)").fetchall()}
        if existing and "symbol" not in existing:
            c.execute("ALTER TABLE setups RENAME TO setups_legacy")

        c.execute("""
        CREATE TABLE IF NOT EXISTS setups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL DEFAULT 'BTC_USDT',
            setup_time INTEGER NOT NULL,
            direction TEXT NOT NULL,
            setup_price REAL NOT NULL,
            setup_sl REAL,
            status TEXT NOT NULL DEFAULT 'NIEPOTWIERDZONY',
            confirm_time INTEGER,
            confirm_price REAL,
            entry_time INTEGER,
            entry_price REAL,
            position_sl REAL,
            exit_time INTEGER,
            exit_price REAL,
            exit_reason TEXT,
            exit_r REAL,
            setup_max_r REAL,
            setup_min_r REAL,
            position_max_r REAL,
            position_min_r REAL,
            trail_r REAL,
            planned_target REAL,
            planned_rr REAL,
            decision_reason TEXT,
            entry_model TEXT,
            pa_trigger TEXT,
            trail_time INTEGER,
            trail_price REAL,
            position_last_candle INTEGER,
            last_update INTEGER NOT NULL DEFAULT 0,
            UNIQUE(symbol, setup_time)
        )
        """)

        columns_now = {row[1] for row in c.execute("PRAGMA table_info(setups)").fetchall()}
        if "position_last_candle" not in columns_now:
            c.execute("ALTER TABLE setups ADD COLUMN position_last_candle INTEGER")
            # Existing open positions were already managed by the previous loop.
            # Resume from the latest fully closed M5 candle to avoid replaying old bars.
            last_closed_m5 = (int(time.time()) // 300) * 300 - 300
            c.execute(
                """UPDATE setups
                   SET position_last_candle=?
                   WHERE entry_time IS NOT NULL AND exit_time IS NULL""",
                (last_closed_m5,)
            )

        legacy_exists = c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='setups_legacy'").fetchone()
        if legacy_exists:
            c.execute("""
                INSERT OR IGNORE INTO setups(
                    id, symbol, setup_time, direction, setup_price, setup_sl,
                    status, confirm_time, confirm_price, entry_time, entry_price,
                    position_sl, exit_time, exit_price, exit_reason, exit_r,
                    setup_max_r, setup_min_r, position_max_r, position_min_r,
                    trail_r, planned_target, planned_rr, decision_reason,
                    entry_model, pa_trigger, trail_time, trail_price, last_update
                )
                SELECT
                    id, 'BTC_USDT', setup_time, direction, setup_price, setup_sl,
                    status, confirm_time, confirm_price, entry_time, entry_price,
                    position_sl, exit_time, exit_price, exit_reason, exit_r,
                    setup_max_r, setup_min_r, position_max_r, position_min_r,
                    trail_r, planned_target, planned_rr, decision_reason,
                    entry_model, pa_trigger, trail_time, trail_price, last_update
                FROM setups_legacy
            """)
            c.execute("DROP TABLE setups_legacy")

        c.execute("CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT)")
        c.execute("""
            CREATE TABLE IF NOT EXISTS m15_signal_cursor (
                symbol TEXT PRIMARY KEY,
                candle_close_ts INTEGER NOT NULL,
                source TEXT NOT NULL,
                triggered_at INTEGER NOT NULL
            )
        """)
        # User explicitly removed SOL from the product: purge old SOL history too.
        c.execute("DELETE FROM setups WHERE symbol='SOL_USDT'")
        c.execute("CREATE INDEX IF NOT EXISTS idx_setups_symbol_time ON setups(symbol, setup_time DESC)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_setups_open ON setups(symbol, entry_time, exit_time)")
        c.commit()

def state_get(key, default=None):

    with db_conn() as c:

        row = c.execute(
            """
            SELECT value
            FROM state
            WHERE key=?
            """,
            (key,)
        ).fetchone()

        if row:
            return row[0]

    return default


def state_set(key, value):

    with db_conn() as c:

        c.execute(
            """
            INSERT OR REPLACE INTO state(
                key,
                value
            )
            VALUES(?,?)
            """,
            (
                key,
                str(value)
            )
        )

        c.commit()


# ============================================================
# MEXC
# ============================================================

# MEXC GET requests are read-only and may be retried once after a transient
# DNS/TCP/TLS timeout. Never apply this helper to order/stop POST requests.
HTTP_GET_TIMEOUT_SECONDS = 15
HTTP_GET_MAX_ATTEMPTS = 2
HTTP_GET_RETRY_DELAY_SECONDS = 0.75


def probe_mexc_https(host="api.mexc.com", port=443, timeout=4):
    """Read-only DNS/TCP/TLS probe; never sends API credentials or HTTP requests."""
    import socket
    import ssl
    from time import perf_counter

    started = perf_counter()
    try:
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        elapsed = int((perf_counter() - started) * 1000)
        errno = getattr(exc, "errno", None)
        suffix = f" errno={errno}" if isinstance(errno, int) else ""
        return f"dns=FAIL error={type(exc).__name__}{suffix} dns_ms={elapsed}"

    dns_ms = int((perf_counter() - started) * 1000)
    unique, seen = [], set()
    for family, socktype, proto, _canonname, sockaddr in addresses:
        key = (family, sockaddr)
        if key not in seen:
            seen.add(key)
            unique.append((family, socktype, proto, sockaddr))
    if not unique:
        return f"dns=FAIL error=NoAddresses dns_ms={dns_ms}"

    tcp_errors = []
    for family, socktype, proto, sockaddr in unique[:3]:
        raw = None
        try:
            raw = socket.socket(family, socktype, proto)
            raw.settimeout(timeout)
            tcp_started = perf_counter()
            raw.connect(sockaddr)
            tcp_ms = int((perf_counter() - tcp_started) * 1000)
        except OSError as exc:
            errno = getattr(exc, "errno", None)
            tcp_errors.append(
                f"{type(exc).__name__}" + (f":{errno}" if isinstance(errno, int) else "")
            )
            if raw is not None:
                raw.close()
            continue

        try:
            context = ssl.create_default_context()
            tls_started = perf_counter()
            with context.wrap_socket(raw, server_hostname=host) as secure:
                tls_ms = int((perf_counter() - tls_started) * 1000)
                version = secure.version() or "unknown"
            return (
                f"dns=OK dns_ms={dns_ms} addresses={len(unique)} "
                f"tcp=OK tcp_ms={tcp_ms} tls=OK tls_ms={tls_ms} tls_version={version}"
            )
        except (ssl.SSLError, OSError) as exc:
            errno = getattr(exc, "errno", None)
            suffix = f" errno={errno}" if isinstance(errno, int) else ""
            return (
                f"dns=OK dns_ms={dns_ms} addresses={len(unique)} "
                f"tcp=OK tcp_ms={tcp_ms} tls=FAIL "
                f"error={type(exc).__name__}{suffix}"
            )
    return f"dns=OK dns_ms={dns_ms} tcp=FAIL errors={','.join(tcp_errors[:3]) or 'unknown'}"
def http_get_json_with_retry(request, *, endpoint, timeout=HTTP_GET_TIMEOUT_SECONDS):
    for attempt in range(1, HTTP_GET_MAX_ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError:
            # An HTTP response is definitive; do not retry API rejections.
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if attempt >= HTTP_GET_MAX_ATTEMPTS:
                host = urllib.parse.urlsplit(request.full_url).hostname or "api.mexc.com"
                print(
                    f"MEXC_NETWORK_DIAGNOSTIC endpoint={endpoint} "
                    f"{probe_mexc_https(host)}",
                    flush=True,
                )
                raise
            reason = getattr(exc, "reason", None)
            reason_type = type(reason).__name__ if reason is not None else type(exc).__name__
            print(
                f"MEXC_HTTP_GET_RETRY endpoint={endpoint} "
                f"attempt={attempt + 1}/{HTTP_GET_MAX_ATTEMPTS} "
                f"reason_type={reason_type}",
                flush=True,
            )
            time.sleep(HTTP_GET_RETRY_DELAY_SECONDS)


def api_get(url):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "btc-market-engine/1.0"}
    )
    endpoint = urllib.parse.urlsplit(url).path
    return http_get_json_with_retry(
        req, endpoint=endpoint, timeout=HTTP_GET_TIMEOUT_SECONDS
    )


def parse_klines(payload):

    if isinstance(
        payload,
        dict
    ):

        data = payload.get(
            "data",
            payload
        )

    else:

        data = payload

    if not isinstance(
        data,
        dict
    ):

        return []

    times = data.get(
        "time",
        []
    )

    opens = data.get(
        "open",
        []
    )

    closes = data.get(
        "close",
        []
    )

    highs = data.get(
        "high",
        []
    )

    lows = data.get(
        "low",
        []
    )

    vols = data.get(
        "vol",
        [0] * len(times)
    )

    out = []

    count = min(
        len(times),
        len(opens),
        len(closes),
        len(highs),
        len(lows)
    )

    for i in range(count):
        try:
            out.append({
                "time": int(times[i]),
                "open": float(opens[i]),
                "close": float(closes[i]),
                "high": float(highs[i]),
                "low": float(lows[i]),
                "vol": (
                    float(vols[i])
                    if i < len(vols)
                    else 0.0
                )
            })
        except (TypeError, ValueError, KeyError, IndexError):
            continue

    return sorted(
        out,
        key=lambda x: x["time"]
    )


def get_klines(
    symbol,
    interval,
    total,
    end_ts=None
):

    total = min(
        int(total),
        30000
    )

    result = []

    end = (
        int(end_ts)
        if end_ts is not None
        else now_ts()
    )

    pages = 0

    while (
        len(result) < total
        and pages < 20
    ):

        limit = min(
            2000,
            total - len(result)
        )

        qs = urllib.parse.urlencode({
            "interval": interval,
            "limit": limit,
            "end": end
        })

        url = (
            f"{BASE_URL}/{symbol}?"
            f"{qs}"
        )

        page = parse_klines(
            api_get(url)
        )

        if not page:
            break

        result.extend(page)

        oldest = min(
            x["time"]
            for x in page
        )

        if len(page) < limit:
            break

        end = oldest - 1

        pages += 1

    unique = {
        x["time"]: x
        for x in result
    }

    return sorted(
        unique.values(),
        key=lambda x: x["time"]
    )[-total:]


def closed(rows):

    if len(rows) > 1:
        return rows[:-1]

    return []


# ============================================================
# INDICATORS
# ============================================================

def ema(
    values,
    period
):

    if not values:
        return []

    k = 2.0 / (
        period + 1
    )

    out = [
        values[0]
    ]

    for value in values[1:]:

        out.append(
            value * k
            + out[-1] * (1 - k)
        )

    return out


def atr(
    rows,
    period=14
):

    if not rows:
        return []

    tr = []

    prev = rows[0]["close"]

    for row in rows:

        tr.append(
            max(
                row["high"]
                - row["low"],

                abs(
                    row["high"]
                    - prev
                ),

                abs(
                    row["low"]
                    - prev
                )
            )
        )

        prev = row["close"]

    out = []

    for i in range(
        len(tr)
    ):

        if i < period:

            out.append(
                sum(
                    tr[:i + 1]
                )
                / (i + 1)
            )

        else:

            out.append(
                sum(
                    tr[
                        i - period + 1:
                        i + 1
                    ]
                )
                / period
            )

    return out


# ============================================================
# H1 SETUP
# ============================================================

def h1_setup(rows):

    r = closed(rows)

    if len(r) < 60:
        return None

    closes = [
        x["close"]
        for x in r
    ]

    e20 = ema(
        closes,
        20
    )

    e50 = ema(
        closes,
        50
    )

    i = len(r) - 1

    if i < 11:
        return None

    prev_close_5 = (
        r[i - 5]["close"]
    )
    prev_high_10 = max(        x["high"]
        for x in r[i - 10:i]
    )

    prev_low_10 = min(
        x["low"]
        for x in r[i - 10:i]
    )

    cur = r[i]

    if (
        prev_close_5 < e50[i - 5]
        and cur["close"]
            > prev_high_10
        and cur["close"]
            > e20[i]
        and e20[i]
            > e20[i - 1]
    ):

        return {
            "time": cur["time"],
            "direction": "LONG",
            "price": cur["close"]
        }

    if (
        prev_close_5 > e50[i - 5]
        and cur["close"]
            < prev_low_10
        and cur["close"]
            < e20[i]
        and e20[i]
            < e20[i - 1]
    ):

        return {
            "time": cur["time"],
            "direction": "SHORT",
            "price": cur["close"]
        }

    return None


def find_h1_setups(rows):

    r = closed(rows)

    if len(r) < 60:
        return []

    closes = [
        x["close"]
        for x in r
    ]

    e20 = ema(
        closes,
        20
    )

    e50 = ema(
        closes,
        50
    )

    out = []

    for i in range(
        11,
        len(r)
    ):

        cur = r[i]

        prev_close_5 = (
            r[i - 5]["close"]
        )

        prev_high_10 = max(
            x["high"]
            for x in r[i - 10:i]
        )

        prev_low_10 = min(
            x["low"]
            for x in r[i - 10:i]
        )

        direction = None

        if (
            prev_close_5 < e50[i - 5]
            and cur["close"]
                > prev_high_10
            and cur["close"]
                > e20[i]
            and e20[i]
                > e20[i - 1]
        ):

            direction = "LONG"

        elif (
            prev_close_5 > e50[i - 5]
            and cur["close"]
                < prev_low_10
            and cur["close"]
                < e20[i]
            and e20[i]
                < e20[i - 1]
        ):

            direction = "SHORT"

        if direction:

            out.append({
                "time": cur["time"],
                "direction": direction,
                "price": cur["close"]
            })

    return out


# ============================================================
# STRUCTURAL SL
# ============================================================

def structural_sl(
    rows,
    direction,
    end_time=None
):

    r = closed(rows)

    if end_time is not None:
        r = [
            x for x in r
            if x["time"] < end_time
        ]

    if len(r) < 20:
        return None

    atr_values = atr(r, 14)

    if not atr_values:
        return None

    current_atr = atr_values[-1]

    if direction == "LONG":

        for i in range(len(r) - 3, 1, -1):

            if (
                r[i]["low"] < r[i - 1]["low"]
                and r[i]["low"] < r[i - 2]["low"]
                and r[i]["low"] < r[i + 1]["low"]
                and r[i]["low"] < r[i + 2]["low"]
            ):
                return r[i]["low"] - current_atr * 0.2

        return min(x["low"] for x in r[-6:]) - current_atr * 0.2

    for i in range(len(r) - 3, 1, -1):

        if (
            r[i]["high"] > r[i - 1]["high"]
            and r[i]["high"] > r[i - 2]["high"]
            and r[i]["high"] > r[i + 1]["high"]
            and r[i]["high"] > r[i + 2]["high"]
        ):
            return r[i]["high"] + current_atr * 0.2

    return max(x["high"] for x in r[-6:]) + current_atr * 0.2


def h1_entry(h1_rows, setup):

    for row in sorted(h1_rows, key=lambda x: x["time"]):

        if row["time"] > setup["time"]:
            return {
                "time": row["time"],
                "price": row["open"]
            }

    return None


def setup_trade_plan(h1_rows, setup, entry, sl):

    if entry is None or sl is None:
        return None

    before = [
        x for x in closed(h1_rows)
        if x["time"] < setup["time"]
    ]

    if len(before) < 10:
        return None

    window = before[-10:]

    range_high = max(x["high"] for x in window)
    range_low = min(x["low"] for x in window)
    range_height = range_high - range_low

    if range_height <= 0:
        return None

    if setup["direction"] == "LONG":
        target = range_high + range_height
    else:
        target = range_low - range_height

    risk = abs(entry["price"] - sl)

    if risk <= 0:
        return None

    reward = (
        target - entry["price"]
        if setup["direction"] == "LONG"
        else entry["price"] - target
    )

    return {
        "target": target,
        "rr": reward / risk
    }


# ============================================================
# M15 DIAGNOSTICS
# ============================================================


# ============================================================

def m15_diagnostics(
    m15_rows,
    setup
):

    r = closed(m15_rows)

    after = [
        x
        for x in r
        if x["time"] > setup["time"]
    ]

    candidates = after[
        :M15_CONFIRM_CANDLES
    ]

    closes = [
        x["close"]
        for x in r
    ]

    e20 = ema(
        closes,
        20
    )

    by_time = {
        x["time"]: i
        for i, x in enumerate(r)
    }

    out = []

    for n, c in enumerate(
        candidates,
        1
    ):

        i = by_time.get(
            c["time"]
        )

        if i is None or i < 5:

            out.append({
                "n": n,
                "time": c["time"],
                "sweep": False,
                "ema": False,
                "breakout": False,
                "candle": False,
                "confirm": False,
                "open": c.get("open"),
                "close": c.get("close"),
                "high": c.get("high"),
                "low": c.get("low"),
                "ema20": None
            })

            continue

        high5 = max(
            x["high"]
            for x in r[i - 5:i]
        )

        low5 = min(
            x["low"]
            for x in r[i - 5:i]
        )

        if setup["direction"] == "LONG":

            sweep = (
                c["low"]
                <= e20[i]
            )

            ema_ok = (
                c["close"]
                > e20[i]
            )

            breakout = (
                c["close"]
                > high5
            )

            candle = (
                c["close"]
                > c["open"]
            )

        else:

            sweep = (
                c["high"]
                >= e20[i]
            )

            ema_ok = (
                c["close"]
                < e20[i]
            )

            breakout = (
                c["close"]
                < low5
            )

            candle = (
                c["close"]
                < c["open"]
            )

        out.append({
            "n": n,
            "time": c["time"],
            "sweep": bool(sweep),
            "ema": bool(ema_ok),
            "breakout": bool(breakout),
            "candle": bool(candle),
            "confirm": bool(
                ema_ok
                and candle
                and (
                    sweep
                    or breakout
                )
            ),
            "open": c["open"],
            "close": c["close"],
            "high": c["high"],
            "low": c["low"],
            "ema20": e20[i]
        })

    return out


def confirm_m15(
    m15_rows,
    setup
):

    diagnostics = m15_diagnostics(
        m15_rows,
        setup
    )

    for row in diagnostics:

        if row["confirm"]:

            return {
                "time": row["time"],
                "price": row["close"]
            }

    return None


# ============================================================
# M5 DIAGNOSTICS
# ============================================================

def m5_diagnostics(
    m5_rows,
    setup,
    confirmation
):

    r = closed(m5_rows)

    after = [
        x
        for x in r
        if x["time"]
        > confirmation["time"]
    ]

    candidates = after[
        :M5_ENTRY_CANDLES
    ]

    closes = [
        x["close"]
        for x in r
    ]

    e20 = ema(
        closes,
        20
    )

    by_time = {
        x["time"]: i
        for i, x in enumerate(r)
    }

    out = []

    for n, c in enumerate(
        candidates,
        1
    ):

        i = by_time.get(
            c["time"]
        )

        if i is None or i < 3:

            out.append({
                "n": n,
                "time": c["time"],
                "breakout": False,
                "ema": False,
                "candle": False,
                "entry": False
            })

            continue

        high3 = max(
            x["high"]
            for x in r[i - 3:i]
        )

        low3 = min(
            x["low"]
            for x in r[i - 3:i]
        )

        if setup["direction"] == "LONG":

            breakout = (
                c["close"]
                > high3
            )

            ema_ok = (
                c["close"]
                > e20[i]
            )

            candle = (
                c["close"]
                > c["open"]
            )

        else:

            breakout = (
                c["close"]
                < low3
            )

            ema_ok = (
                c["close"]
                < e20[i]
            )

            candle = (
                c["close"]
                < c["open"]
            )

        out.append({
            "n": n,
            "time": c["time"],
            "breakout": bool(breakout),
            "ema": bool(ema_ok),
            "candle": bool(candle),
            "entry": bool(
                breakout
                and ema_ok
                and candle
                and i + 1 < len(r)
            ),
            "open": c["open"],
            "close": c["close"],
            "high": c["high"],
            "low": c["low"],
            "ema20": e20[i]
        })

    return out


def find_m5_entry(
    m5_rows,
    setup,
    confirmation
):

    r = closed(m5_rows)

    after = [
        x
        for x in r
        if x["time"]
        > confirmation["time"]
    ]

    candidates = after[
        :M5_ENTRY_CANDLES
    ]

    closes = [
        x["close"]
        for x in r
    ]
    e20 = ema(
        closes,        20
    )

    by_time = {
        x["time"]: i
        for i, x in enumerate(r)
    }

    for c in candidates:

        i = by_time[
            c["time"]
        ]

        if i < 3:
            continue

        high3 = max(
            x["high"]
            for x in r[i - 3:i]
        )

        low3 = min(
            x["low"]
            for x in r[i - 3:i]
        )

        if setup["direction"] == "LONG":

            ok = (
                c["close"]
                > e20[i]
                and c["close"]
                > c["open"]
            )

        else:

            ok = (
                c["close"]
                < e20[i]
                and c["close"]
                < c["open"]
            )

        if (
            ok
            and i + 1 < len(r)
        ):

            return {
                "signal_time": c["time"],
                "time": r[i + 1]["time"],
                "price": r[i + 1]["open"]
            }

    return None


# ============================================================
# R CALCULATIONS
# ============================================================

def r_value(
    direction,
    entry,
    sl,
    price
):

    risk = abs(
        entry - sl
    )

    if risk <= 0:
        return 0.0

    if direction == "LONG":

        return (
            price - entry
        ) / risk

    return (
        entry - price
    ) / risk


def excursion(
    rows,
    start_time,
    direction,
    entry,
    sl
):

    if abs(
        entry - sl
    ) <= 0:

        return None, None

    values = []

    for row in rows:

        if row["time"] < start_time:
            continue

        values.append(
            r_value(
                direction,
                entry,
                sl,
                row["high"]
            )
        )

        values.append(
            r_value(
                direction,
                entry,
                sl,
                row["low"]
            )
        )

    if not values:
        return None, None

    return (
        max(values),
        min(values)
    )


# ============================================================
# POSITION SIMULATION
# ============================================================

def confirmed_m1_swings(m1_rows):
    """Return swing points with the candle time at which each swing became confirmable."""
    rows = closed(m1_rows)
    lows = []
    highs = []
    left = M1_SWING_LEFT
    right = M1_SWING_RIGHT

    for i in range(left, len(rows) - right):
        candle = rows[i]
        neighbours = rows[i-left:i] + rows[i+1:i+right+1]
        confirmed_at = rows[i + right]["time"]

        if all(candle["low"] < x["low"] for x in neighbours):
            lows.append({"confirmed_at": confirmed_at, "price": candle["low"]})
        if all(candle["high"] > x["high"] for x in neighbours):
            highs.append({"confirmed_at": confirmed_at, "price": candle["high"]})

    return lows, highs


def simulate_position(
    m1_rows,
    m15_rows,
    setup,
    entry,
    initial_sl
):
    """Historical simulation using confirmed M1 swing trailing from +0.5R."""
    sl = initial_sl
    if sl is None:
        return None

    entry_price = float(entry["price"])
    original_sl = float(sl)
    if abs(entry_price - original_sl) <= 0:
        return None

    direction = setup["direction"]
    swings_low, swings_high = confirmed_m1_swings(m1_rows)

    max_r = 0.0
    min_r = 0.0
    trail_r = None
    trail_time = None
    trail_price = None
    last_candle = None
    exit_time = None
    exit_price = None
    reason = None

    for candle in closed(m1_rows):
        if candle["time"] < entry["time"]:
            continue
        last_candle = candle["time"]

        hi_r = r_value(direction, entry_price, original_sl, candle["high"])
        lo_r = r_value(direction, entry_price, original_sl, candle["low"])
        max_r = max(max_r, hi_r, lo_r)
        min_r = min(min_r, hi_r, lo_r)

        # Test the stop that was active before this candle.
        if direction == "LONG" and candle["low"] <= sl:
            exit_time, exit_price, reason = candle["time"], sl, "SL"
            break
        if direction == "SHORT" and candle["high"] >= sl:
            exit_time, exit_price, reason = candle["time"], sl, "SL"
            break

        # At +0.5R, protect -0.5R; never loosen a tighter stop.
        risk = abs(entry_price - original_sl)
        if max_r >= SL_PROTECT_ACTIVATION_R:
            protected_sl = entry_price + SL_PROTECT_LOCK_R * risk if direction == "LONG" else entry_price - SL_PROTECT_LOCK_R * risk
            if direction == "LONG" and protected_sl > sl:
                sl = protected_sl
                trail_time, trail_price = candle["time"], sl
            elif direction == "SHORT" and protected_sl < sl:
                sl = protected_sl
                trail_time, trail_price = candle["time"], sl

        # M1 swing trailing activates only after +0.7R.
        if max_r >= TRAIL_ACTIVATION_R:
            if direction == "LONG":
                valid = [
                    x for x in swings_low
                    if x["confirmed_at"] < candle["time"]
                    and x["price"] < candle["close"]
                ]
                if valid:
                    candidate = valid[-1]["price"]
                    if candidate > sl:
                        sl = candidate
                        trail_time = candle["time"]
                        trail_price = candidate
            else:
                valid = [
                    x for x in swings_high
                    if x["confirmed_at"] < candle["time"]
                    and x["price"] > candle["close"]
                ]
                if valid:
                    candidate = valid[-1]["price"]
                    if candidate < sl:
                        sl = candidate
                        trail_time = candle["time"]
                        trail_price = candidate

        trail_r = r_value(direction, entry_price, original_sl, candle["close"])

    if exit_time is None:
        rows = closed(m1_rows)
        if rows:
            trail_r = r_value(direction, entry_price, original_sl, rows[-1]["close"])
    else:
        trail_r = r_value(direction, entry_price, original_sl, exit_price)

    return {
        "sl": sl,
        "exit_time": exit_time,
        "exit_price": exit_price,
        "reason": reason,
        "exit_r": (
            r_value(direction, entry_price, original_sl, exit_price)
            if exit_price is not None else None
        ),
        "max_r": max_r,
        "min_r": min_r,
        "trail_r": trail_r,
        "trail_time": trail_time,
        "trail_price": trail_price,
        "last_candle": last_candle
    }

# DATABASE SETUP OPERATIONS
# ============================================================

def upsert_setup(s):

    with db_conn() as c:

        c.execute(
            """
            INSERT INTO setups(
                symbol,
                setup_time,
                direction,
                setup_price,
                status,
                last_update
            )
            VALUES(?,?,?,?,?,?)

            ON CONFLICT(symbol, setup_time)
            DO UPDATE SET
                direction=excluded.direction,
                setup_price=excluded.setup_price
            """,
            (
                s["symbol"],
                s["signal_time"],
                s["direction"],
                s["price"],
                "NIEPOTWIERDZONY",
                now_ts()
            )
        )

        c.commit()


def update_setup(setup_time, symbol=None, **fields):
    if not fields:
        return
    fields["last_update"] = now_ts()
    keys = list(fields.keys())
    where = "setup_time=?"
    values = [fields[k] for k in keys]
    if symbol is not None:
        where = "symbol=? AND setup_time=?"
        values.extend([symbol, setup_time])
    else:
        values.append(setup_time)
    sql = "UPDATE setups SET " + ", ".join(f"{k}=?" for k in keys) + " WHERE " + where
    with db_conn() as c:
        c.execute(sql, values)
        c.commit()


def get_setups(
    limit=200,
    since_ts=None
):

    with db_conn() as c:
        if since_ts is not None:
            return c.execute(
                """
                SELECT *
                FROM setups
                WHERE setup_time >= ?
                ORDER BY setup_time DESC, id DESC
                LIMIT ?
                """,
                (int(since_ts), int(limit))
            ).fetchall()

        return c.execute(
            """
            SELECT *
            FROM setups
            ORDER BY setup_time DESC, id DESC
            LIMIT ?
            """,
            (int(limit),)
        ).fetchall()


# ============================================================
# HISTORY
# ============================================================

def rebuild_history():
    try:
        for symbol in SYMBOLS:
            h4 = get_klines(symbol, "Hour4", H4_HISTORY)
            h1 = get_klines(symbol, "Min60", H1_HISTORY)
            d1 = get_klines(symbol, "Day1", D1_HISTORY)
            m15 = get_klines(symbol, "Min15", M15_HISTORY)
            m1 = get_klines(symbol, "Min1", M1_HISTORY)
            found = find_historical_setups(h4, h1, m15, d1)
            active_until = None

            for setup in found:
                setup["symbol"] = symbol
                entry = build_entry(setup, m15)
                if entry is None:
                    continue
                if active_until is not None and entry["time"] <= active_until:
                    continue
                sl = choose_structural_sl(h1, m15, setup, symbol=symbol)
                if sl is None or not passes_minimum_stop_distance(symbol, entry["price"], sl):
                    continue
                plan = planned_trade(h1, m15, setup, entry["price"], sl)
                if plan is None or plan["rr"] < MIN_SETUP_RR:
                    continue

                upsert_setup(setup)
                fields = {
                    "status": "OTWARTA", "setup_sl": sl,
                    "entry_time": entry["time"], "entry_price": entry["price"],
                    "position_sl": sl, "exit_time": None, "exit_price": None,
                    "exit_reason": None, "exit_r": None,
                    "position_max_r": None, "position_min_r": None, "trail_r": None,
                    "trail_time": None, "trail_price": None,
                    "planned_target": plan["target"], "planned_rr": plan["rr"],
                    "entry_model": setup["model"],
                    "pa_trigger": ",".join(setup.get("pa", [])),
                    "decision_reason": None
                }

                # Simulate only when the fetched M1 history covers this entry.
                sim = (
                    simulate_position(m1, m15, setup, entry, sl)
                    if m1 and m1[0]["time"] <= entry["time"]
                    else None
                )
                # Do not leave an apparently open historical trade when the
                # fetched M1 window does not cover its entry.
                if sim is None:
                    continue
                if sim:
                    fields.update(
                        status="ZAMKNIETA" if sim["exit_time"] else "OTWARTA",
                        exit_time=sim["exit_time"], exit_price=sim["exit_price"],
                        exit_reason=sim["reason"], exit_r=sim["exit_r"],
                        position_max_r=sim["max_r"], position_min_r=sim["min_r"],
                        trail_r=sim["trail_r"],
                        position_sl=sim["sl"],
                        trail_time=sim["trail_time"],
                        trail_price=sim["trail_price"],
                        position_last_candle=sim["last_candle"]
                    )
                    if sim["exit_time"]:
                        active_until = sim["exit_time"]
                    else:
                        # One open position per instrument: once a historical
                        # simulation is still open, ignore every later setup
                        # for this symbol during this rebuild.
                        active_until = now_ts()
                update_setup(setup["signal_time"], symbol=symbol, **fields)

        state_set("history_rebuilt", now_ts())
        state_set("latest_error", "")
    except Exception as e:
        state_set("latest_error", repr(e))


# ============================================================
# LIVE POSITION MANAGEMENT
# ============================================================

def manage_open_positions(symbol, m1, m15, live_executor=None):
    """Manage PAPER rows locally; in LIVE mode MEXC positions are authoritative."""
    if live_executor is None:
        with db_conn() as conn:
            open_rows = conn.execute(
                """SELECT * FROM setups
                   WHERE symbol=? AND entry_time IS NOT NULL AND exit_time IS NULL
                   ORDER BY entry_time""",
                (symbol,)
            ).fetchall()
    else:
        exchange_positions = live_executor.sync_positions()
        # None means the exchange snapshot failed. Never manage, close, or open
        # from stale local state when MEXC could not be queried.
        if exchange_positions is None:
            return
        exchange_position_ids = {
            str(position.get("positionId"))
            for position in exchange_positions
            if position.get("positionId") is not None
        }
        live_trades = [
            trade for trade in live_executor.open_trades()
            if trade.get("position_id") is not None
            and str(trade.get("position_id")) in exchange_position_ids
        ]
        confirmed_setup_times = {
            int(trade["setup_time"]) for trade in live_trades
        }

        # In LIVE mode the website may contain historical PAPER simulations
        # restored by an earlier revision. They are not exchange positions.
        # Demote any such row unless its setup is linked to a position currently
        # returned by MEXC. A failed/empty API snapshot returns above and cannot
        # clear local records.
        with db_conn() as conn:
            stale_rows = conn.execute(
                """SELECT setup_time FROM setups
                   WHERE symbol=? AND entry_time IS NOT NULL AND exit_time IS NULL""",
                (symbol,)
            ).fetchall()
        for stale in stale_rows:
            stale_setup_time = int(stale["setup_time"])
            if stale_setup_time not in confirmed_setup_times:
                update_setup(
                    stale_setup_time, symbol=symbol,
                    status="NIEPOTWIERDZONY",
                    entry_time=None, entry_price=None, position_sl=None,
                    position_max_r=None, position_min_r=None, trail_r=None,
                    trail_time=None, trail_price=None, position_last_candle=None,
                )
                live_executor._log(
                    "DASHBOARD_STALE_ROW_CLEARED",
                    symbol=symbol, setup_time=stale_setup_time,
                    reason="NO_MATCHING_MEXC_OPEN_POSITION",
                )

        open_rows = []
        for trade in live_trades:
            with db_conn() as conn:
                setup_row = conn.execute(
                    "SELECT * FROM setups WHERE symbol=? AND setup_time=? LIMIT 1",
                    (symbol, int(trade["setup_time"]))
                ).fetchone()
            if setup_row is None:
                # An exchange-authoritative position may have no corresponding
                # strategy/history row. For adopted manual positions, the confirmed
                # MEXC exchange SL is persisted as initial_sl and is safe to display.
                live_executor._log(
                    "LIVE_MANAGEMENT_CONTEXT_MISSING",
                    symbol=symbol, setup_time=trade["setup_time"],
                    position_id=trade.get("position_id"),
                    action="CREATE_EXCHANGE_PROJECTION",
                )
                upsert_setup({
                    "symbol": symbol,
                    "signal_time": int(trade["setup_time"]),
                    "direction": trade["direction"],
                    "price": float(trade.get("entry_price") or trade.get("setup_price") or 0),
                })
                update_setup(
                    int(trade["setup_time"]), symbol=symbol,
                    status="OTWARTA",
                    entry_time=trade.get("entry_time"),
                    entry_price=trade.get("entry_price"),
                    setup_sl=trade.get("initial_sl"),
                    position_sl=trade.get("current_sl"),
                    exit_time=None, exit_price=None, exit_reason=None,
                    decision_reason=(
                        "Pozycja adoptowana z MEXC; początkowy SL pochodzi z aktywnego "
                        "zlecenia SL na giełdzie"
                    ),
                )
                with db_conn() as conn:
                    setup_row = conn.execute(
                        "SELECT * FROM setups WHERE symbol=? AND setup_time=? LIMIT 1",
                        (symbol, int(trade["setup_time"]))
                    ).fetchone()
                if setup_row is None:
                    continue

            # Exchange execution ledger overrides stale website values, including
            # rows previously marked closed by the PAPER/history simulator.
            row = dict(setup_row)
            row["entry_price"] = trade.get("entry_price") or row["entry_price"]
            row["entry_time"] = trade.get("entry_time") or row["entry_time"]
            row["setup_sl"] = trade.get("initial_sl") or row["setup_sl"]
            row["position_sl"] = trade.get("current_sl") or row["position_sl"]
            row["position_max_r"] = trade.get("max_r", row["position_max_r"])
            row["position_min_r"] = trade.get("min_r", row["position_min_r"])
            row["trail_r"] = trade.get("trail_r", row["trail_r"])
            row["position_last_candle"] = trade.get("last_m1_candle")
            row["_live_status"] = trade.get("status")
            # R is anchored to MEXC's confirmed average fill, never the
            # signal candle or the next candle's indicative open.
            actual_entry = float(row["entry_price"] or 0)
            original_sl = row["setup_sl"]
            target = row["planned_target"]
            if actual_entry > 0 and original_sl is not None and target is not None:
                risk_distance = abs(actual_entry - float(original_sl))
                reward_distance = (
                    float(target) - actual_entry if row["direction"] == "LONG"
                    else actual_entry - float(target)
                )
                if risk_distance > 0 and reward_distance > 0:
                    row["planned_rr"] = reward_distance / risk_distance
                    update_setup(
                        int(row["setup_time"]), symbol=symbol,
                        planned_rr=row["planned_rr"],
                    )
            # A local simulated exit is not an exchange fill. Re-open the website
            # projection while MEXC still reports this position as active.
            row["exit_time"] = None
            row["exit_price"] = None
            row["exit_reason"] = None
            open_rows.append(row)

    closed_m1 = closed(m1)
    swings_low, swings_high = confirmed_m1_swings(m1)

    for row in open_rows:
        direction = row["direction"]
        entry = row["entry_price"]
        current_sl = row["position_sl"]
        original_sl = row["setup_sl"]
        if entry is None or current_sl is None:
            continue
        if live_executor is not None and (
            row.get("_live_status") != "OPEN" or original_sl is None
        ):
            # Show the actual exchange position and its actual stop, but never
            # calculate R or modify the stop while protection/context is uncertain.
            update_setup(
                row["setup_time"], symbol=symbol,
                status="OTWARTA", entry_time=row.get("entry_time"),
                entry_price=entry, position_sl=current_sl,
                exit_time=None, exit_price=None, exit_reason=None,
            )
            live_executor._log(
                "LIVE_TRAILING_HELD",
                symbol=symbol, setup_time=row["setup_time"],
                position_id="linked" if row.get("_live_status") else "unknown",
                reason="EXCHANGE_PROTECTION_OR_INITIAL_SL_CONTEXT_NOT_CONFIRMED",
            )
            continue
        if original_sl is None:
            continue

        max_r = row["position_max_r"] if row["position_max_r"] is not None else 0.0
        min_r = row["position_min_r"] if row["position_min_r"] is not None else 0.0
        trail_r = row["trail_r"]
        exit_time = None
        exit_price = None
        reason = None
        last_candle = row["position_last_candle"]
        processed_candle = last_candle
        stop_changed = False
        stop_change_time = None

        for candle in closed_m1:
            candle_time = candle["time"]
            if candle_time < row["entry_time"] or (
                last_candle is not None and candle_time <= last_candle
            ):
                continue

            hi_r = r_value(direction, entry, original_sl, candle["high"])
            lo_r = r_value(direction, entry, original_sl, candle["low"])
            max_r = max(max_r, hi_r, lo_r)
            min_r = min(min_r, lo_r, hi_r)
            processed_candle = candle_time

            # Only PAPER mode simulates a stop fill from local candle data.
            # LIVE exits are determined exclusively by MEXC's position snapshot.
            if live_executor is None:
                if direction == "LONG" and candle["low"] <= current_sl:
                    exit_time, exit_price, reason = candle_time, current_sl, "SL"
                    break
                if direction == "SHORT" and candle["high"] >= current_sl:
                    exit_time, exit_price, reason = candle_time, current_sl, "SL"
                    break

            risk = abs(entry - original_sl)
            if max_r >= SL_PROTECT_ACTIVATION_R:
                protected_sl = (
                    entry + SL_PROTECT_LOCK_R * risk
                    if direction == "LONG"
                    else entry - SL_PROTECT_LOCK_R * risk
                )
                tighter = (
                    protected_sl > current_sl if direction == "LONG"
                    else protected_sl < current_sl
                )
                if tighter:
                    current_sl = protected_sl
                    stop_changed = True
                    stop_change_time = candle_time

            if max_r >= TRAIL_ACTIVATION_R:
                if direction == "LONG":
                    valid = [
                        x for x in swings_low
                        if x["confirmed_at"] < candle_time
                        and x["price"] < candle["close"]
                    ]
                    if valid and valid[-1]["price"] > current_sl:
                        current_sl = valid[-1]["price"]
                        stop_changed = True
                        stop_change_time = candle_time
                else:
                    valid = [
                        x for x in swings_high
                        if x["confirmed_at"] < candle_time
                        and x["price"] > candle["close"]
                    ]
                    if valid and valid[-1]["price"] < current_sl:
                        current_sl = valid[-1]["price"]
                        stop_changed = True
                        stop_change_time = candle_time

            trail_r = r_value(direction, entry, original_sl, candle["close"])

        if live_executor is not None:
            # Re-evaluate protection from persisted max-R on every poll. This
            # retries a failed MEXC SL update even when no new M1 candle arrives.
            risk = abs(entry - original_sl)
            if max_r >= SL_PROTECT_ACTIVATION_R:
                protected_sl = (
                    entry + SL_PROTECT_LOCK_R * risk
                    if direction == "LONG"
                    else entry - SL_PROTECT_LOCK_R * risk
                )
                tighter = (
                    protected_sl > current_sl if direction == "LONG"
                    else protected_sl < current_sl
                )
                if tighter:
                    current_sl = protected_sl
                    stop_changed = True
                    stop_change_time = processed_candle

            if max_r >= TRAIL_ACTIVATION_R and closed_m1:
                latest_candle = closed_m1[-1]
                if direction == "LONG":
                    valid = [
                        x for x in swings_low
                        if x["confirmed_at"] < latest_candle["time"]
                        and x["price"] < latest_candle["close"]
                    ]
                    if valid and valid[-1]["price"] > current_sl:
                        current_sl = valid[-1]["price"]
                        stop_changed = True
                        stop_change_time = latest_candle["time"]
                else:
                    valid = [
                        x for x in swings_high
                        if x["confirmed_at"] < latest_candle["time"]
                        and x["price"] > latest_candle["close"]
                    ]
                    if valid and valid[-1]["price"] < current_sl:
                        current_sl = valid[-1]["price"]
                        stop_changed = True
                        stop_change_time = latest_candle["time"]

            # Persist metrics in the exchange ledger first. Keep its current_sl
            # unchanged until MEXC confirms the stop modification.
            live_executor.update_metrics(
                int(row["setup_time"]),
                max_r=max_r, min_r=min_r, trail_r=trail_r,
                last_m1_candle=processed_candle,
            )
            confirmed_sl = float(row["position_sl"])
            if stop_changed and current_sl != confirmed_sl:
                live_executor._log(
                    "SL_PROTECTION_CHECK",
                    symbol=symbol, setup_time=row["setup_time"],
                    entry=entry, initial_sl=original_sl,
                    max_r=round(max_r, 5),
                    activation_r=SL_PROTECT_ACTIVATION_R,
                    trailing_activation_r=TRAIL_ACTIVATION_R,
                    exchange_sl=confirmed_sl, candidate_sl=current_sl,
                )
                try:
                    if live_executor.update_stop(
                        int(row["setup_time"]), direction, current_sl
                    ):
                        confirmed_sl = current_sl
                        live_executor._log(
                            "SL_PROTECTION_CONFIRMED",
                            symbol=symbol, setup_time=row["setup_time"],
                            sl=confirmed_sl, max_r=round(max_r, 5),
                            candle_time=stop_change_time,
                        )
                except Exception as live_exc:
                    live_executor._log(
                        "SL_PROTECTION_FAILED",
                        symbol=symbol, setup_time=row["setup_time"],
                        candidate_sl=current_sl,
                        error=type(live_exc).__name__,
                        detail=str(live_exc)[:160],
                    )
            update_setup(
                row["setup_time"], symbol=symbol,
                status="OTWARTA", exit_time=None, exit_price=None,
                exit_reason=None, exit_r=None,
                position_max_r=max_r, position_min_r=min_r,
                trail_r=trail_r, position_sl=confirmed_sl,
                position_last_candle=processed_candle,
                trail_time=stop_change_time if stop_changed else row["trail_time"],
                trail_price=confirmed_sl if stop_changed and confirmed_sl == current_sl else row["trail_price"],
            )
            continue

        fields = {
            "position_max_r": max_r,
            "position_min_r": min_r,
            "trail_r": trail_r,
            "position_sl": current_sl,
            "position_last_candle": processed_candle
        }
        if exit_time is not None:
            fields.update(
                exit_time=exit_time,
                exit_price=exit_price,
                exit_reason=reason,
                exit_r=r_value(direction, entry, original_sl, exit_price),
                trail_r=r_value(direction, entry, original_sl, exit_price)
            )
        update_setup(row["setup_time"], symbol=symbol, **fields)

def _live_refresh_impl(trigger_symbol=None, trigger_source=None, candle_close_ts=None):
    errors = []
    claimed_trigger = False
    trigger_analysis_failed = False
    trigger_analysis_completed = False

    for symbol in SYMBOLS:
        try:
            h4 = get_klines(symbol, "Hour4", H4_HISTORY)
            h1 = get_klines(symbol, "Min60", H1_HISTORY)
            d1 = get_klines(symbol, "Day1", D1_HISTORY)
            m15 = get_klines(symbol, "Min15", 500)
            m1 = get_klines(symbol, "Min1", 2000)

            # The normal M1 window is ~33 hours. If an exchange position is
            # older than that and its stored max-R is still below +0.5R, the
            # original activation move may have fallen outside the fetched
            # window. Recover M1 candles from the actual exchange entry once,
            # replay them through the unchanged protection/trailing rules.
            live_executor = LIVE_EXECUTORS.get(symbol)
            if live_executor is not None and m1:
                oldest_m1 = int(m1[0]["time"])
                for trade in live_executor.open_trades():
                    entry_ts = int(trade.get("entry_time") or 0)
                    position_id = str(trade.get("position_id") or "")
                    backfill_key = (symbol, position_id or str(trade.get("setup_time")))
                    max_r_seen = float(trade.get("max_r") or 0.0)
                    if (
                        trade.get("status") == "OPEN"
                        and entry_ts > 0
                        and entry_ts < oldest_m1
                        and max_r_seen < SL_PROTECT_ACTIVATION_R
                        and backfill_key not in M1_TRAIL_BACKFILL_DONE
                    ):
                        required = min(
                            M1_HISTORY,
                            max(2000, ((now_ts() - entry_ts) // 60) + 5),
                        )
                        recovered_m1 = get_klines(symbol, "Min1", required)
                        if recovered_m1 and int(recovered_m1[0]["time"]) <= entry_ts:
                            live_executor.rewind_trailing_history(int(trade["setup_time"]))
                            m1 = recovered_m1
                            M1_TRAIL_BACKFILL_DONE.add(backfill_key)
                            live_executor._log(
                                "TRAIL_M1_HISTORY_RECOVERED",
                                symbol=symbol, position_id=position_id,
                                entry_time=entry_ts, candles=len(m1),
                                first_candle=m1[0]["time"], last_candle=m1[-1]["time"],
                                previous_max_r=round(max_r_seen, 5),
                            )
                        else:
                            M1_TRAIL_BACKFILL_DONE.add(backfill_key)
                            live_executor._log(
                                "TRAIL_M1_HISTORY_INCOMPLETE",
                                symbol=symbol, position_id=position_id,
                                entry_time=entry_ts,
                                first_available=(recovered_m1[0]["time"] if recovered_m1 else "none"),
                                candles=len(recovered_m1 or []),
                                max_supported_candles=M1_HISTORY,
                            )
                        break

            if not h4 or not h1 or not m15 or not m1:
                if trigger_symbol == symbol and candle_close_ts is not None:
                    trigger_analysis_failed = True
                print(
                    f"LIVE_ANALYSIS symbol={symbol} result=SKIP "
                    f"reason=MARKET_DATA_MISSING h4={len(h4 or [])} "
                    f"h1={len(h1 or [])} m15={len(m15 or [])} m1={len(m1 or [])}",
                    flush=True,
                )
                continue
            signal_triggered = (
                trigger_symbol == symbol
                and candle_close_ts is not None
                and int(m15[-1].get("time", 0)) >= int(candle_close_ts)
            )
            if trigger_symbol == symbol and candle_close_ts is not None and not signal_triggered:
                print(
                    f"M15_SIGNAL_DEFERRED symbol={symbol} source={trigger_source} "
                    f"candle_close_ts={int(candle_close_ts)} "
                    f"latest_rest_candle_ts={m15[-1].get('time')} "
                    "reason=REST_CANDLE_NOT_VISIBLE",
                    flush=True,
                )
            elif signal_triggered:
                with db_conn() as cursor_conn:
                    last_claimed = last_claimed_m15_close(cursor_conn, symbol)
                if int(candle_close_ts) <= last_claimed:
                    signal_triggered = False
                    print(
                        f"M15_CANDLE_CLOSED status=DUPLICATE symbol={symbol} "
                        f"source={trigger_source} candle_close_ts={int(candle_close_ts)}",
                        flush=True,
                    )
                else:
                    trigger_analysis_completed = True
                    delay_ms = max(0, int((time.time() - int(candle_close_ts)) * 1000))
                    print(
                        f"M15_CANDLE_CLOSED status=PROCESSING symbol={symbol} source={trigger_source} "
                        f"candle_close_ts={int(candle_close_ts)} delay_ms={delay_ms}",
                        flush=True,
                    )
                    print(
                        f"LIVE_ANALYSIS symbol={symbol} event=START "
                        f"source={trigger_source} candle_close_ts={int(candle_close_ts)} "
                        f"m15_last={m15[-1].get('time')} price={m15[-1].get('close')}",
                        flush=True,
                    )

            with db_conn() as conn:
                active = conn.execute(
                    """SELECT * FROM setups
                       WHERE symbol=? AND entry_time IS NOT NULL AND exit_time IS NULL
                       ORDER BY entry_time DESC LIMIT 1""",
                    (symbol,)
                ).fetchone()

            # The startup history rebuild may have restored a current PAPER setup
            # before live_refresh(). Mirror it only while its selected M15 entry
            # candle is current; old historical entries are never replayed.
            if active and symbol in LIVE_EXECUTORS:
                live_executor = LIVE_EXECUTORS[symbol]
                active_entry_time = int(active["entry_time"] or 0)
                if active_entry_time == (now_ts() // 900) * 900:
                    active_sl = active["setup_sl"]
                    active_rr = active["planned_rr"]
                    if active_sl is not None and active_rr is not None:
                        try:
                            live_executor.maybe_open(
                                {
                                    "symbol": symbol,
                                    "signal_time": int(active["setup_time"]),
                                    "direction": active["direction"],
                                },
                                {
                                    "time": active_entry_time,
                                    "price": float(active["entry_price"]),
                                },
                                float(active_sl), float(active_rr),
                                float(m15[-1]["close"]), now_ts(),
                                planned_target=active["planned_target"]
                            )
                        except Exception as live_exc:
                            print(
                                "MEXC_LIVE ENTRY_HOOK_ERROR "
                                f"error={type(live_exc).__name__} "
                                f"detail={str(live_exc)[:180]}",
                                flush=True,
                            )

            # In LIVE mode, PAPER history must never suppress fresh signal detection.
            # The LIVE adapter independently enforces one exchange position per symbol.
            if signal_triggered and (not active or symbol in LIVE_EXECUTORS):
                decision_ts = int(candle_close_ts)
                setup = find_latest_setup(h4, h1, m15, d1, as_of_ts=decision_ts)
                if not setup:
                    print(
                        f"LIVE_ANALYSIS symbol={symbol} result=NO_SETUP",
                        flush=True,
                    )
                if setup:
                    print(
                        f"LIVE_ANALYSIS symbol={symbol} result=SETUP_FOUND "
                        f"direction={setup.get('direction')} "
                        f"signal_time={setup.get('signal_time')} model={setup.get('model')}",
                        flush=True,
                    )
                    setup["symbol"] = symbol
                    with db_conn() as conn:
                        duplicate = conn.execute(
                            "SELECT 1 FROM setups WHERE symbol=? AND setup_time=? LIMIT 1",
                            (symbol, setup["signal_time"])
                        ).fetchone()

                    entry = build_entry(setup, m15)
                    if not entry:
                        print(
                            f"LIVE_ANALYSIS symbol={symbol} result=REJECT "
                            f"reason=BUILD_ENTRY_NONE signal_time={setup.get('signal_time')}",
                            flush=True,
                        )
                    if entry:
                        print(
                            f"LIVE_ANALYSIS symbol={symbol} event=ENTRY_BUILT "
                            f"direction={setup.get('direction')} entry={entry.get('price')} "
                            f"entry_time={entry.get('time')}",
                            flush=True,
                        )
                        sl = choose_structural_sl(h1, m15, setup, symbol=symbol)
                        # LIVE validates the per-symbol minimum stop distance against
                        # the executable MEXC quote inside maybe_open(), not this
                        # indicative next-candle open. PAPER keeps its candle-open check.
                        stop_ok = sl is not None and (
                            symbol in LIVE_EXECUTORS
                            or passes_minimum_stop_distance(symbol, entry["price"], sl)
                        )
                        if stop_ok:
                            plan = planned_trade(h1, m15, setup, entry["price"], sl)
                        else:
                            plan = None
                            print(
                                f"LIVE_ANALYSIS symbol={symbol} result=REJECT "
                                f"reason=STOP_DISTANCE_OR_SL_INVALID sl={sl} entry={entry['price']}",
                                flush=True,
                            )
                        # PAPER/history uses its candle-open RR. LIVE rechecks
                        # RR against the executable MEXC market quote inside maybe_open().
                        live_rr_check = symbol in LIVE_EXECUTORS
                        if plan is not None and plan["rr"] < MIN_SETUP_RR and not live_rr_check:
                            print(
                                f"LIVE_ANALYSIS symbol={symbol} result=REJECT "
                                f"reason=RR_BELOW_MIN rr={plan['rr']} min_rr={MIN_SETUP_RR}",
                                flush=True,
                            )
                        if plan is not None and (plan["rr"] >= MIN_SETUP_RR or live_rr_check):
                            print(
                                f"LIVE_ANALYSIS symbol={symbol} event=PLAN_READY "
                                f"rr_reference={plan['rr']} sl={sl} target={plan['target']} "
                                f"rr_validation={'LIVE_MARKET' if live_rr_check else 'CANDLE_OPEN'}",
                                flush=True,
                            )
                            if duplicate:
                                print(
                                    f"LIVE_ANALYSIS symbol={symbol} result=DUPLICATE "
                                    f"signal_time={setup.get('signal_time')}",
                                    flush=True,
                                )
                            if not duplicate:
                                # Store the accepted strategy setup, but do not
                                # project an open trade until MEXC confirms an
                                # actual exchange position in manage_open_positions().
                                upsert_setup(setup)
                                update_setup(
                                    setup["signal_time"], symbol=symbol,
                                    status="NIEPOTWIERDZONY", setup_sl=sl,
                                    planned_target=plan["target"],
                                    planned_rr=plan["rr"], entry_model=setup["model"],
                                    pa_trigger=",".join(setup.get("pa", [])),
                                    decision_reason=None
                                )
                            # A startup history rebuild can already have stored
                            # this exact signal as a PAPER row. Do not let that
                            # duplicate suppress its one eligible live attempt.
                            # maybe_open independently enforces the current M15
                            # entry candle and its own idempotency in the LIVE DB.
                            if symbol in LIVE_EXECUTORS:
                                try:
                                    print(
                                        f"MEXC_LIVE ENTRY_ATTEMPT symbol={symbol} "
                                        f"direction={setup.get('direction')} "
                                        f"entry={entry['price']} sl={sl} rr={plan['rr']}",
                                        flush=True,
                                    )
                                    opened = LIVE_EXECUTORS[symbol].maybe_open(
                                        setup, entry, sl, plan["rr"],
                                        float(m15[-1]["close"]), now_ts(),
                                        planned_target=plan["target"]
                                    )
                                    print(
                                        f"MEXC_LIVE ENTRY_RESULT symbol={symbol} "
                                        f"opened={bool(opened)}",
                                        flush=True,
                                    )
                                except Exception as live_exc:
                                    if signal_triggered:
                                        trigger_analysis_failed = True
                                    print(
                                        "MEXC_LIVE ENTRY_HOOK_ERROR "
                                        f"error={type(live_exc).__name__} "
                                        f"detail={str(live_exc)[:180]}",
                                        flush=True,
                                    )

            live_flag_enabled = os.getenv(
                "MEXC_LIVE_TRADING_ENABLED", "false"
            ).strip().lower() in ("1", "true", "yes", "on")
            live_executor = LIVE_EXECUTORS.get(symbol)
            if live_flag_enabled and live_executor is None:
                print(
                    f"MEXC_LIVE MANAGEMENT_SKIPPED symbol={symbol} "
                    "reason=LIVE_ADAPTER_UNAVAILABLE",
                    flush=True,
                )
            else:
                manage_open_positions(
                    symbol, m1, m15,
                    live_executor=live_executor,
                )

        except Exception as e:
            if symbol == trigger_symbol and trigger_analysis_completed:
                trigger_analysis_failed = True
            errors.append(f"{symbol}: {repr(e)}")

    # Commit the M15 cursor only after the triggered symbol's full analysis
    # path returned without an exception. Failed analysis stays retryable.
    if trigger_analysis_completed and not trigger_analysis_failed:
        with db_conn() as cursor_conn:
            claimed_trigger = claim_m15_close_after_success(
                cursor_conn, trigger_symbol, int(candle_close_ts),
                source=trigger_source or "UNKNOWN", triggered_at=now_ts(),
                analysis_succeeded=True,
            )
        print(
            f"M15_CANDLE_CLOSED status={'CLAIMED' if claimed_trigger else 'DUPLICATE'} "
            f"symbol={trigger_symbol} source={trigger_source} "
            f"candle_close_ts={int(candle_close_ts)}",
            flush=True,
        )
    elif trigger_analysis_failed:
        print(
            f"M15_CANDLE_CLOSED status=RETRY_PENDING symbol={trigger_symbol} "
            f"source={trigger_source} candle_close_ts={int(candle_close_ts)}",
            flush=True,
        )

    # Use MEXC's authoritative account equity: it includes position margin
    # and unrealized PNL, so margin is not subtracted from the displayed total.
    balance_executor = LIVE_EXECUTORS.get("BTC_USDT") or LIVE_EXECUTORS.get("ETH_USDT")
    if balance_executor is not None:
        try:
            account_equity = balance_executor.futures_account_equity()
            state_set("futures_equity_usdt", f"{account_equity['equity']:.8f}")
            state_set("futures_unrealized_pnl_usdt", f"{account_equity['unrealized']:.8f}")
            state_set("futures_equity_updated_at", now_ts())
            state_set("futures_equity_error", "")
        except Exception as balance_exc:
            state_set("futures_equity_error", type(balance_exc).__name__)
            print(
                "MEXC_FUTURES_EQUITY status=ERROR "
                f"error={type(balance_exc).__name__} detail={str(balance_exc)[:160]}",
                flush=True,
            )
    else:
        state_set("futures_equity_error", "LIVE_ADAPTER_UNAVAILABLE")

    state_set("last_live_update", now_ts())
    state_set("latest_error", " | ".join(errors))
    return claimed_trigger

def live_refresh(trigger_symbol=None, trigger_source=None, candle_close_ts=None):
    """Serialize refreshes; only an explicit, deduplicated M15 close triggers signal analysis."""
    waiting_since = time.monotonic()
    LIVE_REFRESH_LOCK.acquire()
    lock_wait_ms = int((time.monotonic() - waiting_since) * 1000)
    refresh_started = time.monotonic()
    try:
        if lock_wait_ms >= 500:
            print(
                f"LIVE_REFRESH lock_wait_ms={lock_wait_ms}",
                flush=True,
            )
        return _live_refresh_impl(
            trigger_symbol=trigger_symbol,
            trigger_source=trigger_source,
            candle_close_ts=candle_close_ts,
        )
    finally:
        elapsed_ms = int((time.monotonic() - refresh_started) * 1000)
        if elapsed_ms >= 1000:
            print(
                f"LIVE_REFRESH completed elapsed_ms={elapsed_ms} "
                f"lock_wait_ms={lock_wait_ms}",
                flush=True,
            )
        LIVE_REFRESH_LOCK.release()


def trigger_m15_analysis(symbol, candle_close_ts, source):
    """Request analysis for an M15 boundary; claim only after REST data is visible."""
    candle_close_ts = int(candle_close_ts)
    if symbol not in SYMBOLS or candle_close_ts <= 0:
        return False
    return bool(live_refresh(
        trigger_symbol=symbol,
        trigger_source=source,
        candle_close_ts=candle_close_ts,
    ))


def mexc_m15_rest_poll_loop():
    """Independent REST fallback; never depends on the MEXC WebSocket lifecycle."""
    retry_at = {symbol: 0.0 for symbol in SYMBOLS}
    backoff = {symbol: 5 for symbol in SYMBOLS}
    while True:
        for symbol in SYMBOLS:
            if time.monotonic() < retry_at[symbol]:
                continue
            try:
                rows = get_klines(symbol, "Min15", 2)
                if not rows:
                    print(
                        f"M15_REST_POLL status=EMPTY symbol={symbol}",
                        flush=True,
                    )
                    continue
                # MEXC timestamps each M15 bar by its UTC open. The first
                # appearance of the next bar's open timestamp is the close
                # boundary of the preceding, fully closed M15 candle.
                candle_close_ts = int(rows[-1]["time"])
                with db_conn() as conn:
                    last_claimed = last_claimed_m15_close(conn, symbol)
                if candle_close_ts > last_claimed:
                    trigger_m15_analysis(symbol, candle_close_ts, "REST_POLL")
                retry_at[symbol] = 0.0
                backoff[symbol] = 5
            except urllib.error.HTTPError as exc:
                code = int(getattr(exc, "code", 0) or 0)
                wait_s = backoff[symbol] if code == 429 else min(backoff[symbol], 15)
                retry_at[symbol] = time.monotonic() + wait_s
                backoff[symbol] = min(backoff[symbol] * 2, 60)
                print(
                    f"M15_REST_POLL status=HTTP_ERROR symbol={symbol} "
                    f"http_status={code} retry_in_s={wait_s}",
                    flush=True,
                )
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                wait_s = backoff[symbol]
                retry_at[symbol] = time.monotonic() + wait_s
                backoff[symbol] = min(backoff[symbol] * 2, 60)
                print(
                    f"M15_REST_POLL status=NETWORK_ERROR symbol={symbol} "
                    f"error={type(exc).__name__} retry_in_s={wait_s}",
                    flush=True,
                )
            except Exception as exc:
                wait_s = backoff[symbol]
                retry_at[symbol] = time.monotonic() + wait_s
                backoff[symbol] = min(backoff[symbol] * 2, 60)
                print(
                    f"M15_REST_POLL status=ERROR symbol={symbol} "
                    f"error={type(exc).__name__} retry_in_s={wait_s}",
                    flush=True,
                )
        time.sleep(m15_poll_interval_seconds(now_ts()))


def mexc_m15_websocket_loop():
    """Optional low-latency M15 source; REST polling remains authoritative fallback."""
    try:
        import websocket
    except ImportError:
        print("MEXC_WS status=DISABLED reason=websocket_client_missing", flush=True)
        return

    def heartbeat_loop(ws):
        # MEXC Futures requires an application-level JSON ping every 10-20s.
        # websocket-client's native WebSocket control ping is not a substitute.
        while getattr(ws, "keep_running", False):
            time.sleep(15)
            if not getattr(ws, "keep_running", False):
                break
            try:
                ws.send(json.dumps({"method": "ping"}))
            except Exception as exc:
                print(
                    f"MEXC_WS status=HEARTBEAT_ERROR "
                    f"error={type(exc).__name__} detail={str(exc)[:120]}",
                    flush=True,
                )
                break

    def on_open(ws):
        for symbol in SYMBOLS:
            ws.send(json.dumps({
                "method": "sub.kline",
                "param": {"symbol": symbol, "interval": "Min15"},
            }))
        threading.Thread(
            target=heartbeat_loop, args=(ws,), daemon=True
        ).start()
        print(
            "MEXC_WS status=SUBSCRIBED interval=Min15 "
            "symbols=BTC_USDT,ETH_USDT heartbeat=json_ping_15s",
            flush=True,
        )

    def on_message(ws, raw_message):
        try:
            message = json.loads(raw_message)
            if message.get("channel") == "pong":
                return
            if message.get("channel") != "push.kline":
                return
            data = message.get("data") or {}
            symbol = data.get("symbol")
            if symbol not in SYMBOLS or data.get("interval") != "Min15":
                return
            candle_time = int(data.get("t", 0))
            if candle_time <= 0:
                return
            previous = M15_WS_LAST_CANDLE.get(symbol)
            M15_WS_LAST_CANDLE[symbol] = candle_time
            # First push after startup/reconnect only seeds state; a later
            # candle rollover proves the previous M15 candle has closed.
            if previous is not None and candle_time > previous:
                trigger_m15_analysis(symbol, candle_time, "WS")
        except Exception as exc:
            print(f"MEXC_WS event=MESSAGE_ERROR error={type(exc).__name__} detail={str(exc)[:140]}", flush=True)

    def on_error(ws, error):
        print(f"MEXC_WS status=ERROR error={type(error).__name__} detail={str(error)[:140]}", flush=True)

    def on_close(ws, status_code, message):
        print(f"MEXC_WS status=CLOSED code={status_code} detail={str(message)[:100]}", flush=True)

    # MEXC's public Futures WS endpoint is documented at /edge. Send
    # normal browser identification headers to avoid edge/WAF rejection of
    # a bare library handshake from cloud-hosted runtimes.
    ws_headers = [
        "Origin: https://www.mexc.com",
        "User-Agent: Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    ]
    reconnect_delay = 5
    while True:
        try:
            app = websocket.WebSocketApp(
                "wss://contract.mexc.com/edge",
                header=ws_headers,
                on_open=on_open,
                on_message=on_message,
                on_error=on_error,
                on_close=on_close,
            )
            app.run_forever()
        except Exception as exc:
            print(f"MEXC_WS status=RECONNECTING error={type(exc).__name__} detail={str(exc)[:140]}", flush=True)
        time.sleep(reconnect_delay)
        reconnect_delay = min(reconnect_delay * 2, 60)


# ============================================================
# CHART DATA
# ============================================================

def chart_candles(
    symbol,
    setup_time,
    interval,
    total,
    end_ts=None
):

    step = {
        "Min60": 3600,
        "Min15": 900,
        "Min5": 300
    }[interval]

    end = (
        int(end_ts)
        if end_ts is not None
        else min(
            now_ts(),
            int(
                setup_time
                + total * step * 0.99
            )
        )
    )

    return get_klines(
        symbol,
        interval,
        total,
        end_ts=end
    )


def chart_payload(
    setup_id,
    tf
):

    with db_conn() as c:

        row = c.execute(
            """
            SELECT *
            FROM setups
            WHERE id=?
            """,
            (int(setup_id),)
        ).fetchone()

    if not row:
        return {
            "ok": False,
            "error": "Nie znaleziono setupu."
        }

    symbol = row["symbol"]
    setup = {
        "time": row["setup_time"],
        "direction": row["direction"],
        "price": row["setup_price"]
    }

    tf = "M5" if str(tf).upper() == "M5" else "M15"
    interval = "Min5" if tf == "M5" else "Min15"
    total = 36

    step = {
        "Min60": 3600,
        "Min15": 900,
        "Min5": 300
    }[interval]

    events = [
        x for x in (
            row["setup_time"],
            row["entry_time"],
            row["exit_time"]
        )
        if x
    ]

    start_time = min(events)
    end_time = row["exit_time"] or now_ts()

    # Fixed event window: all candles from setup/entry through exit plus margins.
    duration_candles = max(0, int((end_time - start_time) / step))
    total = min(max(16, duration_candles + 11), 1200 if tf == "M5" else 600)

    candles = chart_candles(
        symbol,
        start_time,
        interval,
        total,
        end_ts=end_time + 5 * step
    )

    m15 = chart_candles(
        symbol,
        row["setup_time"],
        "Min15",
        120,
        end_ts=(
            row["exit_time"]
            or row["entry_time"]
            or now_ts()
        ) + 5 * 900
    )

    m5 = chart_candles(
        symbol,
        row["setup_time"],
        "Min5",
        240,
        end_ts=(
            row["exit_time"]
            or row["entry_time"]
            or now_ts()
        ) + 5 * 300
    )

    markers = {
        "setup_time": row["setup_time"],
        "setup_price": row["setup_price"],
        "sl": row["setup_sl"],
        "confirm_time": None,
        "confirm_price": None,
        "entry_time": row["entry_time"],
        "entry_price": row["entry_price"],
        "exit_time": row["exit_time"],
        "exit_price": row["exit_price"],
        "trail_time": row["trail_time"],
        "trail_price": row["trail_price"],
        "entry_model": row["entry_model"],
        "pa_trigger": row["pa_trigger"]
    }

    return {
        "ok": True,
        "tf": tf,
        "symbol": symbol,

        "setup": {
            "time": row["setup_time"],
            "direction": row["direction"],
            "price": row["setup_price"],
            "status": row["status"],
            "model": row["entry_model"],
            "pa": row["pa_trigger"]
        },

        "markers": markers,
        "candles": candles,

        "m15": m15_diagnostics(
            m15,
            setup
        ),

        "m5": (
            m5_diagnostics(
                m5,
                setup,
                {
                    "time": row["entry_time"]
                }
            )
            if row["entry_time"]
            else []
        ),

        "metrics": {
            "max_r": row["position_max_r"],
            "min_r": row["position_min_r"],
            "trail_r": row["trail_r"],
            "exit_r": row["exit_r"],
            "exit_reason": row["exit_reason"],
            "trail_time": row["trail_time"],
            "trail_price": row["trail_price"],
            "planned_rr": row["planned_rr"],
            "planned_target": row["planned_target"]
        }
    }


# ============================================================
# DASHBOARD

# ============================================================

def dashboard():

    rows = get_setups(
        1000,
        since_ts=HISTORY_CUTOFF_TS
    )

    latest_error = state_get(
        "latest_error",
        ""
    )

    futures_equity = state_get("futures_equity_usdt")
    futures_unrealized_pnl = state_get("futures_unrealized_pnl_usdt")
    futures_equity_updated_at = state_get("futures_equity_updated_at")
    futures_equity_error = state_get("futures_equity_error", "")

    last_update = state_get(
        "last_live_update"
    )

    current_prices = {}
    for symbol in SYMBOLS:
        try:
            latest = get_klines(symbol, "Min1", 2)
            current_prices[symbol] = fmt_num(latest[-1]["close"]) if latest else "—"
        except Exception:
            current_prices[symbol] = "—"

    closed_rows = [
        row for row in rows
        if row["exit_time"] and row["exit_r"] is not None
    ]

    def symbol_history_summary(symbol):
        symbol_rows = [row for row in closed_rows if row["symbol"] == symbol]
        symbol_net_r = sum(float(row["exit_r"]) for row in symbol_rows)
        # Signed ENTRY-to-EXIT price movement, not R multiplied by a fixed dollar risk.
        symbol_net_price_move = sum(
            (
                float(row["exit_price"]) - float(row["entry_price"])
                if row["direction"] == "LONG"
                else float(row["entry_price"]) - float(row["exit_price"])
            )
            for row in symbol_rows
            if row["entry_price"] is not None and row["exit_price"] is not None
        )
        return {
            "count": len(symbol_rows),
            "net_r": symbol_net_r,
            "net_price_move": symbol_net_price_move,
        }

    btc_summary = symbol_history_summary("BTC_USDT")
    eth_summary = symbol_history_summary("ETH_USDT")
    total_summary = {
        "net_r": btc_summary["net_r"] + eth_summary["net_r"],
        "net_price_move": btc_summary["net_price_move"] + eth_summary["net_price_move"],
    }

    options = ""

    for row in rows:
        if not row["entry_time"]:
            continue

        option_label = (
            f"{SYMBOL_LABELS.get(row['symbol'], row['symbol'])} · {fmt_ts(row['setup_time'])}"
            f" · {row['direction']}"
            f" · {row['entry_model'] or 'ENTRY'}"
        )

        options += (
            f"<option value='{row['id']}'>"
            f"{html.escape(option_label)}"
            f"</option>"
        )

    body = []

    body.append("""
<!doctype html>
<html>
<head>

<meta charset="utf-8">

<meta
    name="viewport"
    content="width=device-width,initial-scale=1"
>

<title>Crypto Market Engine</title>

<style>

:root{
    --bg:#080a0d;
    --panel:#11151b;
    --panel2:#0d1116;
    --line:#252c35;
    --text:#f3f6fa;
    --muted:#8993a1;
    --green:#35e58a;
    --red:#ff6475;
    --blue:#59a8ff;
    --gold:#f2cc60;
    --purple:#c084fc;
}

*{
    box-sizing:border-box;
}

html{
    scroll-behavior:auto;
}

body{
    font-family:
        -apple-system,
        BlinkMacSystemFont,
        "Segoe UI",
        Arial,
        sans-serif;
    background:
        radial-gradient(
            circle at top,
            #151a21 0,
            #080a0d 42%,
            #080a0d 100%
        );
    color:var(--text);
    margin:0;
    padding:14px;
    min-width:0;
}

h1{
    font-size:26px;
    line-height:1.05;
    margin:4px 0 5px;
    letter-spacing:-.5px;
}

.meta{
    color:var(--muted);
    font-size:12px;
    line-height:1.5;
}

.futures-balance{
    margin:12px 0 16px;
    padding:14px 16px;
    border:1px solid var(--line);
    border-radius:14px;
    background:var(--panel);
}
.futures-balance b,
.futures-balance span,
.futures-balance small{
    display:block;
}
.futures-balance b{
    color:var(--muted);
    font-size:10px;
    letter-spacing:.7px;
}
.futures-balance span{
    margin-top:5px;
    font-size:22px;
    font-weight:900;
    color:var(--text);
}
.futures-balance small{
    margin-top:4px;
    color:var(--muted);
    font-size:11px;
}

.asset-bar{
    display:grid;
    grid-template-columns:repeat(3,minmax(0,1fr));
    gap:8px;
    margin:10px 0 14px;
}

.asset-card{
    padding:10px 12px;
    border:1px solid #27313b;
    border-radius:15px;
    background:#10151b;
    min-width:0;
}

.asset-card b{
    display:block;
    color:#8993a1;
    font-size:10px;
    margin-bottom:4px;
    letter-spacing:.6px;
}

.asset-card span{
    display:block;
    font-size:15px;
    font-weight:800;
    overflow:hidden;
    text-overflow:ellipsis;
    white-space:nowrap;
}

.price{
    display:inline-flex;
    align-items:center;
    gap:8px;
    margin:10px 0 14px;
    padding:8px 12px;
    border:1px solid #27313b;
    border-radius:999px;
    background:#10151b;
    color:#dce3eb;
    font-size:15px;
    font-weight:700;
}

.err{
    background:#42151d;
    border:1px solid #7d2735;
    color:#ffd9df;
    padding:12px;
    border-radius:14px;
    margin:10px 0;
    line-height:1.4;
}

.tabs{
    display:flex;
    gap:8px;
    position:sticky;
    top:0;
    z-index:20;
    margin:12px -2px 14px;
    padding:8px 2px;
    background:rgba(8,10,13,.94);
    backdrop-filter:blur(12px);
    overflow-x:auto;
    scrollbar-width:none;
}

.tabs::-webkit-scrollbar{
    display:none;
}

.tab,
.tf,
.select{
    background:#10151b;
    color:#b9c2ce;
    border:1px solid #2a323c;
    border-radius:13px;
    padding:12px 14px;
    cursor:pointer;
    font-size:13px;
    font-weight:700;
    outline:none;
    min-height:46px;
}

.tab{
    flex:0 0 auto;
    white-space:nowrap;
}

.tab.active{
    color:#fff;
    background:#202731;
    border-color:#56616e;
    box-shadow:0 4px 18px rgba(0,0,0,.25);
}

.select{
    width:100%;
    min-height:52px;
    appearance:auto;
    -webkit-appearance:auto;
}

.select:focus{
    border-color:#667483;
    background:#171d25;
    color:#fff;
}

.select option{
    background:#11151b;
    color:#ddd;
    padding:12px;
}

.panel{
    display:none;
}

.panel.active{
    display:block;
}

.table-wrap{
    overflow:auto;
    border:1px solid var(--line);
    border-radius:18px;
    background:var(--panel);
    max-height:70vh;
    box-shadow:
        0 10px 30px rgba(0,0,0,.22);
}

table{
    border-collapse:collapse;
    width:max-content;
    min-width:1200px;
}

th,
td{
    padding:11px 12px;
    border-bottom:1px solid #20262e;
    white-space:nowrap;
    font-size:13px;
}

th{
    position:sticky;
    top:0;
    background:#151a21;
    z-index:2;
    color:#aeb8c5;
    text-align:left;
}

tbody tr:last-child td{
    border-bottom:0;
}

tbody tr:hover{
    background:#151a21;
}

.long,
.yes{
    color:var(--green);
}

.short,
.bad{
    color:var(--red);
}

.no{
    color:#9aa3ae;
}

.empty{
    padding:26px 20px;
    color:#7f8996;
}

.toolbar{
    display:flex;
    gap:8px;
    flex-wrap:wrap;
    margin:10px 0 12px;
    padding:12px;
    background:var(--panel);
    border:1px solid var(--line);
    border-radius:18px;
}

.toolbar .select{
    flex:1 1 100%;
}

.legend{
    color:#8993a1;
    font-size:12px;
    line-height:1.55;
    margin:8px 0;
}

.chart-scroll{
    position:relative;
    overflow:hidden;
    border:1px solid var(--line);
    border-radius:18px;
    background:#090c10;
    height:430px;
    min-height:340px;
    padding-left:70px;
    box-sizing:border-box;
    -webkit-overflow-scrolling:touch;
}

.chart-yaxis{
    position:absolute;
    left:0;
    top:0;
    bottom:0;
    width:70px;
    background:#090c10;
    z-index:10;
    pointer-events:none;
    border-right:1px solid #20262e;
}

.chart-yaxis-label{
    position:absolute;
    right:7px;
    transform:translateY(-50%);
    color:#6f7a87;
    font-size:10px;
    white-space:nowrap;
}

#chart{
    display:block;
    width:100%;
    height:430px;
    min-width:0;
    overflow:hidden;
}

.info{
    margin-top:12px;
    border:1px solid var(--line);
    border-radius:18px;
    background:var(--panel);
    padding:12px;
}

.cards{
    display:grid;
    grid-template-columns:repeat(4,minmax(0,1fr));
    gap:8px;
    margin-bottom:9px;
}

.card{
    background:#0d1116;
    border:1px solid #242b34;
    border-radius:14px;
    padding:11px;
    min-width:0;
}

.card b{
    display:block;
    color:#7f8996;
    font-size:10px;
    margin-bottom:6px;
    letter-spacing:.4px;}

.card span{
    display:block;
    font-weight:800;
    overflow:hidden;
    text-overflow:ellipsis;
}

.diag-title{
    font-weight:800;
    margin:13px 0 7px;
    font-size:14px;
}

.diag-scroll{
    overflow:auto;
    border:1px solid #252c35;
    border-radius:13px;
    -webkit-overflow-scrolling:touch;
}

.diag{
    min-width:100%;
}

.diag td,
.diag th{
    font-size:12px;
    padding:8px;
}


.setup-list{
    display:flex;
    flex-direction:column;
    gap:8px;
}

.setup-item{
    border:1px solid var(--line);
    border-radius:16px;
    background:var(--panel);
    overflow:hidden;
}

.setup-summary{
    min-height:54px;
    padding:10px 12px;
    display:flex;
    align-items:center;
    justify-content:space-between;
    gap:10px;
    cursor:pointer;
    user-select:none;
}

.setup-main,
.setup-summary-right{
    display:flex;
    align-items:center;
    gap:9px;
    min-width:0;
}

.setup-symbol{
    background:#202731;
    color:#fff !important;
    border:1px solid #343d49;
    border-radius:8px;
    padding:4px 7px;
    font-size:10px !important;
    font-weight:900;
}

.setup-main{
    flex:1 1 auto;
    overflow:hidden;
}

.setup-main > span:first-child{
    color:#dbe2ea;
    font-size:12px;
    white-space:nowrap;
}

.setup-main > span:nth-child(2){
    font-size:12px;
    font-weight:900;
}

.setup-summary-right{
    flex:0 0 auto;
}

.setup-summary-right > span{
    font-size:11px;
    font-weight:800;
    white-space:nowrap;
}

.setup-r{
    min-width:54px;
    text-align:right;
}

.setup-chart-link{
    color:#59a8ff;
    font-size:11px !important;
    font-weight:900 !important;
    cursor:pointer;
    white-space:nowrap;
}

.setup-chevron{
    font-size:22px !important;
    line-height:1;
    color:#7f8996;
    transition:transform .15s ease;
}

.setup-item:not(.collapsed) .setup-chevron{
    transform:rotate(90deg);
}

.setup-details{
    display:none;
    padding:0 10px 10px;
    border-top:1px solid #20262e;
}

.setup-item:not(.collapsed) .setup-details{
    display:block;
}

.setup-grid{
    display:grid;
    grid-template-columns:repeat(4,minmax(0,1fr));
    gap:7px;
    padding-top:9px;
}

.setup-note{
    margin-top:8px;
    color:#8993a1;
    font-size:11px;
    line-height:1.5;
}

@media(max-width:700px){
    /* Two-row mobile summary prevents narrow columns and wrapped timestamps. */
    .setup-summary{
        min-height:0;
        padding:11px 12px;
        display:grid;
        grid-template-columns:minmax(0,1fr);
        gap:9px;
        align-items:stretch;
    }

    .setup-main{
        display:grid;
        grid-template-columns:auto minmax(0,1fr) auto;
        align-items:center;
        gap:9px;
        overflow:visible;
    }

    .setup-main > span:first-child{
        font-size:11px;
        white-space:nowrap;
    }

    .setup-main > span:nth-child(2){
        font-size:11px;
        white-space:nowrap;
        overflow:hidden;
        text-overflow:ellipsis;
    }

    .setup-summary-right{
        display:flex;
        justify-content:space-between;
        align-items:center;
        gap:8px;
        width:100%;
        min-width:0;
    }

    .setup-summary-right > span{
        font-size:11px;
    }

    .setup-summary-right > span:nth-child(1){
        overflow:hidden;
        text-overflow:ellipsis;
    }

    .setup-r{
        min-width:48px;
        text-align:right;
    }

    .setup-grid{
        grid-template-columns:repeat(2,minmax(0,1fr));
    }


    body{
        margin:0;
        padding:12px;
    }

    h1{
        font-size:25px;
        margin-top:2px;
    }

    .asset-bar{
        grid-template-columns:repeat(3,minmax(0,1fr));
        gap:6px;
    }

    .asset-card{
        padding:9px 8px;
        border-radius:13px;
    }

    .asset-card span{
        font-size:12px;
    }

    .price{
        font-size:14px;
        margin-top:9px;
    }

    .tabs{
        margin-top:10px;
        margin-bottom:12px;
    }

    .tab{
        min-height:44px;
        padding:11px 13px;
    }

    .table-wrap{
        border-radius:18px;
        max-height:none;
        overflow:visible;
        background:transparent;
        border:0;
        box-shadow:none;
    }

    .table-wrap table{
        width:100%;
        min-width:0;
        border-collapse:separate;
        border-spacing:0 10px;
    }

    .table-wrap thead{
        display:none;
    }

    .table-wrap tbody,
    .table-wrap tr,
    .table-wrap td{
        display:block;
        width:100%;
    }

    .table-wrap tbody tr{
        background:var(--panel);
        border:1px solid var(--line);
        border-radius:18px;
        overflow:hidden;
        box-shadow:
            0 8px 24px rgba(0,0,0,.20);
    }

    .table-wrap tbody tr:hover{
        background:var(--panel);
    }

    .table-wrap td{
        display:grid;
        grid-template-columns:42% 58%;
        gap:8px;
        align-items:center;
        padding:10px 13px;
        white-space:normal;
        border-bottom:1px solid #20262e;
        font-size:13px;
        min-height:43px;
    }

    .table-wrap td:last-child{
        border-bottom:0;
    }

    .table-wrap td::before{
        color:#7f8996;
        font-size:10px;
        font-weight:800;
        text-transform:uppercase;
        letter-spacing:.45px;
    }

    .table-wrap td:nth-child(1)::before{content:"Setup";}
    .table-wrap td:nth-child(2)::before{content:"Kierunek";}
    .table-wrap td:nth-child(3)::before{content:"Setup price";}
    .table-wrap td:nth-child(4)::before{content:"Status";}
    .table-wrap td:nth-child(5)::before{content:"M15";}
    .table-wrap td:nth-child(6)::before{content:"Entry";}
    .table-wrap td:nth-child(7)::before{content:"SL";}
    .table-wrap td:nth-child(8)::before{content:"Exit";}
    .table-wrap td:nth-child(9)::before{content:"Exit R";}
    .table-wrap td:nth-child(10)::before{content:"Max R";}
    .table-wrap td:nth-child(11)::before{content:"Min R";}
    .table-wrap td:nth-child(12)::before{content:"Trail R";}
    .table-wrap td:nth-child(13)::before{content:"Powód";}

    .table-wrap td.empty{
        display:block;
        padding:24px 18px;
        color:#7f8996;
        text-align:center;
    }

    .table-wrap td.empty::before{
        content:none;
    }

    .toolbar{
        padding:11px;
        border-radius:17px;
    }

    .tf{
        flex:1 1 0;
        min-width:0;
        padding:10px 9px;
    }

    .chart-scroll{
        height:430px;
        min-height:430px;
        max-height:none;
        border-radius:18px;
        padding-left:60px;
        overflow:hidden;
    }

    .chart-yaxis{
        width:60px;
    }

    .chart-yaxis-label{
        font-size:9px;
    }

    #chart{
        display:block;
        width:100%;
        height:430px;
        min-width:0;
        overflow:hidden;
    }

    .info{
        border-radius:18px;
        padding:10px;
    }

    .cards{
        grid-template-columns:repeat(2,minmax(0,1fr));
        gap:7px;
    }

    .card{
        border-radius:13px;
        padding:10px;
    }

    .card span{
        font-size:14px;
    }

    .diag-scroll{
        border-radius:13px;
    }

    .diag{
        min-width:650px;
    }
}

@media(min-width:701px){

    body{
        max-width:1400px;
        margin:0 auto;
        padding:20px;
    }
}

</style>

</head>

<body>
""")

    body.append(
        "<h1>CRYPTO MARKET ENGINE</h1>"
    )

    body.append(
        f"""
<div class="asset-bar">
{''.join(f'<div class="asset-card"><b>{SYMBOL_LABELS[symbol]}</b><span>{current_prices.get(symbol, "—")} USDT</span></div>' for symbol in SYMBOLS)}
</div>
"""
    )

    body.append(
        f"""
<div class="meta">Ostatnia aktualizacja:
{fmt_ts(last_update)}
· auto refresh 10 s
</div>
"""
    )


    if latest_error:

        body.append(
            f"""
<div class="err">
{html.escape(latest_error)}
</div>
"""
        )

    body.append("""
<div class="tabs">

<button
    id="setupsTab"
    class="tab"
    onclick="activateTab('setups')">
    SETUPY
</button>

<button
    id="chartTab"
    class="tab"
    onclick="activateTab('chart')">
    WYKRESY
</button>

</div>
""")

    body.append("""
<section
    id="setups"
    class="panel">

<div class="setup-list">
""")

    if not rows:

        body.append(
            """
<div class="empty">
Brak setupów.
</div>
"""
        )

    for row in rows:

        direction_class = (
            "long"
            if row["direction"] == "LONG"
            else "short"
        )

        if row["exit_time"]:
            result_display = fmt_r(row["exit_r"])
            stage_display = row["exit_reason"] or "EXIT"
        elif row["entry_time"]:
            result_display = "OTWARTA"
            stage_display = "ENTRY"
        else:
            # Only executed trades belong in the user-facing setup history.
            continue

        model_display = row["entry_model"] or "—"
        trail_display = (
            fmt_num(row["trail_price"])
            if row["trail_price"] is not None
            else "—"
        )

        timeline_parts = ["ENTRY"]
        if row["trail_time"]:
            timeline_parts.append("TRAIL")
        if row["exit_time"]:
            timeline_parts.append("EXIT")

        timeline = " → ".join(timeline_parts)

        body.append(
            f"""
<div
    class="setup-item collapsed"
    data-setup="{row["id"]}">

<div
    class="setup-summary"
    onclick="toggleSetupRow(this)">

<div class="setup-main">
<span class="setup-symbol">{SYMBOL_LABELS.get(row["symbol"], row["symbol"])}</span>
<span>{fmt_ts(row["setup_time"])}</span>
<span class="{direction_class}">{row["direction"]}</span>
</div>

<div class="setup-summary-right">
<span class="{direction_class}">{model_display}</span>
<span class="setup-r">{result_display}</span>
<span class="setup-chart-link" onclick="event.stopPropagation(); openSetupChart({row["id"]})">Wykres →</span>
<span class="setup-chevron">›</span>
</div>

</div>

<div class="setup-details">

<div class="setup-stage">
<b>PRZEBIEG</b>
<span>{timeline}</span>
</div>

<div class="setup-grid">

<div class="card">
<b>INSTRUMENT</b>
<span>{html.escape(SYMBOL_LABELS.get(row["symbol"], row["symbol"]))}</span>
</div>

<div class="card">
<b>MODEL</b>
<span>{html.escape(model_display)}</span>
</div>

<div class="card">
<b>ENTRY</b>
<span>{fmt_num(row["entry_price"])}</span>
</div>

<div class="card">
<b>POCZĄTKOWY SL</b>
<span>{fmt_num(row["setup_sl"])}</span>
</div>

<div class="card">
<b>TRAILING SL</b>
<span>{trail_display}</span>
</div>

<div class="card">
<b>WYJŚCIE</b>
<span>{fmt_num(row["exit_price"])}</span>
</div>

<div class="card">
<b>WYNIK</b>
<span>{result_display}</span>
</div>

<div class="card">
<b>MAX R</b>
<span>{fmt_r(row["position_max_r"])}</span>
</div>

<div class="card">
<b>MIN R</b>
<span>{fmt_r(row["position_min_r"])}</span>
</div>

<div class="card">
<b>PA</b>
<span>{html.escape(row["pa_trigger"] or "—")}</span>
</div>

<div class="card">
<b>RR</b>
<span>{fmt_r(row["planned_rr"])}</span>
</div>

</div>

</div>

</div>
"""
        )

    summary_html = """
</div>

<div class="history-summary">
<div class="summary-head">
    <div>
        <div class="summary-title">PODSUMOWANIE HISTORII</div>
        <div class="summary-note">Tylko zamknięte pozycje.</div>
    </div>
</div>
<div class="summary-grid">
    <div class="card"><b>BTC · NETTO R</b><span>__BTC_NET_R__</span></div>
    <div class="card"><b>BTC · NETTO RUCHU CENY</b><span>__BTC_NET_MOVE__ $</span></div>
    <div class="card"><b>ETH · NETTO R</b><span>__ETH_NET_R__</span></div>
    <div class="card"><b>ETH · NETTO RUCHU CENY</b><span>__ETH_NET_MOVE__ $</span></div>
    <div class="card"><b>ŁĄCZNIE · NETTO R</b><span>__TOTAL_NET_R__</span></div>
    <div class="card"><b>ŁĄCZNIE · NETTO RUCHU CENY</b><span>__TOTAL_NET_MOVE__ $</span></div>
</div>
</div>
</section>
"""
    summary_html = summary_html.replace("__BTC_NET_R__", fmt_r(btc_summary["net_r"]))
    summary_html = summary_html.replace("__BTC_NET_MOVE__", fmt_num(btc_summary["net_price_move"], 2))
    summary_html = summary_html.replace("__ETH_NET_R__", fmt_r(eth_summary["net_r"]))
    summary_html = summary_html.replace("__ETH_NET_MOVE__", fmt_num(eth_summary["net_price_move"], 2))
    summary_html = summary_html.replace("__TOTAL_NET_R__", fmt_r(total_summary["net_r"]))
    summary_html = summary_html.replace("__TOTAL_NET_MOVE__", fmt_num(total_summary["net_price_move"], 2))
    body.append(summary_html)

    body.append(
        f"""
<section
    id="chartPanel"
    class="panel">

<div class="toolbar">

<select
    id="setupSelect"
    class="select">

{options}

</select>

<button class="tf active" onclick="loadChart('M5')">M5</button>

<button
    class="tf"
    onclick="loadChart('M15')">
M15
</button>

</div>

<div class="legend">

Świece z MEXC.
Linie: ENTRY, początkowy SL, TRAILING SL, EXIT.
Pozycja tabeli, strony i wykresu jest zachowywana
przy odświeżeniu.

</div>

<div
    class="chart-scroll"
    id="chartScroll">

<div
    class="chart-yaxis"
    id="chartYAxis">
</div>

<svg
    id="chart"
    xmlns="http://www.w3.org/2000/svg">
</svg>

</div>

<div
    class="info"
    id="chartInfo">

<div class="empty">
Wybierz setup.
</div>

</div>

</section>
"""
    )

    body.append(
r"""
<script>

const TAB_KEY =
    "crypto_active_tab_v1";

const OPEN_SETUP_KEY =
    "btc_open_setup_v6";

const PAGE_Y_KEY =
    "crypto_page_y_v1";

const CONF_SCROLL_KEY =
    "crypto_confirmed_scroll_v1";

const UNCONF_SCROLL_KEY =
    "crypto_unconfirmed_scroll_v1";

const CHART_SETUP_KEY =
    "crypto_chart_setup_v1";

const CHART_TF_KEY =
    "crypto_chart_tf_v1";

const CHART_SCROLL_KEY =
    "crypto_chart_scroll_v1";


function activateTab(name){

    const setups =
        document.getElementById(
            "setups"
        );

    const chartPanel =
        document.getElementById(
            "chartPanel"
        );

    const setupsTab =
        document.getElementById(
            "setupsTab"
        );

    const chartTab =
        document.getElementById(
            "chartTab"
        );

    if(setups){
        setups.classList.remove("active");
    }

    if(chartPanel){
        chartPanel.classList.remove("active");
    }

    if(setupsTab){
        setupsTab.classList.remove("active");
    }

    if(chartTab){
        chartTab.classList.remove("active");
    }

    if(name === "chart"){

        if(chartPanel){
            chartPanel.classList.add("active");
        }

        if(chartTab){
            chartTab.classList.add("active");
        }

        localStorage.setItem(
            TAB_KEY,
            "chart"
        );

        initChart();
        return;
    }

    if(setups){
        setups.classList.add("active");
    }

    if(setupsTab){
        setupsTab.classList.add("active");
    }

    localStorage.setItem(
        TAB_KEY,
        "setups"
    );
}


function toggleSetupRow(summary){

    const item =
        summary.closest(
            ".setup-item"
        );

    if(!item){
        return;
    }

    item.classList.toggle(
        "collapsed"
    );

    const setupTime =
        item.dataset.setup;

    if(
        item.classList.contains(
            "collapsed"
        )
    ){
        localStorage.removeItem(OPEN_SETUP_KEY);
    }else{
        localStorage.setItem(OPEN_SETUP_KEY, setupTime);
    }
}


function restoreOpenSetup(){

    const saved =
        localStorage.getItem(OPEN_SETUP_KEY);

    if(!saved){
        return;
    }

    const item =
        document.querySelector(
            '.setup-item[data-setup="' +
            saved +
            '"]'
        );

    if(item){
        item.classList.remove(
            "collapsed"
        );
    }
}


function saveScroll(){

    localStorage.setItem(
        PAGE_Y_KEY,
        String(
            window.scrollY || 0
        )
    );
}


function restoreScroll(){

    const savedPage =
        parseInt(
            localStorage.getItem(
                PAGE_Y_KEY
            ) || "0",
            10
        ) || 0;

    window.scrollTo(
        0,
        savedPage
    );
}


function bindTableScroll(){
    return;
}




function formatTime(ts){

    if(!ts){

        return "—";
    }

    return new Date(
        Number(ts) * 1000
    )
    .toISOString()
    .replace(
        "T",
        " "
    )
    .slice(
        0,
        16
    )
    + " UTC";
}


function escapeHtml(value){
    return String(value ?? "").replace(/[&<>"']/g, function(ch){
        return {"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[ch];
    });
}

function formatPrice(value){

    if(
        value === null
        || value === undefined
    ){

        return "—";
    }

    return Number(value)
        .toFixed(2);
}


function formatR(value){

    if(
        value === null
        || value === undefined
    ){

        return "—";
    }

    return (
        Number(value) >= 0
        ? "+"
        : ""
    )
    + Number(value).toFixed(2)
    + "R";
}


function openSetupChart(id){
    const select = document.getElementById("setupSelect");
    if(!select){ return; }
    localStorage.setItem(CHART_SETUP_KEY, String(id));
    activateTab("chart");
    setTimeout(function(){
        select.value = String(id);
        loadChart(localStorage.getItem(CHART_TF_KEY) || "M5");
    }, 40);
}

function updateHistorySummary(){
    // Values are calculated server-side from closed trade records.
}

function restoreRiskUsd(){
    // Kept as a no-op for compatibility with chart initialization.
}

async function initChart(){

    restoreRiskUsd();

    const select =
        document.getElementById(
            "setupSelect"        );

    if(
        !select
        || !select.options.length
    ){

        return;
    }


    let saved =
        localStorage.getItem(
            CHART_SETUP_KEY
        );


    const exists =
        [
            ...select.options
        ].some(
            option =>
                option.value === saved
        );


    if(
        !saved
        || !exists
    ){

        saved =
            select.options[0].value;
    }


    select.value =
        saved;


    const tf = "M15";


    await fetchChart(
        saved,
        tf,
        false
    );
}


async function loadChart(tf){

    const select =
        document.getElementById(
            "setupSelect"
        );

    if(
        !select
        || !select.value
    ){

        return;
    }


    localStorage.setItem(
        CHART_SETUP_KEY,
        select.value
    );


    localStorage.setItem(CHART_TF_KEY, tf === "M5" ? "M5" : "M15");


    await fetchChart(
        select.value,
        tf,
        true
    );
}


async function fetchChart(
    setupTime,
    tf,
    center
){

    try{

        const response =
            await fetch(
                "/api/chart?setup_id="
                + encodeURIComponent(
                    setupTime
                )
                + "&tf="
                + encodeURIComponent(
                    tf
                ),
                {
                    cache:
                        "no-store"
                }
            );


        const data =
            await response.json();


        if(!data.ok){

            throw new Error(
                data.error
                || "Błąd wykresu"
            );
        }


        renderChart(
            data,
            center
        );


    }catch(error){

        const info =
            document.getElementById(
                "chartInfo"
            );

        if(info){

            info.innerHTML =
                "<div class='empty'>"
                + "Błąd wykresu: "
                + String(error)
                    .replace(
                        /[<>]/g,
                        ""
                    )
                + "</div>";
        }
    }
}


function renderChart(
    data,
    center
){

    const svg =
        document.getElementById(
            "chart"
        );

    const scroll =
        document.getElementById(
            "chartScroll"
        );

    const yAxis =
        document.getElementById(
            "chartYAxis"
        );


    const candles =
        data.candles
        || [];


    if(
        !svg
        || !scroll
        || !candles.length
    ){

        return;
    }


    // Measure the actual SVG drawing area, not the outer box including
    // the 70px price-axis gutter. This prevents the viewBox from being wider
    // than the rendered SVG on mobile and pushes candles off-screen.
    const height = 430;
    const width = Math.max(
        240,
        Math.floor(
            svg.getBoundingClientRect().width
            || scroll.clientWidth - 72
        )
    );


    const left =
        8;

    const right =
        10;

    const top =
        18;

    const bottom =
        28;


    const innerWidth =
        width
        - left
        - right;


    const innerHeight =
        height
        - top
        - bottom;


    let low =
        Math.min(
            ...candles.map(
                c => c.low
            )
        );

    let high =
        Math.max(
            ...candles.map(
                c => c.high
            )
        );


    [
        data.markers.sl,
        data.markers.trail_price,
        data.markers.entry_price,
        data.markers.exit_price
    ].forEach(
        value => {

            if(
                value !== null
                && value !== undefined
            ){

                low =
                    Math.min(
                        low,
                        Number(value)
                    );

                high =
                    Math.max(
                        high,
                        Number(value)
                    );
            }
        }
    );


    const padding =
        (
            high - low
        ) * 0.06 || 1;


    low -= padding;
    high += padding;


    const x =
        index =>
            left
            + (
                index
                /
                Math.max(
                    1,
                    candles.length - 1
                )
            )
            * innerWidth;


    const y =
        price =>
            top
            + (
                (high - price)
                /
                (high - low)
            )
            * innerHeight;


    const indexByTime = {};


    candles.forEach(
        (candle, index) => {

            indexByTime[
                candle.time
            ] = index;
        }
    );


    let output = [];


    output.push(
        "<rect "
        + "width='"
        + width
        + "' "
        + "height='"
        + height
        + "' "
        + "fill='#0b0b0b'/>"
    );


    if(yAxis){

        yAxis.innerHTML = "";
    }


    for(
        let grid = 0;
        grid <= 5;
        grid++
    ){

        const yy =
            top
            + grid
            * innerHeight
            / 5;


        const price =
            high
            - (
                (high - low)
                * grid
                / 5
            );


        output.push(
            "<line "
            + "x1='"
            + left
            + "' "
            + "y1='"
            + yy
            + "' "
            + "x2='"
            + (
                width - right
            )
            + "' "
            + "y2='"
            + yy
            + "' "
            + "stroke='#202020'/>"
        );


        if(yAxis){

            const label =
                document.createElement(
                    "div"
                );


            label.className =
                "chart-yaxis-label";


            label.style.top =
                yy + "px";


            label.textContent =
                formatPrice(
                    price
                );


            yAxis.appendChild(
                label
            );
        }
    }


    candles.forEach(
        (
            candle,
            index
        ) => {

            const xx =
                x(index);


            const up =
                candle.close
                >= candle.open;


            const color =
                up
                ? "#7ee787"
                : "#ff7b72";


            const openY =
                y(
                    candle.open
                );


            const closeY =
                y(
                    candle.close
                );


            output.push(
                "<line "
                + "x1='"
                + xx
                + "' "
                + "y1='"
                + y(candle.high)
                + "' "
                + "x2='"
                + xx
                + "' "
                + "y2='"
                + y(candle.low)
                + "' "
                + "stroke='"
                + color
                + "'/>"
            );


            const candleWidth = Math.max(
                2,
                Math.min(8, innerWidth / Math.max(1, candles.length) * 0.62)
            );

            output.push(
                "<rect "
                + "x='"
                + (
                    xx - candleWidth / 2
                )
                + "' "
                + "y='"
                + Math.min(
                    openY,
                    closeY
                )
                + "' "
                + "width='"
                + candleWidth
                + "' "
                + "height='"
                + Math.max(
                    1,
                    Math.abs(
                        closeY - openY
                    )
                )
                + "' "
                + "fill='"
                + color
                + "'/>"
            );
        }
    );


    function horizontalLine(
        value,
        color,
        label,        dashed
    ){

        if(
            value === null
            || value === undefined
        ){

            return;
        }


        const yy =
            y(
                Number(value)
            );


        output.push(
            "<line "
            + "x1='"
            + left
            + "' "
            + "y1='"
            + yy
            + "' "
            + "x2='"
            + (
                width - right
            )
            + "' "
            + "y2='"
            + yy
            + "' "
            + "stroke='"
            + color
            + "' "
            + "stroke-width='1.5' "
            + (
                dashed
                ? "stroke-dasharray='6 5' "
                : ""
            )
            + "/>"
        );


        output.push(
            "<text "
            + "x='"
            + (
                width - right - 2
            )
            + "' "
            + "y='"
            + (
                yy - 3
            )
            + "' "
            + "text-anchor='end' "
            + "fill='"
            + color
            + "' "
            + "font-size='11'>"
            + label
            + " "
            + formatPrice(value)
            + "</text>"
        );
    }


    function verticalLine(
        timestamp,
        color,
        label
    ){

        if(
            !timestamp
            || indexByTime[
                timestamp
            ] === undefined
        ){

            return;
        }


        const xx =
            x(
                indexByTime[
                    timestamp
                ]
            );


        output.push(
            "<line "
            + "x1='"
            + xx
            + "' "
            + "y1='"
            + top
            + "' "
            + "x2='"
            + xx
            + "' "
            + "y2='"
            + (
                height - bottom
            )
            + "' "
            + "stroke='"
            + color
            + "' "
            + "stroke-dasharray='3 4'/>"
        );


        output.push(
            "<text "
            + "x='"
            + (
                xx + 3
            )
            + "' "
            + "y='"
            + (
                top + 11
            )
            + "' "
            + "fill='"
            + color
            + "' "
            + "font-size='10'>"
            + label
            + "</text>"
        );
    }


    // Clean trade visualization:
    // vertical lines = ENTRY / EXIT
    // horizontal lines = ENTRY / initial SL / TRAILING SL.

    horizontalLine(
        data.markers.entry_price,
        "#f2cc60",
        "ENTRY",
        true
    );

    horizontalLine(
        data.markers.sl,
        "#ff7b72",
        "SL",
        true
    );

    horizontalLine(
        data.markers.trail_price,
        "#c084fc",
        "TRAIL",
        true
    );

    verticalLine(
        data.markers.entry_time,
        "#f2cc60",
        "WEJŚCIE"
    );

    verticalLine(
        data.markers.exit_time,
        "#8b949e",
        "WYJŚCIE"
    );
    svg.setAttribute("width", String(width));
    svg.setAttribute("height", String(height));


    svg.setAttribute(
        "viewBox",
        "0 0 "
        + width
        + " "
        + height
    );


    svg.innerHTML =
        output.join("");


    const metrics =
        data.metrics || {};


    let info = "";

    info += `
<div class="cards">

<div class="card">
<b>MODEL</b>
<span>${escapeHtml(data.setup.model || "—")}</span>
</div>

<div class="card">
<b>DIRECTION</b>
<span class="${data.setup.direction === "LONG" ? "yes" : "bad"}">
${data.setup.direction}
</span>
</div>

<div class="card">
<b>ENTRY</b>
<span>${formatPrice(data.markers.entry_price)}</span>
</div>

<div class="card">
<b>POCZĄTKOWY SL</b>
<span>${formatPrice(data.markers.sl)}</span>
</div>

</div>

<div class="cards">

<div class="card">
<b>TRAILING SL</b>
<span>${formatPrice(data.markers.trail_price)}</span>
</div>

<div class="card">
<b>EXIT</b>
<span>${formatPrice(data.markers.exit_price)}</span>
</div>

<div class="card">
<b>EXIT R</b>
<span>${formatR(metrics.exit_r)}</span>
</div>

<div class="card">
<b>PA</b>
<span>${escapeHtml(data.setup.pa || "—")}</span>
</div>

</div>
`;

    const infoElement =
        document.getElementById(
            "chartInfo"
        );


    if(infoElement){

        infoElement.innerHTML =
            info;
    }


    requestAnimationFrame(
        () => {

            requestAnimationFrame(
                () => {

                    const saved =
                        localStorage.getItem(
                            CHART_SCROLL_KEY
                        );


                    const setupIndex =
                        indexByTime[
                            data.markers
                                .setup_time
                        ];


                    if(
                        !center
                        && saved !== null
                    ){

                        scroll.scrollLeft =
                            parseInt(
                                saved,
                                10
                            ) || 0;

                    }else if(
                        center
                        && setupIndex
                        !== undefined
                    ){

                        scroll.scrollLeft =
                            Math.max(
                                0,
                                x(setupIndex)
                                - (
                                    scroll.clientWidth
                                    * 0.30
                                )
                            );
                    }


                    localStorage.setItem(
                        CHART_SCROLL_KEY,
                        String(
                            scroll.scrollLeft
                        )
                    );
                }
            );
        }
    );
}


const setupSelect =
    document.getElementById(
        "setupSelect"
    );


if(setupSelect){

    setupSelect.onchange =
        () => {

            localStorage.setItem(
                CHART_SETUP_KEY,
                setupSelect.value
            );


            const tf =
                localStorage.getItem(
                    CHART_TF_KEY
                )
                || "M15";


            fetchChart(
                setupSelect.value,
                tf,
                true
            );
        };
}


const chartScroll =
    document.getElementById(
        "chartScroll"
    );


if(chartScroll){

    chartScroll.onscroll = () => {
        localStorage.setItem(CHART_SCROLL_KEY, "0");
    };
}


async function refreshDashboard(){

    saveScroll();


    const savedTab =
        localStorage.getItem(
            TAB_KEY
        )
        || "setups";


    const savedPageY =
        window.scrollY || 0;


    const savedSetup =
        localStorage.getItem(
            CHART_SETUP_KEY
        );


    const savedTf =
        localStorage.getItem(
            CHART_TF_KEY
        )
        || "M15";


    try{

        const response =
            await fetch(
                window.location.pathname,
                {
                    cache:
                        "no-store"
                }
            );


        const text =
            await response.text();


        const parser =
            new DOMParser();


        const doc =
            parser.parseFromString(
                text,
                "text/html"
            );


        const newAssets =
            doc.querySelector(
                ".asset-bar"
            );


        const oldAssets =
            document.querySelector(
                ".asset-bar"
            );


        if(
            newAssets
            && oldAssets
        ){

            oldAssets.innerHTML =
                newAssets.innerHTML;
        }


        const newMeta =
            doc.querySelector(
                ".meta"
            );


        const oldMeta =
            document.querySelector(
                ".meta"
            );


        if(
            newMeta
            && oldMeta
        ){

            oldMeta.textContent =
                newMeta.textContent;
        }


        const newError =
            doc.querySelector(
                ".err"
            );


        const oldError =
            document.querySelector(
                ".err"
            );


        if(
            newError
            && oldError
        ){

            oldError.textContent =
                newError.textContent;

        }else if(
            newError
            && !oldError
        ){

            const title =
                document.querySelector(
                    "h1"
                );


            if(title){

                title.insertAdjacentElement(
                    "afterend",
                    newError
                );
            }

        }else if(
            !newError
            && oldError
        ){

            oldError.remove();
        }


        const newSelect =
            doc.getElementById(
                "setupSelect"
            );


        const oldSelect =
            document.getElementById(
                "setupSelect"
            );


        if(
            newSelect
            && oldSelect
        ){

            const currentValue =
                oldSelect.value;


            oldSelect.innerHTML =
                newSelect.innerHTML;


            const stillExists =
                [
                    ...oldSelect.options
                ].some(
                    option =>
                        option.value
                        === currentValue
                );


            if(stillExists){

                oldSelect.value =
                    currentValue;

            }else if(
                savedSetup
            ){

                const savedExists =
                    [
                        ...oldSelect.options
                    ].some(
                        option =>
                            option.value
                            === savedSetup
                    );


                if(savedExists){

                    oldSelect.value =
                        savedSetup;
                }
            }
        }


        bindTableScroll();


        activateTab(            savedTab
        );


        requestAnimationFrame(
            () => {

                window.scrollTo(
                    0,
                    savedPageY
                );


                restoreScroll();
            }
        );


        // Keep the selected chart snapshot fixed during dashboard auto-refresh.
        // It reloads only when the user changes setup or timeframe.


    }catch(error){

        console.log(
            "Refresh error:",
            error
        );
    }


    setTimeout(
        refreshDashboard,
        10000
    );
}


window.addEventListener(
    "beforeunload",
    saveScroll
);


window.addEventListener(
    "load",
    () => {

        bindTableScroll();

        restoreOpenSetup();

        restoreScroll();


        const savedTab =
            localStorage.getItem(
                TAB_KEY
            )
            || "confirmed";


        activateTab(
            savedTab === "chart"
            ? "chart"
            : "setups"
        );


        setTimeout(
            () => {

                restoreScroll();

            },
            100
        );


        setTimeout(
            refreshDashboard,
            10000
        );
    }
);

</script>
"""
    )

    if futures_equity is not None and not futures_equity_error:
        equity_value = f"{float(futures_equity):,.4f} USDT"
        pnl_value = (
            f"{float(futures_unrealized_pnl):+,.4f} USDT"
            if futures_unrealized_pnl is not None else "BRAK DANYCH"
        )
        equity_status = f"Stan z {fmt_ts(futures_equity_updated_at)}"
    elif futures_equity_error:
        equity_value = "BRAK ODCZYTU"
        pnl_value = "BRAK DANYCH"
        equity_status = "Nie udało się pobrać kapitału Futures z MEXC"
    else:
        equity_value = "OCZEKIWANIE NA ODCZYT"
        pnl_value = "OCZEKIWANIE NA ODCZYT"
        equity_status = "Dane zostaną pobrane po uruchomieniu połączenia LIVE"

    body.append(
        f"""
<div class="futures-balance" role="status">
  <div>
    <b>ŁĄCZNY KAPITAŁ FUTURES · USDT (Z OTWARTYM PNL)</b>
    <span>{html.escape(equity_value)}</span>
    <small>Niezrealizowany PNL: {html.escape(pnl_value)}</small>
    <small>{html.escape(equity_status)}</small>
  </div>
</div>
"""
    )

    body.append(
        "</body></html>"
    )

    return "".join(body)


# ============================================================
# HTTP SERVER
# ============================================================

class Handler(
    BaseHTTPRequestHandler
):

    def do_GET(self):

        path, _, query = (
            self.path.partition("?")
        )


        if path == "/api/chart":

            try:

                params = (
                    urllib.parse
                    .parse_qs(
                        query
                    )
                )


                setup_id = int(
                    params.get(
                        "setup_id",
                        [""]
                    )[0]
                )


                tf = params.get(
                    "tf",
                    ["M15"]
                )[0]


                payload = chart_payload(
                    setup_id,
                    tf
                )


                raw = json.dumps(
                    payload,
                    separators=(
                        ",",
                        ":"
                    )
                ).encode(
                    "utf-8"
                )


                self.send_response(
                    200
                )


            except Exception as e:

                raw = json.dumps({
                    "ok": False,
                    "error": repr(e)
                }).encode(
                    "utf-8"
                )


                self.send_response(
                    500
                )


            self.send_header(
                "Content-Type",
                "application/json; "
                "charset=utf-8"
            )


            self.send_header(
                "Cache-Control",
                "no-store"
            )


            self.send_header(
                "Content-Length",
                str(len(raw))
            )


            self.end_headers()


            self.wfile.write(
                raw
            )


            return


        if path == "/health":

            payload = {
                "ok": True,
                "last_update":
                    state_get(
                        "last_live_update"
                    ),
                "error":
                    state_get(
                        "latest_error",
                        ""                    )
            }


            raw = json.dumps(
                payload
            ).encode(
                "utf-8"
            )


            self.send_response(
                200
            )


            self.send_header(
                "Content-Type",
                "application/json; "
                "charset=utf-8"
            )


            self.send_header(
                "Content-Length",
                str(len(raw))
            )


            self.end_headers()


            self.wfile.write(
                raw
            )


            return


        raw = dashboard().encode(
            "utf-8"
        )


        self.send_response(
            200
        )


        self.send_header(
            "Content-Type",
            "text/html; "
            "charset=utf-8"
        )


        self.send_header(
            "Cache-Control",
            "no-store"
        )


        self.send_header(
            "Content-Length",
            str(len(raw))
        )


        self.end_headers()


        self.wfile.write(
            raw
        )


    def log_message(
        self,
        *_
    ):

        return


# ============================================================
# ENGINE LOOP
# ============================================================

def engine_loop():
    global LIVE_EXECUTORS

    init_db()
    LIVE_EXECUTORS = {}
    live_enabled = os.getenv("MEXC_LIVE_TRADING_ENABLED", "false").strip().lower() in ("1", "true", "yes", "on")

    if live_enabled:
        if MexcFuturesLive is None:
            print(
                "MEXC_LIVE status=DISABLED reason=module_import_failed "
                f"error={MEXC_LIVE_IMPORT_ERROR or 'unknown'}",
                flush=True,
            )
        else:
            for symbol in SYMBOLS:
                try:
                    # Preserve the current BTC live ledger; isolate ETH so equal
                    # setup timestamps cannot collide with BTC's SQLite primary key.
                    live_db = DB_FILE if symbol == "BTC_USDT" else f"{DB_FILE}.{symbol.lower()}.live.sqlite3"
                    executor = MexcFuturesLive(live_db, symbol=symbol)
                    if not executor.enabled:
                        raise RuntimeError("LIVE flag or MEXC API credentials are not enabled")
                    preflight = executor.preflight()
                    LIVE_EXECUTORS[symbol] = executor
                    print(
                        "MEXC_LIVE status=READY "
                        f"symbol={symbol} account=FUTURES mode=HEDGE "
                        f"available_usdt={preflight['available_usdt']:.4f} "
                        f"max_leverage={preflight['max_leverage']} "
                        f"existing_positions={preflight['existing_position_count']} "
                        "risk_fraction=0.10 orders_placed=false",
                        flush=True,
                    )
                except Exception as live_exc:
                    LIVE_EXECUTORS.pop(symbol, None)
                    print(
                        "MEXC_LIVE status=DISABLED "
                        f"symbol={symbol} reason=adapter_init_failed "
                        f"error={type(live_exc).__name__} detail={str(live_exc)[:180]}",
                        flush=True,
                    )
    else:
        print("MEXC_LIVE status=DISABLED reason=env_flag_false", flush=True)

    if live_enabled:
        # Historical candle simulations are not exchange executions and must
        # never be presented as open LIVE positions.
        print(
            "LIVE_MODE_HISTORY_REBUILD_SKIPPED "
            "reason=historical_simulation_is_not_exchange_execution",
            flush=True,
        )
    else:
        rebuild_history()

    # REST close polling is independent of the optional WebSocket transport.
    # Position management keeps its separate 30s refresh cadence.
    threading.Thread(target=mexc_m15_rest_poll_loop, daemon=True).start()
    threading.Thread(target=mexc_m15_websocket_loop, daemon=True).start()

    while True:
        try:
            live_refresh()
        except Exception as e:
            state_set("latest_error", repr(e))
        time.sleep(POLL_SECONDS)


def check_mexc_connection_on_startup():
    """Read-only authenticated MEXC Futures connectivity check for enabled symbols."""
    if os.getenv("MEXC_CONNECTION_CHECK_ON_STARTUP", "true").strip().lower() != "true":
        return
    if not os.getenv("MEXC_ACCESS_KEY") or not os.getenv("MEXC_SECRET_KEY"):
        print("MEXC_CONNECTION_CHECK status=SKIPPED reason=API_keys_not_configured", flush=True)
        return

    import hashlib
    import hmac

    access_key = os.environ["MEXC_ACCESS_KEY"]
    secret_key = os.environ["MEXC_SECRET_KEY"]
    for symbol in SYMBOLS:
        try:
            timestamp = str(int(time.time() * 1000))
            canonical = f"symbol={urllib.parse.quote(symbol, safe='')}"
            target = f"{access_key}{timestamp}{canonical}"
            signature = hmac.new(
                secret_key.encode("utf-8"),
                target.encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()
            url = (
                "https://api.mexc.com/api/v1/private/account/tiered_fee_rate/v2?"
                + canonical
            )
            request = urllib.request.Request(
                url,
                method="GET",
                headers={
                    "ApiKey": access_key,
                    "Request-Time": timestamp,
                    "Signature": signature,
                    "Recv-Window": "10000",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
            )
            payload = http_get_json_with_retry(
                request,
                endpoint="/api/v1/private/account/tiered_fee_rate/v2",
                timeout=HTTP_GET_TIMEOUT_SECONDS,
            )
            if not isinstance(payload, dict) or payload.get("success") is not True:
                code = payload.get("code") if isinstance(payload, dict) else "invalid-response"
                print(
                    f"MEXC_CONNECTION_CHECK status=FAILED symbol={symbol} api_code={code} "
                    "orders_placed=false",
                    flush=True,
                )
                continue
            rates = payload.get("data") or {}
            print(
                f"MEXC_CONNECTION_CHECK status=OK symbol={symbol} "
                f"maker_fee={rates.get('realMakerFee', 'unknown')} "
                f"taker_fee={rates.get('realTakerFee', 'unknown')} orders_placed=false",
                flush=True,
            )
        except Exception as exc:
            # Never log request headers, API keys, signatures, or response bodies.
            print(
                f"MEXC_CONNECTION_CHECK status=FAILED symbol={symbol} "
                f"error={type(exc).__name__} orders_placed=false",
                flush=True,
            )


if __name__ == "__main__":

    print(
        f"BTC_MARKET_ENGINE_START domain=api.mexc.com port={PORT} db_file={DB_FILE}",
        flush=True,
    )

    check_mexc_connection_on_startup()

    try:
        init_db()
        print("BTC_MARKET_ENGINE_START database=OK", flush=True)
        threading.Thread(target=engine_loop, daemon=True).start()
        print("BTC_MARKET_ENGINE_START engine_thread=STARTED", flush=True)
        server = HTTPServer(("0.0.0.0", PORT), Handler)
        print(f"BTC_MARKET_ENGINE_START http_server=LISTENING port={PORT}", flush=True)
        server.serve_forever()
    except Exception as exc:
        import traceback
        print(
            f"BTC_MARKET_ENGINE_START status=FATAL error={type(exc).__name__}: {exc}",
            flush=True,
        )
        traceback.print_exc()
        raise
