"""EMA9/EMA18 M15 double-break strategy for BTC and ETH Futures.

Signals are evaluated only on fully closed M15 candles. M1 is used only to
select the first entry candle and to manage the position in main.py.
No H1/H4/D1 filters, ATR filters, lookahead, or fixed signal cooldowns.
"""

from __future__ import annotations

import math

M15_SECONDS = 900
M1_SECONDS = 60
MIN_RR = 1.0
STRATEGY_MODEL = "EMA9_EMA18_M15_DOUBLE_BREAK"
M15_PIVOT_LEFT = 2
M15_PIVOT_RIGHT = 2

def _normalize_timestamp(value):
    ts = int(value)
    while abs(ts) >= 100_000_000_000:
        ts //= 1000
    return ts


def _normalize_rows(rows):
    """Copy, normalize, sort and deduplicate OHLC candles."""
    if not rows:
        return []
    by_time = {}
    for raw in rows:
        try:
            row = dict(raw)
            row["time"] = _normalize_timestamp(row["time"])
            for key in ("open", "high", "low", "close"):
                row[key] = float(row[key])
            prices = [row[key] for key in ("open", "high", "low", "close")]
            if (
                row["time"] > 0
                and all(math.isfinite(value) and value > 0 for value in prices)
                and row["high"] >= max(row["open"], row["close"], row["low"])
                and row["low"] <= min(row["open"], row["close"], row["high"])
            ):
                by_time[row["time"]] = row
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    return [by_time[key] for key in sorted(by_time)]


def _closed_at(rows, timeframe_seconds, as_of_ts):
    """Return only candles whose entire interval ended by as_of_ts."""
    if as_of_ts is None:
        return []
    boundary = _normalize_timestamp(as_of_ts)
    step = int(timeframe_seconds)
    return [
        row for row in _normalize_rows(rows)
        if row["time"] + step <= boundary
    ]


def _ema(values, period):
    if not values:
        return []
    alpha = 2.0 / (float(period) + 1.0)
    result = [float(values[0])]
    for value in values[1:]:
        result.append(float(value) * alpha + result[-1] * (1.0 - alpha))
    return result


def _body_crosses(candle, level, direction):
    """A cross is valid only when the OPEN/CLOSE body passes through the EMA."""
    level = float(level)
    opening = float(candle["open"])
    closing = float(candle["close"])
    if direction == "SHORT":
        return opening > level and closing <= level
    if direction == "LONG":
        return opening < level and closing >= level
    return False


def _cross_events(rows, ema9, ema18, direction):
    """Find two-EMA body crosses completed over one to three M15 candles.

    After the first EMA is crossed, the candle bodies may remain between the
    averages. A return to the original side of the first EMA invalidates that
    attempt. The previous close must have been beyond both averages.
    """
    if direction not in ("LONG", "SHORT"):
        return []
    series = {"EMA9": ema9, "EMA18": ema18}
    events = []

    for index in range(1, len(rows)):
        previous_close = float(rows[index - 1]["close"])
        previous_e9 = float(ema9[index - 1])
        previous_e18 = float(ema18[index - 1])
        started_from_correct_side = (
            previous_close > previous_e9 and previous_close > previous_e18
            if direction == "SHORT"
            else previous_close < previous_e9 and previous_close < previous_e18
        )
        if not started_from_correct_side:
            continue

        crossed = [
            name for name, values in series.items()
            if _body_crosses(rows[index], values[index], direction)
        ]
        if not crossed:
            continue

        if len(crossed) == 2:
            first_line = (
                max(crossed, key=lambda name: series[name][index])
                if direction == "SHORT"
                else min(crossed, key=lambda name: series[name][index])
            )
            events.append({
                "start": index, "end": index, "first_line": first_line,
            })
            continue

        first_line = crossed[0]
        other_line = "EMA18" if first_line == "EMA9" else "EMA9"
        completed_at = None
        invalidated = False

        for later in range(index + 1, min(index + 3, len(rows))):
            first_value = float(series[first_line][later])
            opening = float(rows[later]["open"])
            closing = float(rows[later]["close"])
            returned_to_first_line_origin = (
                opening > first_value or closing > first_value
                if direction == "SHORT"
                else opening < first_value or closing < first_value
            )
            if returned_to_first_line_origin:
                invalidated = True
                break
            if _body_crosses(rows[later], series[other_line][later], direction):
                completed_at = later
                break

        if not invalidated and completed_at is not None:
            events.append({
                "start": index, "end": completed_at,
                "first_line": first_line,
            })
    return events


def _confirmed_pivots(rows, side):
    """Return two-left/two-right M15 pivots with their confirmation index."""
    if side not in ("high", "low"):
        return []
    pivots = []
    left, right = M15_PIVOT_LEFT, M15_PIVOT_RIGHT
    for index in range(left, len(rows) - right):
        value = float(rows[index][side])
        neighbours = [
            float(rows[j][side]) for j in range(index - left, index)
        ] + [
            float(rows[j][side]) for j in range(index + 1, index + right + 1)
        ]
        is_pivot = (
            value < min(neighbours) if side == "low"
            else value > max(neighbours)
        )
        if is_pivot:
            pivots.append({
                "index": index,
                "price": value,
                "range": float(rows[index]["high"]) - float(rows[index]["low"]),
                "confirmed_index": index + right,
                "time": int(rows[index]["time"]),
                "confirmed_time": int(rows[index + right]["time"]) + M15_SECONDS,
            })
    return pivots


def _detect_setups(closed_m15_rows):
    """Detect first-break -> reclaim -> LH/HL -> second-break sequences."""
    rows = _normalize_rows(closed_m15_rows)
    if len(rows) < 30:
        return []

    closes = [row["close"] for row in rows]
    ema9 = _ema(closes, 9)
    ema18 = _ema(closes, 18)
    events = {
        "LONG": _cross_events(rows, ema9, ema18, "LONG"),
        "SHORT": _cross_events(rows, ema9, ema18, "SHORT"),
    }
    pivots = {
        "high": _confirmed_pivots(rows, "high"),
        "low": _confirmed_pivots(rows, "low"),
    }

    candidates = []
    for direction in ("LONG", "SHORT"):
        opposite = "SHORT" if direction == "LONG" else "LONG"
        pivot_side = "low" if direction == "LONG" else "high"
        same_breaks = events[direction]
        reclaims = events[opposite]
        all_pivots = pivots[pivot_side]

        for first in same_breaks:
            prior_pivots = [
                pivot for pivot in all_pivots
                if pivot["confirmed_index"] < first["start"]
            ]
            if not prior_pivots:
                continue
            reference = prior_pivots[-1]

            for reclaim in reclaims:
                if reclaim["start"] <= first["end"]:
                    continue
                for second in same_breaks:
                    if second["start"] <= reclaim["end"]:
                        continue
                    later_reclaim = any(
                        other["start"] > reclaim["end"]
                        and other["start"] < second["start"]
                        for other in reclaims
                    )
                    if later_reclaim:
                        continue

                    corrections = [
                        pivot for pivot in all_pivots
                        if pivot["index"] > reclaim["end"]
                        and pivot["confirmed_index"] < second["start"]
                        and (
                            pivot["price"] > reference["price"]
                            if direction == "LONG"
                            else pivot["price"] < reference["price"]
                        )
                    ]
                    if not corrections:
                        continue
                    correction = corrections[-1]

                    signal_index = second["end"]
                    if signal_index <= 0:
                        continue
                    slope9 = ema9[signal_index] - ema9[signal_index - 1]
                    slope18 = ema18[signal_index] - ema18[signal_index - 1]
                    slopes_valid = (
                        slope9 >= 0 and slope18 >= 0
                        if direction == "LONG"
                        else slope9 <= 0 and slope18 <= 0
                    )
                    if not slopes_valid:
                        continue

                    signal = rows[signal_index]
                    # Explicit final-side confirmation: the SECOND_BREAK signal
                    # candle must close beyond BOTH EMAs, not merely cross one.
                    signal_close = float(signal["close"])
                    if direction == "LONG":
                        if not (signal_close > ema9[signal_index] and signal_close > ema18[signal_index]):
                            continue
                    else:
                        if not (signal_close < ema9[signal_index] and signal_close < ema18[signal_index]):
                            continue

                    candidates.append({
                        "signal_time": int(signal["time"]),
                        "direction": direction,
                        "price": float(signal["close"]),
                        "model": STRATEGY_MODEL,
                        "pa": [
                            "FIRST_BREAK", "RECLAIM",
                            "HL" if direction == "LONG" else "LH",
                            "SECOND_BREAK",
                        ],
                        "first_break_time": int(rows[first["start"]]["time"]),
                        "first_break_end_time": int(rows[first["end"]]["time"]),
                        "reclaim_time": int(rows[reclaim["start"]]["time"]),
                        "reclaim_end_time": int(rows[reclaim["end"]]["time"]),
                        "second_break_start_time": int(rows[second["start"]]["time"]),
                        "ema9": float(ema9[signal_index]),
                        "ema18": float(ema18[signal_index]),
                        "ema9_slope": float(slope9),
                        "ema18_slope": float(slope18),
                        "reference_pivot_price": float(reference["price"]),
                        "correction_pivot_price": float(correction["price"]),
                        "correction_pivot_range": float(correction["range"]),
                        "correction_pivot_time": int(correction["time"]),
                        "correction_pivot_confirmed_time": int(correction["confirmed_time"]),
                    })

    by_signal_time = {}
    for candidate in candidates:
        key = candidate["signal_time"]
        existing = by_signal_time.get(key)
        rank = (
            candidate["first_break_time"],
            candidate["correction_pivot_confirmed_time"],
        )
        if existing is None or rank > (
            existing["first_break_time"],
            existing["correction_pivot_confirmed_time"],
        ):
            by_signal_time[key] = candidate

    ordered = [by_signal_time[key] for key in sorted(by_signal_time)]
    accepted = []
    last_signal_time = -1
    for setup in ordered:
        if setup["first_break_time"] <= last_signal_time:
            continue
        accepted.append(setup)
        last_signal_time = setup["signal_time"]
    return accepted


def find_latest_setup(h4_rows, h1_rows, m15_rows, d1_rows=None, as_of_ts=None):
    """Return a setup only when the latest fully closed M15 candle completes it.

    Legacy higher-timeframe parameters remain for call compatibility but are
    deliberately ignored: they are not filters or signal dependencies.
    """
    del h4_rows, h1_rows, d1_rows
    rows = _normalize_rows(m15_rows)
    if not rows:
        return None
    boundary = _normalize_timestamp(as_of_ts) if as_of_ts is not None else rows[-1]["time"]
    closed_rows = _closed_at(rows, M15_SECONDS, boundary)
    if not closed_rows:
        return None
    setups = _detect_setups(closed_rows)
    if not setups or setups[-1]["signal_time"] != closed_rows[-1]["time"]:
        return None
    return setups[-1]


def find_historical_setups(h4_rows, h1_rows, m15_rows, d1_rows=None):
    """Chronological M15-only replay. Exclude the final still-forming M15 candle."""
    del h4_rows, h1_rows, d1_rows
    rows = _normalize_rows(m15_rows)
    closed_rows = rows[:-1] if len(rows) > 1 else []
    return _detect_setups(closed_rows)


def build_entry(setup, m1_rows):
    """Use the first available M1 OPEN at or after the M15 signal close.

    More than one missing M1 interval is incomplete market data, not permission
    to enter much later at an unrelated price.
    """
    if not setup:
        return None
    try:
        signal_close_time = _normalize_timestamp(setup["signal_time"]) + M15_SECONDS
    except (KeyError, TypeError, ValueError, OverflowError):
        return None

    for candle in _normalize_rows(m1_rows):
        if candle["time"] < signal_close_time:
            continue
        if candle["time"] > signal_close_time + M1_SECONDS:
            return None
        return {
            "time": int(candle["time"]),
            "price": float(candle["open"]),
            "entry_mode": "FIRST_M1_OPEN_AFTER_M15_CLOSE",
            "signal_close_time": signal_close_time,
        }
    return None


def choose_structural_sl(h1_rows, m15_rows, setup, symbol=None, entry_price=None):
    """Return the exact pivot-based SL; minimum-distance checks are separate.

    LONG: HL pivot low minus 10% of that pivot candle's range.
    SHORT: LH pivot high plus 10% of that pivot candle's range.
    BTC/ETH minimum-distance rules are enforced by main.py and the MEXC
    adapter. This function never moves the stop away from the specified pivot.
    """
    del h1_rows, m15_rows, symbol
    if not setup:
        return None
    direction = str(setup.get("direction", "")).upper()
    if direction not in ("LONG", "SHORT"):
        return None
    try:
        pivot = float(setup["correction_pivot_price"])
        pivot_range = float(setup["correction_pivot_range"])
        reference_entry = float(
            entry_price if entry_price is not None else setup["price"]
        )
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(x) for x in (pivot, pivot_range, reference_entry)) or pivot <= 0 or pivot_range <= 0 or reference_entry <= 0:
        return None

    buffer = 0.10 * pivot_range
    if direction == "LONG":
        stop = pivot - buffer
        if stop <= 0 or stop >= reference_entry:
            return None
    else:
        stop = pivot + buffer
        if stop <= reference_entry:
            return None

    return float(stop)


def planned_trade(h1_rows, m15_rows, setup, entry_price, sl):
    """Choose nearest confirmed M15 structure target with at least 1R.

    The target is an RR feasibility reference and dashboard value, not a MEXC
    take-profit order. Trade management remains initial SL, +0.5R protection
    and +0.7R M1 swing trailing.
    """
    del h1_rows
    if not setup or entry_price is None or sl is None:
        return None
    direction = str(setup.get("direction", "")).upper()
    if direction not in ("LONG", "SHORT"):
        return None
    try:
        signal_time = _normalize_timestamp(setup["signal_time"])
        entry = float(entry_price)
        stop = float(sl)
    except (KeyError, TypeError, ValueError):
        return None
    risk = abs(entry - stop)
    if (
        not all(math.isfinite(x) for x in (entry, stop, risk))
        or entry <= 0 or stop <= 0 or risk <= 0
        or (direction == "LONG" and stop >= entry)
        or (direction == "SHORT" and stop <= entry)
    ):
        return None

    m15_before = _closed_at(m15_rows, M15_SECONDS, signal_time + M15_SECONDS)
    target_side = "high" if direction == "LONG" else "low"
    pivots = _confirmed_pivots(m15_before, target_side)

    if direction == "LONG":
        valid = [
            pivot for pivot in pivots
            if pivot["price"] > entry and (pivot["price"] - entry) >= risk
        ]
        if not valid:
            return None
        target_pivot = min(valid, key=lambda pivot: pivot["price"])
        reward = target_pivot["price"] - entry
    else:
        valid = [
            pivot for pivot in pivots
            if pivot["price"] < entry and (entry - pivot["price"]) >= risk
        ]
        if not valid:
            return None
        target_pivot = max(valid, key=lambda pivot: pivot["price"])
        reward = entry - target_pivot["price"]

    return {
        "target": float(target_pivot["price"]),
        "rr": float(reward / risk),
        "target_tf": "M15",
        "target_time": int(target_pivot["time"]),
    }
