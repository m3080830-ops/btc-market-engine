# ============================================================
# BTC MARKET ENGINE - MULTI-TIMEFRAME ENTRY STRATEGY
#
# H4 = market context / directional bias
# H1 = setup location + reaction
# M15 = entry trigger
#
# Two models:
# 1) TREND: H4 bias + H1 EMA/level reaction + M15 confirmation
# 2) RANGE: disabled for live entry generation; TREND is the only tradable regime
#
# Important: H4 is a bias, not a second "checkbox wall".  A neutral H4
# does not kill a valid H1 range setup.  M15 is a trigger, not a full
# second strategy.
# ============================================================

MIN_RR = 1.0
TREND_EMA_GAP_ATR = 0.08
LEVEL_ATR_TOLERANCE = 0.35
H1_REACTION_ATR_TOLERANCE = 0.45
PA_BODY_RATIO = 0.55
COOLDOWN_CANDLES = 4


def _ema(values, period):
    if not values:
        return []
    k = 2.0 / (period + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def _atr(rows, period=14):
    if not rows:
        return []
    tr = []
    prev = rows[0]["close"]
    for r in rows:
        tr.append(max(
            r["high"] - r["low"],
            abs(r["high"] - prev),
            abs(r["low"] - prev)
        ))
        prev = r["close"]
    out = []
    for i in range(len(tr)):
        start = max(0, i - period + 1)
        out.append(sum(tr[start:i + 1]) / (i - start + 1))
    return out


def _normalize_timestamp(value):
    """Normalize MEXC timestamps to Unix seconds (accept seconds or milliseconds)."""
    ts = int(value)
    while abs(ts) >= 100_000_000_000:
        ts //= 1000
    return ts


def _normalize_rows(rows):
    """Copy candles and normalize their time field without mutating caller data."""
    if not rows:
        return []
    normalized = []
    for row in rows:
        candle = dict(row)
        if "time" in candle:
            candle["time"] = _normalize_timestamp(candle["time"])
        normalized.append(candle)
    return normalized


def _closed(rows):
    return rows[:-1] if len(rows) > 1 else []


def _closed_at(rows, timeframe_seconds, as_of_ts):
    """Select only candles whose full interval has elapsed by as_of_ts."""
    if not rows or as_of_ts is None:
        return []
    cutoff, step = _normalize_timestamp(as_of_ts), int(timeframe_seconds)
    normalized = _normalize_rows(rows)
    return [row for row in normalized if int(row["time"]) + step <= cutoff]


def _body(c):
    return abs(c["close"] - c["open"])


def _range(c):
    return max(c["high"] - c["low"], 1e-9)


def _trend_structure(rows, direction, lookback=12):
    if len(rows) < lookback:
        return False
    r = rows[-lookback:]
    if direction == "LONG":
        return r[-1]["high"] > r[0]["high"] and r[-1]["low"] > r[0]["low"]
    return r[-1]["high"] < r[0]["high"] and r[-1]["low"] < r[0]["low"]


def _context_at(rows, ts):
    # Return candles up to the signal time. The timeframe-specific
    # context functions apply _closed() themselves, so we do not remove
    # the last candle here (avoids dropping two candles in history mode).
    cutoff = _normalize_timestamp(ts)
    return [x for x in _normalize_rows(rows) if x["time"] <= cutoff]


def _h4_context(h4_rows, rows_are_closed=False):
    r = list(h4_rows) if rows_are_closed else _closed(h4_rows)
    if len(r) < 120:
        return {"regime": "NEUTRAL", "bias": None}

    closes = [x["close"] for x in r]
    e9 = _ema(closes, 9)
    e18 = _ema(closes, 18)
    e50 = _ema(closes, 50)
    e100 = _ema(closes, 100)
    av = _atr(r, 14)
    i = len(r) - 1
    a = av[i]

    long_strong = (
        e9[i] > e18[i] > e50[i] > e100[i]
        and e9[i] > e9[i - 3]
        and e18[i] > e18[i - 3]
        and (e9[i] - e18[i]) > a * TREND_EMA_GAP_ATR
        and _trend_structure(r, "LONG")
    )
    short_strong = (
        e9[i] < e18[i] < e50[i] < e100[i]
        and e9[i] < e9[i - 3]
        and e18[i] < e18[i - 3]
        and (e18[i] - e9[i]) > a * TREND_EMA_GAP_ATR
        and _trend_structure(r, "SHORT")
    )

    if long_strong:
        return {"regime": "TREND", "bias": "LONG", "strength": "STRONG"}
    if short_strong:
        return {"regime": "TREND", "bias": "SHORT", "strength": "STRONG"}

    # Soft directional regime: preserve weak trends even when fast EMAs
    # temporarily cross during a pullback. EMA structure, slopes, price
    # position, and recent swing structure are considered together.
    rising_price = r[i]["close"] > r[i - 3]["close"]
    falling_price = r[i]["close"] < r[i - 3]["close"]
    long_structure = _trend_structure(r, "LONG", lookback=8)
    short_structure = _trend_structure(r, "SHORT", lookback=8)
    slow_bearish = (
        e50[i] < e100[i]
        and e100[i] <= e100[i - 3]
    )
    slow_bullish = (
        e50[i] > e100[i]
        and e100[i] >= e100[i - 3]
    )

    long_bias = (
        (e9[i] > e18[i] and e9[i] >= e9[i - 3]
         and (r[i]["close"] >= e50[i] or (rising_price and long_structure)))
        or (slow_bullish and r[i]["close"] > e50[i]
            and (rising_price or long_structure))
    ) and not (falling_price and short_structure and r[i]["close"] < e50[i])

    short_bias = (
        (e9[i] < e18[i] and e9[i] <= e9[i - 3]
         and (r[i]["close"] <= e50[i] or (falling_price and short_structure)))
        or (slow_bearish and r[i]["close"] < e50[i]
            and (falling_price or short_structure))
    ) and not (rising_price and long_structure and r[i]["close"] > e50[i])

    if long_bias and not short_bias:
        return {"regime": "BIAS", "bias": "LONG", "strength": "SOFT"}
    if short_bias and not long_bias:
        return {"regime": "BIAS", "bias": "SHORT", "strength": "SOFT"}

    return {"regime": "NEUTRAL", "bias": None, "strength": "NEUTRAL"}


def _ema_state(rows):
    closes = [x["close"] for x in rows]
    return (
        _ema(closes, 9),
        _ema(closes, 18),
        _ema(closes, 50),
        _ema(closes, 100),
        _atr(rows, 14)
    )


def _m15_consolidation_state(rows, end_index=None):
    """
    Classify the eight fully closed M15 candles ending at end_index.
    Strict: compact range AND nearly flat EMA50.
    Loose: compact range only, used to identify a broader compression zone.
    """
    if end_index is None:
        end_index = len(rows) - 1
    if end_index < 7 or end_index >= len(rows):
        return {"strict": False, "loose": False}

    window = rows[end_index - 7:end_index + 1]
    atr_values = _atr(rows[:end_index + 1], 14)
    atr14 = atr_values[-1]
    if atr14 <= 0:
        return {"strict": False, "loose": False}

    closes = [row["close"] for row in rows[:end_index + 1]]
    ema50 = _ema(closes, 50)
    compact_range = max(row["high"] for row in window) - min(
        row["low"] for row in window
    )
    ema_flat = abs(ema50[-1] - ema50[-5]) <= 0.15 * atr14

    return {
        "strict": compact_range <= 2.5 * atr14 and ema_flat,
        "loose": compact_range <= 3.0 * atr14,
        "range_high": max(row["high"] for row in window),
        "range_low": min(row["low"] for row in window),
        "atr14": atr14,
        "ema50": ema50[-1],
    }


def _lower_timeframe_regime_state(h1_rows, m15_rows):
    """
    Deterministic H1/M15 regime confirmation. Callers must pass candles that
    are fully closed at the decision boundary. This helper never reads beyond
    the supplied prefixes.
    """
    h1, m15 = list(h1_rows or []), list(m15_rows or [])
    result = {
        "state": "TRANSITION", "direction": None, "range_like": False,
        "h1_aligned": False, "m15_aligned": False,
        "m15_compression": False,
    }
    if len(h1) < 60 or len(m15) < 60:
        return result

    h1_e9, h1_e18, h1_e50, h1_e100, h1_atr = _ema_state(h1)
    m15_e9, m15_e18, m15_e50, m15_e100, m15_atr = _ema_state(m15)
    # Defensive compatibility for callers/tests that inject shortened
    # indicator arrays: an incomplete indicator set is ambiguous, not a regime.
    if min(map(len, (h1_e9, h1_e18, h1_e50, h1_e100, h1_atr))) < len(h1):
        return result
    if min(map(len, (m15_e9, m15_e18, m15_e50, m15_e100, m15_atr))) < len(m15):
        return result
    hi, mi = len(h1) - 1, len(m15) - 1
    ah, am = h1_atr[hi], m15_atr[mi]
    if ah <= 0 or am <= 0:
        return result

    h1_long = (
        h1_e9[hi] > h1_e18[hi] > h1_e50[hi]
        and h1[hi]["close"] > h1_e50[hi]
        and h1_e18[hi] > h1_e18[max(0, hi - 3)]
        and _trend_structure(h1, "LONG", lookback=8)
    )
    h1_short = (
        h1_e9[hi] < h1_e18[hi] < h1_e50[hi]
        and h1[hi]["close"] < h1_e50[hi]
        and h1_e18[hi] < h1_e18[max(0, hi - 3)]
        and _trend_structure(h1, "SHORT", lookback=8)
    )
    m15_long = (
        m15_e9[mi] > m15_e18[mi]
        and m15[mi]["close"] > m15_e18[mi]
        and m15_e18[mi] > m15_e18[max(0, mi - 4)]
    )
    m15_short = (
        m15_e9[mi] < m15_e18[mi]
        and m15[mi]["close"] < m15_e18[mi]
        and m15_e18[mi] < m15_e18[max(0, mi - 4)]
    )
    h1_direction = "LONG" if h1_long else "SHORT" if h1_short else None
    m15_direction = "LONG" if m15_long else "SHORT" if m15_short else None
    aligned = h1_direction is not None and h1_direction == m15_direction

    compression = _m15_consolidation_state(m15, mi).get("strict", False)
    h1_fast_flat = (
        abs(h1_e9[hi] - h1_e18[hi]) <= 0.20 * ah
        and abs(h1_e18[hi] - h1_e18[max(0, hi - 3)]) <= 0.18 * ah
        and abs(h1_e50[hi] - h1_e50[max(0, hi - 3)]) <= 0.14 * ah
    )
    m15_fast_flat = (
        abs(m15_e9[mi] - m15_e18[mi]) <= 0.20 * am
        and abs(m15_e18[mi] - m15_e18[max(0, mi - 4)]) <= 0.20 * am
    )
    h1_window = h1[-24:]
    h1_width = max(x["high"] for x in h1_window) - min(x["low"] for x in h1_window)
    path_length = sum(
        abs(h1_window[j]["close"] - h1_window[j - 1]["close"])
        for j in range(1, len(h1_window))
    )
    displacement = abs(h1_window[-1]["close"] - h1_window[0]["close"])
    path_efficiency = displacement / path_length if path_length > 0 else 0.0
    no_recent_structure = (
        not _trend_structure(h1, "LONG", lookback=8)
        and not _trend_structure(h1, "SHORT", lookback=8)
    )
    # A wide, low-efficiency H1 path is not a calm range: it is a
    # whipsaw/rotation regime in which fading either edge is unreliable.
    unstable_rotation = h1_width >= 4.5 * ah and path_efficiency < 0.35
    broad_rotation = (
        h1_fast_flat and m15_fast_flat and no_recent_structure
        and 3.0 * ah <= h1_width < 4.5 * ah
        and path_efficiency < 0.45
    )
    range_like = bool((compression or broad_rotation) and not unstable_rotation)

    result.update({
        "direction": h1_direction if aligned else None,
        "h1_aligned": h1_direction is not None,
        "m15_aligned": m15_direction is not None,
        "m15_compression": bool(compression),
        "range_like": range_like,
    })
    if unstable_rotation:
        result["state"] = "TRANSITION"
        result["direction"] = None
    elif range_like:
        result["state"] = "RANGE"
    elif aligned:
        result["state"] = "TREND"
        result["direction"] = h1_direction
    return result


def _m15_range_to_trend_confirmed(rows, signal_index, direction, state):
    """
    Confirm RANGE -> TREND by either:
    (1) a prior breakout followed by a retest on the signal candle, or
    (2) a decisive breakout on the signal candle itself.

    All measurements use candles closed no later than signal_index.
    """
    if signal_index < 9 or not state.get("range_high") or not state.get("range_low"):
        return False

    # Eight completed candles immediately before the signal define the
    # compression boundary. The signal candle is deliberately excluded.
    base = rows[signal_index - 8:signal_index]
    if len(base) != 8:
        return False
    range_high = max(row["high"] for row in base)
    range_low = min(row["low"] for row in base)
    atr_values = _atr(rows[:signal_index], 14)
    atr14 = atr_values[-1] if atr_values else 0
    if atr14 <= 0:
        return False

    signal = rows[signal_index]
    closes = [row["close"] for row in rows[:signal_index + 1]]
    e9, e18 = _ema(closes, 9), _ema(closes, 18)
    if not _m15_fast_ema_confirms(signal, direction, e9[-1], e18[-1]):
        return False

    pa = price_action(signal, rows[:signal_index], direction)
    opposite = "SHORT" if direction == "LONG" else "LONG"
    opposite_pa = price_action(signal, rows[:signal_index], opposite)
    if opposite_pa["ok"] and opposite_pa["signals"]:
        return False

    # New path: the signal candle itself closes beyond the prior compression.
    # Require a genuine impulse or micro-BOS and cap extension from EMA18 to
    # avoid buying/selling the exhausted end of an oversized candle.
    breaks_now = (
        signal["close"] > range_high if direction == "LONG"
        else signal["close"] < range_low
    )
    if breaks_now:
        extension = abs(signal["close"] - e18[-1])
        if extension > 0.80 * atr14:
            return False
        return bool({"IMPULSE", "MICRO_BOS"} & set(pa.get("signals", [])))

    # Existing path retained: earlier breakout within four candles, followed
    # by a signal-candle retest and directional PA.
    breakout = None
    for j in range(signal_index - 1, signal_index - 5, -1):
        if j < 0:
            continue
        candle = rows[j]
        if direction == "LONG" and candle["close"] > range_high:
            breakout = range_high
            break
        if direction == "SHORT" and candle["close"] < range_low:
            breakout = range_low
            break
    if breakout is None:
        return False

    tolerance = max(atr14 * 0.25, _range(signal) * 0.15)
    if direction == "LONG":
        retested = signal["low"] <= breakout + tolerance
        held = signal["close"] > breakout
    else:
        retested = signal["high"] >= breakout - tolerance
        held = signal["close"] < breakout
    return bool(retested and held and pa["ok"])


def _m15_trend_consolidation_block(rows, signal_index, direction):
    """
    Block trend entries when the preceding eight closed M15 candles were in
    strict compression, unless the signal confirms a breakout/retest or a
    decisive breakout on the signal candle itself.
    """
    if signal_index < 8:
        return False
    prior_state = _m15_consolidation_state(rows, signal_index - 1)
    current_state = _m15_consolidation_state(rows, signal_index)
    if not prior_state["strict"] and not current_state["strict"]:
        return False
    state = prior_state if prior_state["strict"] else current_state
    return not _m15_range_to_trend_confirmed(rows, signal_index, direction, state)


def _m15_fast_ema_confirms(candle, direction, ema9_value, ema18_value):
    """
    Require a completed M15 close beyond BOTH fast EMAs in trade direction.
    Wicks through the averages are not confirmation; the candle must close
    on the correct side of EMA9 and EMA18. This is shared by TREND and RANGE.
    """
    try:
        close = float(candle["close"])
        ema9 = float(ema9_value)
        ema18 = float(ema18_value)
    except (KeyError, TypeError, ValueError):
        return False

    if direction == "SHORT":
        return close < ema9 and close < ema18
    if direction == "LONG":
        return close > ema9 and close > ema18
    return False


def _swing_levels(rows, lookback=50):
    r = rows[-lookback:]
    supports = []
    resistances = []
    for i in range(2, len(r) - 2):
        if (
            r[i]["low"] < r[i-1]["low"]
            and r[i]["low"] < r[i-2]["low"]
            and r[i]["low"] < r[i+1]["low"]
            and r[i]["low"] < r[i+2]["low"]
        ):
            supports.append(r[i]["low"])
        if (
            r[i]["high"] > r[i-1]["high"]
            and r[i]["high"] > r[i-2]["high"]
            and r[i]["high"] > r[i+1]["high"]
            and r[i]["high"] > r[i+2]["high"]
        ):
            resistances.append(r[i]["high"])
    return supports, resistances


def price_action(candle, prev_rows, direction):
    if not prev_rows:
        return {"ok": False, "signals": []}

    prev = prev_rows[-1]
    body = _body(candle)
    rng = _range(candle)
    upper = candle["high"] - max(candle["open"], candle["close"])
    lower = min(candle["open"], candle["close"]) - candle["low"]
    signals = []

    if direction == "LONG":
        if lower >= max(body * 1.2, rng * 0.35) and candle["close"] > candle["open"]:
            signals.append("REJECTION")
    else:
        if upper >= max(body * 1.2, rng * 0.35) and candle["close"] < candle["open"]:
            signals.append("REJECTION")

    if direction == "LONG":
        engulf = (
            prev["close"] < prev["open"]
            and candle["close"] > candle["open"]
            and candle["open"] <= prev["close"]
            and candle["close"] >= prev["open"]
        )
    else:
        engulf = (
            prev["close"] > prev["open"]
            and candle["close"] < candle["open"]
            and candle["open"] >= prev["close"]
            and candle["close"] <= prev["open"]
        )
    if engulf:
        signals.append("ENGULFING")

    if body / rng >= PA_BODY_RATIO:
        if direction == "LONG" and candle["close"] > candle["open"] and candle["close"] >= candle["high"] - rng * 0.2:
            signals.append("IMPULSE")
        if direction == "SHORT" and candle["close"] < candle["open"] and candle["close"] <= candle["low"] + rng * 0.2:
            signals.append("IMPULSE")

    highs = [x["high"] for x in prev_rows[-5:]]
    lows = [x["low"] for x in prev_rows[-5:]]
    if direction == "LONG" and candle["low"] < min(lows) and candle["close"] > min(lows):
        signals.append("SWEEP")
    if direction == "SHORT" and candle["high"] > max(highs) and candle["close"] < max(highs):
        signals.append("SWEEP")

    highs3 = [x["high"] for x in prev_rows[-3:]]
    lows3 = [x["low"] for x in prev_rows[-3:]]
    if direction == "LONG" and candle["close"] > max(highs3):
        signals.append("MICRO_BOS")
    if direction == "SHORT" and candle["close"] < min(lows3):
        signals.append("MICRO_BOS")

    return {"ok": bool(signals), "signals": signals}


def _h1_reaction(h1_rows, direction):
    # Callers pass closed H1 candles; preserve the newest completed retest.
    r = list(h1_rows)
    if len(r) < 60:
        return None

    e9, e18, e50, e100, av = _ema_state(r)
    i = len(r) - 1
    c = r[i]
    a = av[i]
    tolerance = a * H1_REACTION_ATR_TOLERANCE

    # Trend entries must retest an EMA zone, not chase an extended impulse.
    # EMA9/18 are fast pullback zones; EMA50 is a deeper trend retest.
    ema_candidates = [
        ("EMA9_18", (e9[i] + e18[i]) / 2.0),
        ("EMA50", e50[i]),
    ]
    touched = [
        (name, value) for name, value in ema_candidates
        if c["low"] <= value + tolerance and c["high"] >= value - tolerance
    ]
    if not touched:
        return None

    # Prefer the EMA closest to the candle close among zones actually touched.
    level_type, level = min(touched, key=lambda item: abs(c["close"] - item[1]))

    if direction == "LONG":
        # Price must reclaim/hold the retested EMA and show bullish PA.
        if c["close"] <= level:
            return None
    else:
        # Price must reject/hold below the retested EMA and show bearish PA.
        if c["close"] >= level:
            return None

    pa = price_action(c, r[:-1], direction)
    if not pa["ok"]:
        return None

    # Do not require an ideal upper-wick candle for a valid SHORT retest.
    # The separate H1 bullish-reaction veto below blocks SHORTs when buyers
    # have clearly defended the low of the latest completed H1 candle.

    return {
        "signal_time": c["time"],
        "direction": direction,
        "price": c["close"],
        "pa": pa["signals"],
        "ema9": e9[i],
        "ema18": e18[i],
        "ema50": e50[i],
        "ema100": e100[i],
        "level_type": level_type,
        "level": level,
    }



def _h1_counter_reaction_veto(h1_rows, direction):
    """
    Symmetric H1 protection using the latest fully closed candle only.
    SHORT is vetoed by a strong recovery from the low (buyers defended it).
    LONG is vetoed by a strong rejection from the high (sellers defended it).
    Candle colour is irrelevant; wick and close location describe the reaction.
    """
    if not h1_rows or direction not in ("LONG", "SHORT"):
        return False
    c = h1_rows[-1]
    rng = _range(c)
    if rng <= 0:
        return False
    body = _body(c)
    if direction == "SHORT":
        lower_wick = min(c["open"], c["close"]) - c["low"]
        recovered_from_low = c["close"] >= c["low"] + rng * 0.55
        return lower_wick >= max(body * 1.5, rng * 0.45) and recovered_from_low

    upper_wick = c["high"] - max(c["open"], c["close"])
    rejected_from_high = c["close"] <= c["high"] - rng * 0.55
    return upper_wick >= max(body * 1.5, rng * 0.45) and rejected_from_high


def _h1_opposing_reaction_veto(h1_rows, direction):
    """Backward-compatible alias; vetoes bullish reaction for SHORT and bearish for LONG."""
    return _h1_counter_reaction_veto(h1_rows, direction)


def _h1_bullish_reaction_veto(h1_rows):
    """SHORT-only compatibility wrapper: veto a bullish defence from the low."""
    return _h1_counter_reaction_veto(h1_rows, "SHORT")


def _h1_bearish_reaction_veto(h1_rows):
    """LONG-only wrapper: veto a bearish rejection from the high."""
    return _h1_counter_reaction_veto(h1_rows, "LONG")


def _h1_range_reaction(h1_rows):
    # Callers pass closed H1 candles; preserve the newest completed reaction.
    r = list(h1_rows)
    if len(r) < 60:
        return None

    e9, e18, e50, e100, av = _ema_state(r)
    i = len(r) - 1
    c = r[i]
    a = av[i]
    supports, resistances = _swing_levels(r, 60)

    window = r[-24:]
    window_high = max(row["high"] for row in window)
    window_low = min(row["low"] for row in window)
    window_width = window_high - window_low
    path_length = sum(
        abs(window[j]["close"] - window[j - 1]["close"])
        for j in range(1, len(window))
    )
    efficiency = (
        abs(window[-1]["close"] - window[0]["close"]) / path_length
        if path_length > 0 else 0.0
    )
    # Do not fade a broad, choppy H1 swing as if it were a stable range.
    if window_width >= 4.5 * a and efficiency < 0.35:
        return None
    location = (
        (c["close"] - window_low) / window_width
        if window_width > 0 else 0.5
    )

    if supports:
        support = min(supports, key=lambda x: abs(c["low"] - x))
        # Avoid buying after price has already traversed to the upper edge.
        # The mirrored SHORT rule below avoids selling at the lower edge.
        fresh_opposite_extreme = (
            c["high"] >= max(row["high"] for row in r[-13:-1]) - 0.10 * a
            if len(r) >= 13 else False
        )
        if (location <= 0.82 and not fresh_opposite_extreme
                and abs(c["low"] - support) <= a * LEVEL_ATR_TOLERANCE):
            pa = price_action(c, r[:-1], "LONG")
            if pa["ok"]:
                return {
                    "signal_time": c["time"],
                    "direction": "LONG",
                    "price": c["close"],
                    "model": "RANGE_SUPPORT_PA",
                    "level": support,
                    "pa": pa["signals"],
                    "ema9": e9[i],
                    "ema18": e18[i],
                    "ema50": e50[i],
                    "ema100": e100[i]
                }

    if resistances:
        resistance = min(resistances, key=lambda x: abs(c["high"] - x))
        fresh_opposite_extreme = (
            c["low"] <= min(row["low"] for row in r[-13:-1]) + 0.10 * a
            if len(r) >= 13 else False
        )
        if (location >= 0.18 and not fresh_opposite_extreme
                and abs(c["high"] - resistance) <= a * LEVEL_ATR_TOLERANCE):
            pa = price_action(c, r[:-1], "SHORT")
            if pa["ok"]:
                return {
                    "signal_time": c["time"],
                    "direction": "SHORT",
                    "price": c["close"],
                    "model": "RANGE_RESISTANCE_PA",
                    "level": resistance,
                    "pa": pa["signals"],
                    "ema9": e9[i],
                    "ema18": e18[i],
                    "ema50": e50[i],
                    "ema100": e100[i]
                }

    return None


def _trend_pullback_quality(rows, signal_index, direction, atr_value):
    """Reject serial counter-direction candles and high-path/low-progress M15 rotations."""
    if direction not in ("LONG", "SHORT") or signal_index < 5 or atr_value <= 0:
        return False
    prior = rows[max(0, signal_index - 5):signal_index]
    if len(prior) != 5:
        return False
    sign = 1.0 if direction == "LONG" else -1.0
    counter_candles = sum(
        1 for candle in prior
        if sign * (float(candle["close"]) - float(candle["open"])) < 0
    )
    if counter_candles >= 3:
        return False
    path = sum(abs(float(prior[j]["close"]) - float(prior[j - 1]["close"]))
               for j in range(1, len(prior)))
    progress = sign * (float(prior[-1]["close"]) - float(prior[0]["close"]))
    if path >= 1.5 * atr_value and progress <= 0.15 * atr_value:
        return False
    return True


def _m15_trigger(
    m15_rows,
    direction,
    after_time,
    anchor_low=None,
    anchor_high=None,
    max_bars=4,
    trend_mode=True
):
    """
    Confirm an H1 reaction with a closed M15 candle.

    after_time is the H1 candle's opening timestamp. The trigger window starts
    strictly after that H1 candle's close boundary and contains at most
    max_bars M15 candles. The M15 candle closing exactly at the H1 boundary
    is shared/overlapping context, not one of the post-H1 trigger candles.
    """
    r = list(m15_rows)
    if not r or max_bars <= 0:
        return None

    h1_close_time = int(after_time) + 3600
    window_end = h1_close_time + int(max_bars) * 900
    candidates = [
        candle for candle in r
        if h1_close_time < int(candle["time"]) + 900 <= window_end
    ]
    if not candidates:
        return None

    e9, e18, e50, e100, av = _ema_state(r)
    index_by_time = {int(candle["time"]): i for i, candle in enumerate(r)}

    # Identify completed M15 candles in this bounded window that retested
    # the H1 anchor. A later candle may confirm continuation after that retest.
    touch_indices = set()
    if anchor_low is not None and anchor_high is not None:
        for candle in candidates:
            idx = index_by_time[int(candle["time"])]
            tolerance = max(av[idx] * 0.60, _range(candle) * 0.25)
            if (candle["low"] <= anchor_high + tolerance
                    and candle["high"] >= anchor_low - tolerance):
                touch_indices.add(idx)

    # Live execution prefers the freshest qualifying candle in the allowed window.
    for c in reversed(candidates):
        i = index_by_time[int(c["time"])]
        a = av[i]
        prev = r[:i]
        touches_now = (anchor_low is None or anchor_high is None or i in touch_indices)
        prior_touch = any(touch_index < i for touch_index in touch_indices)

        if not (touches_now or prior_touch):
            continue

        if not _m15_fast_ema_confirms(c, direction, e9[i], e18[i]):
            continue

        # Reject intertwined fast averages in noise. This uses absolute
        # separation plus directional ordering, so LONG/SHORT are exact mirrors.
        if a <= 0:
            continue
        min_fast_gap = max(a * 0.06, abs(float(c["close"])) * 0.0001)
        fast_gap = e9[i] - e18[i]
        if direction not in ("LONG", "SHORT") or abs(fast_gap) < min_fast_gap:
            continue

        # Keep trend entries close to the retested fast EMA zone; do not chase.
        if (trend_mode and anchor_low is not None and anchor_high is not None
                and abs(c["close"] - e18[i]) > 0.65 * a):
            continue
        if trend_mode and not _trend_pullback_quality(r, i, direction, a):
            continue
        # Avoid applying consolidation/compression as a duplicate hard veto;
        # confirmed opposing M15 structure (Variant C) remains the safeguard.
        pa = price_action(c, prev, direction)
        opposite = "SHORT" if direction == "LONG" else "LONG"
        opposite_pa = price_action(c, prev, opposite)
        if opposite_pa["ok"] and opposite_pa["signals"]:
            return None
        # TREND needs a directional PA event, not EMA positioning alone.
        if trend_mode and not (pa.get("ok") and pa.get("signals")):
            continue

        return {
            "signal_time": c["time"],
            "direction": direction,
            "price": c["close"],
            "model": "TREND_H4_H1_M15" if direction else "M15_TRIGGER",
            "pa": pa.get("signals", []),
            "ema9": e9[i],
            "ema18": e18[i],
            "ema50": e50[i],
            "ema100": e100[i]
        }

    return None


def _find_h1_setup_before(h1_rows, m15_signal_time, direction, rows_are_closed=False):
    """
    Find a recent H1 reaction using only candles fully closed by the M15
    signal candle's close boundary. rows_are_closed is retained for API
    compatibility; the timestamp boundary is enforced in both modes.
    """
    m15_close_time = int(m15_signal_time) + 900
    r = _closed_at(h1_rows, 3600, m15_close_time)
    if len(r) < 60:
        return None

    # Search the latest three eligible H1 prefixes, rejecting a reaction
    # invalidated by a later completed H1 candle.
    for end in range(len(r), max(len(r) - 3, 60), -1):
        prefix = r[:end]
        reaction = _h1_reaction(prefix, direction)
        if not reaction:
            continue

        reaction_idx = next(
            (j for j, candle in enumerate(r)
             if int(candle["time"]) == int(reaction["signal_time"])),
            None
        )
        if reaction_idx is None:
            continue

        later = r[reaction_idx + 1:]
        invalidated = False
        atr_values = _atr(r, 14)
        reaction_atr = atr_values[reaction_idx]
        for candle in later:
            body = _body(candle)
            candle_range = _range(candle)
            if direction == "SHORT":
                strong_bullish = (
                    candle["close"] > candle["open"]
                    and body / candle_range >= 0.55
                    and candle["close"] > reaction["level"] + reaction_atr * 0.15
                )
                if strong_bullish:
                    invalidated = True
                    break
            else:
                strong_bearish = (
                    candle["close"] < candle["open"]
                    and body / candle_range >= 0.55
                    and candle["close"] < reaction["level"] - reaction_atr * 0.15
                )
                if strong_bearish:
                    invalidated = True
                    break

        if not invalidated:
            return reaction
    return None


def _d1_ema50_conflict(d1_rows, direction, price, signal_time, rows_are_closed=False):
    """
    Protect trend entries around D1 EMA50.
    Require a completed daily candle to confirm a break through EMA50 before
    taking a trade on the opposite side while price is still near that level.
    """
    if not d1_rows:
        return False

    daily = list(d1_rows) if rows_are_closed else _closed(_context_at(d1_rows, signal_time))
    if len(daily) < 55:
        return False

    closes = [x["close"] for x in daily]
    e50 = _ema(closes, 50)
    av = _atr(daily, 14)
    i = len(daily) - 1
    ema50 = e50[i]
    atr_d1 = av[i]
    if atr_d1 <= 0 or abs(price - ema50) > atr_d1 * 0.35:
        return False

    # Near the D1 EMA50, do not short while D1 still closes above it,
    # and do not long while D1 still closes below it.
    if direction == "SHORT" and daily[i]["close"] > ema50:
        return True
    if direction == "LONG" and daily[i]["close"] < ema50:
        return True
    return False


def _trend_signal(h4_rows, h1_rows, m15_rows, d1_rows=None, rows_are_closed=False, diagnostics=None, filter_profile="strict"):
    h4 = _h4_context(h4_rows, rows_are_closed=rows_are_closed)
    if h4["bias"] is None:
        return None
    direction = h4["bias"]
    h1_closed = list(h1_rows) if rows_are_closed else _closed(h1_rows)
    r15 = list(m15_rows) if rows_are_closed else _closed(m15_rows)
    lower_regime = _lower_timeframe_regime_state(h1_closed, r15)
    # A compact M15 range or broad, flat H1 rotation invalidates a stale H4
    # directional bias. A SOFT H4 bias additionally needs H1 and M15 agreement.
    if lower_regime["range_like"]:
        return None
    if h4.get("strength") == "SOFT" and not (
        lower_regime["state"] == "TREND"
        and lower_regime.get("direction") == direction
    ):
        return None
    # One strong H1 reaction against the intended direction vetoes the setup:
    # lower-wick buyer defence blocks SHORT; upper-wick seller rejection blocks LONG.
    # Never inspect the still-forming H1 candle.
    if _h1_counter_reaction_veto(h1_closed, direction):
        return None
    if len(r15) < 110:
        return None
    h1_setup = _find_h1_setup_before(h1_rows, r15[-1]["time"], direction, rows_are_closed=rows_are_closed)
    if not h1_setup:
        return _trend_continuation_signal(h1_closed, r15, direction, d1_rows, rows_are_closed=rows_are_closed, diagnostics=diagnostics, filter_profile=filter_profile)
    if h1_setup.get("level_type") == "EMA9_18":
        anchor_low, anchor_high = min(h1_setup["ema9"], h1_setup["ema18"]), max(h1_setup["ema9"], h1_setup["ema18"])
    elif h1_setup.get("level_type") == "EMA50":
        anchor_low = anchor_high = h1_setup["ema50"]
    else:
        level = h1_setup.get("level")
        if level is None: return None
        anchor_low = anchor_high = level
    trigger = _m15_trigger(r15, direction, h1_setup["signal_time"], anchor_low=anchor_low, anchor_high=anchor_high, max_bars=6)
    if not trigger:
        return _trend_continuation_signal(h1_closed, r15, direction, d1_rows, rows_are_closed=rows_are_closed, diagnostics=diagnostics, filter_profile=filter_profile)
    # D1 EMA50 remains diagnostic-only on this experimental branch.
    trigger["model"] = "TREND_H4_H1_M15"
    trigger["h4_bias"] = direction
    trigger["h4_strength"] = h4["strength"]
    trigger["h1_signal_time"] = h1_setup["signal_time"]
    trigger["h1_pa"] = h1_setup["pa"]
    trigger["h1_level_type"] = h1_setup.get("level_type", "EMA9_18")
    return trigger
def _range_signal(h4_rows, h1_rows, m15_rows, rows_are_closed=False):
    h4 = _h4_context(h4_rows, rows_are_closed=rows_are_closed)
    h1 = list(h1_rows) if rows_are_closed else _closed(h1_rows)
    if len(h1) < 60: return None
    r15 = list(m15_rows) if rows_are_closed else _closed(m15_rows)
    if len(r15) < 60: return None
    lower_regime = _lower_timeframe_regime_state(h1, r15)
    # RANGE entries are permitted in neutral H4 only when lower timeframes
    # are not showing a directional trend. A stale SOFT H4 bias may be
    # overridden only by an objectively range-like lower-timeframe state.
    if h4.get("bias") is not None:
        if h4.get("strength") != "SOFT" or lower_regime["state"] != "RANGE":
            return None
    elif lower_regime["state"] == "TREND":
        return None
    h1_reaction = _h1_range_reaction(h1)
    if not h1_reaction: return None
    direction, level = h1_reaction["direction"], h1_reaction.get("level")
    if _h1_counter_reaction_veto(h1, direction):
        return None
    if level is None: return None
    trigger = _m15_trigger(r15, direction, h1_reaction["signal_time"], anchor_low=level, anchor_high=level, max_bars=4, trend_mode=False)
    if not trigger: return None
    trigger.update({"model":h1_reaction["model"],"h4_bias":h4.get("bias"),"h4_strength":h4.get("strength"),
        "h1_signal_time":h1_reaction["signal_time"],"h1_level":level,"h1_pa":h1_reaction["pa"]})
    return trigger


def _confirmed_structure_swings(rows, side):
    """Return confirmed two-left/two-right pivot indices and prices."""
    pivots = []
    for i in range(2, len(rows) - 2):
        value = rows[i][side]
        neighbours = [rows[j][side] for j in (i - 2, i - 1, i + 1, i + 2)]
        if (value < min(neighbours) if side == "low" else value > max(neighbours)):
            pivots.append((i, value))
    return pivots


def _swing_structure_state(rows, direction, min_atr_fraction=0.05, max_pivot_age=24):
    """
    Directional confirmed swing structure using closed candles only.
    LONG: last two confirmed highs and lows must both rise (HH + HL).
    SHORT: last two confirmed highs and lows must both fall (LH + LL).
    A same-side swing increment smaller than 0.05 * ATR(14) is micro-noise.
    Pivots require two right-hand candles, so they are usable only once those
    two candles are themselves fully closed and present in rows.
    """
    if direction not in ("LONG", "SHORT") or len(rows) < 30:
        return {"ok": False, "opposes": False, "reason": "insufficient_rows"}
    atr_values = _atr(rows, 14)
    atr_value = float(atr_values[-1]) if atr_values else 0.0
    if atr_value <= 0:
        return {"ok": False, "opposes": False, "reason": "invalid_atr"}
    last_close = abs(float(rows[-1]["close"]))
    threshold = max(atr_value * float(min_atr_fraction), last_close * 0.0001)

    highs = _confirmed_structure_swings(rows, "high")
    lows = _confirmed_structure_swings(rows, "low")
    if len(highs) < 2 or len(lows) < 2:
        return {"ok": False, "opposes": False, "reason": "insufficient_confirmed_swings"}

    latest_highs = highs[-2:]
    latest_lows = lows[-2:]
    latest_pivot_index = max(latest_highs[-1][0], latest_lows[-1][0])
    pivot_age = len(rows) - 1 - (latest_pivot_index + 2)
    if pivot_age > int(max_pivot_age):
        return {"ok": False, "opposes": False, "reason": "stale_structure", "pivot_age": pivot_age,
                "max_pivot_age": int(max_pivot_age)}

    high_delta = float(latest_highs[-1][1]) - float(latest_highs[-2][1])
    low_delta = float(latest_lows[-1][1]) - float(latest_lows[-2][1])
    if direction == "LONG":
        ok = high_delta >= threshold and low_delta >= threshold
        opposes = high_delta <= -threshold and low_delta <= -threshold
    else:
        ok = high_delta <= -threshold and low_delta <= -threshold
        opposes = high_delta >= threshold and low_delta >= threshold
    return {
        "ok": bool(ok),
        "opposes": bool(opposes),
        "reason": "confirmed_directional_structure" if ok else ("opposing_confirmed_structure" if opposes else "neutral_or_micro_swing"),
        "high_delta": high_delta,
        "low_delta": low_delta,
        "threshold": threshold,
        "atr14": atr_value,
        "latest_high_index": latest_highs[-1][0],
        "latest_low_index": latest_lows[-1][0],
        "pivot_age": pivot_age,
        "max_pivot_age": int(max_pivot_age),
    }


def _trend_swing_structure_allows(h1_rows, m15_rows, direction, signal_time=None, filter_profile="strict"):
    """
    Require aligned H1 HH+HL (LONG) or LH+LL (SHORT).
    M15 is a symmetric opposing-structure veto: neutral/micro pullbacks pass,
    but a confirmed opposite sequence blocks the setup. Inputs are closed-only.
    """
    if signal_time is not None:
        boundary = _normalize_timestamp(signal_time) + 900
        h1_rows = _closed_at(h1_rows, 3600, boundary)
        m15_rows = _closed_at(m15_rows, 900, boundary)
    h1_state = _swing_structure_state(h1_rows, direction, 0.05, 24)
    m15_state = _swing_structure_state(m15_rows, direction, 0.05, 24)
    # H1 must confirm directional structure. M15 is a veto, not a hard
    # positive gate: a neutral/micro M15 pullback is allowed, but a confirmed
    # opposite HH/HL sequence is not. This avoids rejecting normal retests.
    relaxed_neutral_h1 = str(filter_profile).lower() == "relaxed" and not h1_state.get("opposes", False)
    h1_allowed = bool(h1_state["ok"] or relaxed_neutral_h1)
    return {
        "ok": bool(h1_allowed and not m15_state.get("opposes", False)),
        "h1_allowed": h1_allowed,
        "profile": str(filter_profile).lower(),
        "h1": h1_state,
        "m15": m15_state,
    }


def _trend_continuation_signal(h1_rows, m15_rows, direction, d1_rows=None, rows_are_closed=True, diagnostics=None, filter_profile="strict"):
    """
    Additional TREND setup family: another M15 EMA9/18 pullback/reclaim in an
    aligned H1/M15 trend. Unlike the original single H1 reaction setup, this
    allows subsequent opportunities when H1 structure is aligned and M15 does
    not show a confirmed opposing sequence. Neutral M15 pullbacks are allowed.
    """
    if direction not in ("LONG", "SHORT") or len(h1_rows) < 60 or len(m15_rows) < 120:
        return None
    state = _lower_timeframe_regime_state(h1_rows, m15_rows)
    if state.get("state") != "TREND" or state.get("direction") != direction:
        return None

    e9, e18, e50, e100, av = _ema_state(m15_rows)
    i = len(m15_rows) - 1
    candle = m15_rows[i]
    atr_value = float(av[i])
    if atr_value <= 0:
        return None
    zone_low, zone_high = min(e9[i], e18[i]), max(e9[i], e18[i])
    touched_fast_zone = (
        float(candle["low"]) <= zone_high + 0.20 * atr_value
        and float(candle["high"]) >= zone_low - 0.35 * atr_value
    )
    # A closed reclaim slightly beyond the touch window is acceptable when
    # still near EMA18. The independent 0.65 ATR extension cap is unchanged.
    if not touched_fast_zone and abs(float(candle["close"]) - float(e18[i])) <= 0.45 * atr_value:
        touched_fast_zone = True
    if not touched_fast_zone:
        return None
    if not _m15_fast_ema_confirms(candle, direction, e9[i], e18[i]):
        return None
    if abs(float(candle["close"]) - float(e18[i])) > 0.65 * atr_value:
        return None
    if not _trend_pullback_quality(m15_rows, i, direction, atr_value):
        return None

    pa = price_action(candle, m15_rows[:-1], direction)
    opposite = "SHORT" if direction == "LONG" else "LONG"
    opposite_pa = price_action(candle, m15_rows[:-1], opposite)
    if not (pa.get("ok") and pa.get("signals")):
        return None
    if opposite_pa.get("ok") and opposite_pa.get("signals"):
        return None

    # Signal evaluation is pure: no module-global diagnostic counters or sets.
    # The explicit signal timestamp limits H1/M15 inputs to candles closed by
    # the signal M15 boundary (including the signal candle itself).
    swing = _trend_swing_structure_allows(h1_rows, m15_rows, direction, signal_time=int(candle["time"]), filter_profile=filter_profile)
    if diagnostics is not None:
        key = f"{direction}:{int(candle['time'])}"
        if key not in diagnostics["seen_signal_keys"]:
            diagnostics["seen_signal_keys"].add(key); diagnostics["candidate_signals"] += 1
        h1_ok, m15_bad = bool(swing["h1"]["ok"]), bool(swing["m15"].get("opposes", False))
        if h1_ok: diagnostics["passed_h1_keys"].add(key)
        else:
            diagnostics["rejected_h1_keys"].add(key); diagnostics["rejected_h1_filter"] += 1
        if m15_bad:
            diagnostics["rejected_m15_keys"].add(key); diagnostics["rejected_m15_filter"] += 1
        else:
            diagnostics["passed_m15_keys"].add(key)
            diagnostics["passed_m15_aligned" if swing["m15"].get("ok") else "passed_m15_neutral"] += 1
        if h1_ok and not m15_bad: diagnostics["passed_both_keys"].add(key)
        else:
            diagnostics["rejected_any_keys"].add(key); diagnostics["rejected_swing_filter"] += 1
            reason = swing["h1"].get("reason") if not h1_ok else swing["m15"].get("reason")
            diagnostics["rejection_reasons"][reason] = diagnostics["rejection_reasons"].get(reason, 0) + 1
        diagnostics["passed_h1_filter"] = len(diagnostics["passed_h1_keys"])
        diagnostics["passed_m15_filter"] = len(diagnostics["passed_m15_keys"])
    if not swing.get("h1_allowed", swing["h1"]["ok"]) or swing["m15"].get("opposes", False):
        return None

    # D1 EMA50 is intentionally not an entry veto in this experiment.
    return {
        "signal_time": int(candle["time"]),
        "direction": direction,
        "price": float(candle["close"]),
        "model": "TREND_H4_H1_M15_SWING_CONTINUATION",
        "pa": pa.get("signals", []),
        "ema9": e9[i],
        "ema18": e18[i],
        "ema50": e50[i],
        "ema100": e100[i],
        "h4_bias": direction,
        "h4_strength": "ALIGNED",
        "h1_level_type": "H1_M15_SWING_CONTINUATION",
        "swing_h1": swing["h1"],
        "swing_m15": swing["m15"],
    }



# Experimental diagnostics for applying the same relaxed structure gate to
# legacy TREND entries. All counts are per distinct signal and shared across
# BTC/ETH and LONG/SHORT.


def new_continuation_diagnostics():
    return {"candidate_signals": 0, "passed_h1_filter": 0, "passed_m15_filter": 0,
            "rejected_h1_filter": 0, "rejected_m15_filter": 0, "rejected_swing_filter": 0,
            "passed_m15_aligned": 0, "passed_m15_neutral": 0, "rejection_reasons": {},
            "seen_signal_keys": set(), "passed_h1_keys": set(), "passed_m15_keys": set(),
            "passed_both_keys": set(), "rejected_h1_keys": set(), "rejected_m15_keys": set(),
            "rejected_any_keys": set()}


def new_entry_filter_diagnostics():
    """Counters for strict-vs-relaxed filter audits; no effect on execution."""
    return {
        "candidate_signals": 0, "strict_pass": 0, "relaxed_pass": 0,
        "variant_c_reject": 0, "h1_neutral_reject": 0,
        "h1_opposing_reject": 0, "m15_opposing_reject": 0,
        "d1_ema50_conflict": 0, "profile_conflicts": 0,
    }


def audit_entry_filter_profile(signal, h1_rows, m15_rows, d1_rows=None, diagnostics=None):
    """Compare strict and relaxed structural gates on the same closed-candle signal."""
    if not signal:
        return {"strict_pass": False, "relaxed_pass": False, "reason": "no_signal"}
    direction = signal.get("direction")
    state = _trend_swing_structure_allows(
        h1_rows, m15_rows, direction, signal_time=signal.get("signal_time"), filter_profile="strict"
    )
    variant_c_reject = _m15_trend_structure_opposes(m15_rows, direction)
    d1_conflict = _d1_ema50_conflict(
        d1_rows or [], direction, float(signal.get("price", 0.0)),
        signal.get("signal_time"), rows_are_closed=True
    ) if d1_rows else False
    h1_opposes = bool(state["h1"].get("opposes", False))
    m15_opposes = bool(state["m15"].get("opposes", False))
    h1_aligned = bool(state["h1"].get("ok", False))
    strict_pass = h1_aligned and not m15_opposes and not variant_c_reject and not d1_conflict
    relaxed_pass = not h1_opposes and not m15_opposes and not d1_conflict
    if diagnostics is not None:
        diagnostics["candidate_signals"] += 1
        diagnostics["strict_pass"] += int(strict_pass)
        diagnostics["relaxed_pass"] += int(relaxed_pass)
        diagnostics["variant_c_reject"] += int(variant_c_reject)
        diagnostics["h1_neutral_reject"] += int(not h1_aligned and not h1_opposes)
        diagnostics["h1_opposing_reject"] += int(h1_opposes)
        diagnostics["m15_opposing_reject"] += int(m15_opposes)
        diagnostics["d1_ema50_conflict"] += int(d1_conflict)
        diagnostics["profile_conflicts"] += int(variant_c_reject and not m15_opposes)
    return {
        "strict_pass": bool(strict_pass), "relaxed_pass": bool(relaxed_pass),
        "variant_c_reject": bool(variant_c_reject),
        "h1_aligned": h1_aligned, "h1_opposes": h1_opposes,
        "m15_opposes": m15_opposes, "d1_ema50_conflict": bool(d1_conflict),
        "conflict_variant_c_vs_swing": bool(variant_c_reject and not m15_opposes),
    }


def new_existing_diagnostics():
    return {"candidate_signals": 0, "passed_h1_filter": 0, "passed_m15_filter": 0,
            "passed_both_filters": 0, "rejected_h1_filter": 0, "rejected_m15_filter": 0,
            "rejected_swing_filter": 0, "rejection_reasons": {},
            "passed_m15_aligned": 0, "passed_m15_neutral": 0,
            "passed_h1_aligned": 0, "passed_h1_neutral": 0}


def _trend_existing_structure_allows(signal, h1_rows, m15_rows, diagnostics=None, filter_profile="strict"):
    """Pure opposing-structure veto for legacy TREND setups."""
    if not signal:
        return True
    model = str(signal.get("model", "")).upper()
    if not model.startswith("TREND") or "SWING_CONTINUATION" in model:
        return True
    state = _trend_swing_structure_allows(h1_rows, m15_rows, signal["direction"], signal_time=signal.get("signal_time"), filter_profile=filter_profile)
    h1_bad, m15_bad = bool(state["h1"].get("opposes", False)), bool(state["m15"].get("opposes", False))
    allowed = not (h1_bad or m15_bad)
    if diagnostics is not None:
        diagnostics["candidate_signals"] += 1
        diagnostics["passed_h1_filter"] += int(not h1_bad)
        diagnostics["passed_m15_filter"] += int(not m15_bad)
        diagnostics["passed_both_filters"] += int(allowed)
        diagnostics["rejected_h1_filter"] += int(h1_bad)
        diagnostics["rejected_m15_filter"] += int(m15_bad)
        diagnostics["rejected_swing_filter"] += int(not allowed)
        diagnostics["passed_h1_aligned"] += int(bool(state["h1"].get("ok")))
        diagnostics["passed_h1_neutral"] += int(not state["h1"].get("ok") and not h1_bad)
        diagnostics["passed_m15_aligned"] += int(bool(state["m15"].get("ok")))
        diagnostics["passed_m15_neutral"] += int(not state["m15"].get("ok") and not m15_bad)
        for stage, bad in (("h1", h1_bad), ("m15", m15_bad)):
            if bad:
                reason = state[stage].get("reason", "opposing_confirmed_structure")
                diagnostics["rejection_reasons"][reason] = diagnostics["rejection_reasons"].get(reason, 0) + 1
    return allowed


def _m15_trend_structure_opposes(rows, direction):
    """
    Variant C: apply the M15 structure veto to TREND setups only.
    The supplied rows must contain closed candles only and end at the
    setup's signal candle. No future candles are consulted.
    """
    if len(rows) < 30:
        return False

    highs = _confirmed_structure_swings(rows, "high")
    lows = _confirmed_structure_swings(rows, "low")
    if len(highs) < 2 or len(lows) < 2:
        return False

    if direction == "SHORT":
        if highs[-1][1] <= highs[-2][1] or lows[-1][1] <= lows[-2][1]:
            return False
        prior_lows = [pivot for pivot in lows if pivot[0] < highs[-1][0]]
        return bool(prior_lows) and rows[-1]["close"] >= prior_lows[-1][1]

    if direction == "LONG":
        if highs[-1][1] >= highs[-2][1] or lows[-1][1] >= lows[-2][1]:
            return False
        prior_highs = [pivot for pivot in highs if pivot[0] < lows[-1][0]]
        return bool(prior_highs) and rows[-1]["close"] <= prior_highs[-1][1]

    return False


def _variant_c_allows(signal, closed_m15_rows, diagnostics=None):
    """Keep all RANGE setups; veto only TREND setups against intact M15 structure."""
    if not signal or not str(signal.get("model", "")).upper().startswith("TREND"):
        return True
    rejected = _m15_trend_structure_opposes(closed_m15_rows, signal["direction"])
    if diagnostics is not None and rejected:
        diagnostics["rejection_reasons"]["variant_c_opposing_m15"] = diagnostics["rejection_reasons"].get("variant_c_opposing_m15", 0) + 1
    return not rejected

def find_latest_setup(h4_rows, h1_rows, m15_rows, d1_rows=None, as_of_ts=None, diagnostics=None, filter_profile="strict"):
    """Evaluate the latest M15 trigger at an explicit close boundary."""
    if not m15_rows: return None
    h4_rows, h1_rows = _normalize_rows(h4_rows), _normalize_rows(h1_rows)
    m15_rows, d1_rows = _normalize_rows(m15_rows), _normalize_rows(d1_rows or [])
    if as_of_ts is None: as_of_ts = int(m15_rows[-1]["time"])
    else: as_of_ts = _normalize_timestamp(as_of_ts)
    h4c = _closed_at(h4_rows, 14400, as_of_ts)
    h1c = _closed_at(h1_rows, 3600, as_of_ts)
    m15c = _closed_at(m15_rows, 900, as_of_ts)
    d1c = _closed_at(d1_rows or [], 86400, as_of_ts)
    if len(m15c) < 120: return None
    if diagnostics is None and str(filter_profile).lower() == "strict":
        trend = _trend_signal(h4c,h1c,m15c,d1c,rows_are_closed=True)
    elif diagnostics is None:
        trend = _trend_signal(h4c,h1c,m15c,d1c,rows_are_closed=True, filter_profile=filter_profile)
    elif str(filter_profile).lower() == "strict":
        trend = _trend_signal(h4c,h1c,m15c,d1c,rows_are_closed=True, diagnostics=diagnostics)
    else:
        trend = _trend_signal(h4c,h1c,m15c,d1c,rows_are_closed=True, diagnostics=diagnostics, filter_profile=filter_profile)
    if trend and str(trend.get("model", "")).upper().startswith("TREND"):
        if str(filter_profile).lower() != "relaxed" and not _variant_c_allows(trend,m15c, diagnostics=diagnostics):
            return None
        if not _trend_existing_structure_allows(trend,h1c,m15c, diagnostics=diagnostics, filter_profile=filter_profile):
            return None
        return trend
    # TREND-only mode: never fall back to RANGE when no valid TREND setup exists.
    return None


def find_historical_setups(h4_rows, h1_rows, m15_rows, d1_rows=None, diagnostics=None, filter_profile="strict"):
    """Chronological replay using only candles fully closed at each M15 boundary."""
    h4_rows, h1_rows = _normalize_rows(h4_rows), _normalize_rows(h1_rows)
    m15_rows, d1_rows = _normalize_rows(m15_rows), _normalize_rows(d1_rows or [])
    if len(m15_rows) < 121: return []
    out, last_signal = [], None
    for i in range(119, len(m15_rows)-1):
        trigger = m15_rows[i]
        decision_time = int(m15_rows[i+1]["time"])
        if decision_time < int(trigger["time"])+900: continue
        h4c = _closed_at(h4_rows,14400,decision_time)
        h1c = _closed_at(h1_rows,3600,decision_time)
        m15c = _closed_at(m15_rows,900,decision_time)
        d1c = _closed_at(d1_rows or [],86400,decision_time)
        if len(m15c)<120 or m15c[-1]["time"]!=trigger["time"]: continue
        if diagnostics is None and str(filter_profile).lower() == "strict":
            signal = _trend_signal(h4c,h1c,m15c,d1c,rows_are_closed=True)
        elif diagnostics is None:
            signal = _trend_signal(h4c,h1c,m15c,d1c,rows_are_closed=True, filter_profile=filter_profile)
        elif str(filter_profile).lower() == "strict":
            signal = _trend_signal(h4c,h1c,m15c,d1c,rows_are_closed=True, diagnostics=diagnostics)
        else:
            signal = _trend_signal(h4c,h1c,m15c,d1c,rows_are_closed=True, diagnostics=diagnostics, filter_profile=filter_profile)
        # TREND-only mode: reject missing or non-TREND signals; never evaluate RANGE.
        if signal is None or not str(signal.get("model", "")).upper().startswith("TREND"):
            continue
        if str(filter_profile).lower() != "relaxed" and not _variant_c_allows(signal,m15c, diagnostics=diagnostics): continue
        if not _trend_existing_structure_allows(signal,h1c,m15c, diagnostics=diagnostics, filter_profile=filter_profile): continue
        if last_signal is not None and i-last_signal<COOLDOWN_CANDLES: continue
        out.append(signal); last_signal=i
    return out
def choose_structural_sl(h1_rows, m15_rows, setup, symbol=None):
    """
    Choose a structural SL behind a confirmed level. BTC/ETH retain the
    0.5% minimum price distance. RANGE uses a setup-type noise allowance; BTC and ETH share identical
    thresholds. 1R remains the absolute entry-to-SL price distance.

    Only M15 candles fully closed by the signal candle's close boundary and
    H1 candles fully closed by that same boundary are eligible. This makes
    live and historical calls use the same timestamp rule.
    """
    direction = str(setup.get("direction", "")).upper()
    if direction not in ("LONG", "SHORT"):
        return None

    try:
        price = float(setup["price"])
        signal_time = _normalize_timestamp(setup["signal_time"])
    except (KeyError, TypeError, ValueError):
        return None
    if price <= 0:
        return None

    symbol_name = str(symbol or "").upper()
    is_major = "BTC" in symbol_name or "ETH" in symbol_name
    percent_distance = 0.005 * price if is_major else 0.0
    decision_time = signal_time + 900

    # Include the signal candle itself, but never a candle that was still
    # forming at the decision boundary (or any later candle).
    m15 = _closed_at(m15_rows, 900, decision_time)
    h1 = _closed_at(h1_rows or [], 3600, decision_time)
    if len(m15) < 20:
        return None

    atr_values = _atr(m15, 14)
    av = atr_values[-1]
    signal = m15[-1]
    if av <= 0:
        return None

    model = str(setup.get("model", "")).upper()
    is_range = model.startswith("RANGE")
    signal_range = _range(signal)
    min_atr_multiple = 0.80
    min_range_multiple = 1.25
    if is_range:
        min_atr_multiple = 0.90
        min_range_multiple = 1.35
    min_distance = max(
        av * min_atr_multiple,
        signal_range * min_range_multiple,
        percent_distance,
    )

    # Base wick/noise allowance scales with M15 volatility and the signal
    # candle. A capped H1-ATR contribution accounts for higher-TF noise
    # without letting one volatile H1 bar dominate the stop placement.
    buffer_atr_multiple = 0.18 if not is_range else 0.25
    buffer_range_multiple = 0.06 if not is_range else 0.10
    buffer_h1_multiple = 0.04 if not is_range else 0.06
    buffer = max(
        av * buffer_atr_multiple,
        signal_range * buffer_range_multiple,
    )
    # Add a fraction of the adverse signal-candle wick to the stop buffer.
    # The wick side is mirrored by direction; 1R remains abs(entry - SL).
    adverse_wick = (
        min(signal["open"], signal["close"]) - signal["low"]
        if direction == "LONG"
        else signal["high"] - max(signal["open"], signal["close"])
    )
    buffer = max(buffer, max(0.0, adverse_wick) * 0.35)
    if h1:
        h1_atr = _atr(h1, 14)[-1]
        if h1_atr > 0:
            buffer = max(buffer, min(h1_atr * buffer_h1_multiple, av * 0.35))
    # Cap noise allowance so one long wick cannot inflate 1R disproportionately.
    # This is identical for BTC/ETH and mirrored for LONG/SHORT.
    buffer = min(buffer, av * 0.30)
    max_stop_distance = max(av * 2.5, price * 0.012)

    supports, resistances = _swing_levels(m15, 80)
    candidates = []

    if direction == "LONG":
        for level in supports:
            if level < price:
                candidate = level - buffer
                distance = price - candidate
                if min_distance <= distance <= max_stop_distance:
                    candidates.append(candidate)

        for level in (setup.get("h1_level"), setup.get("level")):
            if level is not None and float(level) < price:
                candidate = float(level) - buffer
                distance = price - candidate
                if min_distance <= distance <= max_stop_distance:
                    candidates.append(candidate)

        # No synthetic fallback: without a valid structural level, reject.
        return max(candidates) if candidates else None

    for level in resistances:
        if level > price:
            candidate = level + buffer
            distance = candidate - price
            if min_distance <= distance <= max_stop_distance:
                candidates.append(candidate)

    for level in (setup.get("h1_level"), setup.get("level")):
        if level is not None and float(level) > price:
            candidate = float(level) + buffer
            distance = candidate - price
            if min_distance <= distance <= max_stop_distance:
                candidates.append(candidate)

    return min(candidates) if candidates else None


def planned_trade(h1_rows, m15_rows, setup, entry_price, sl):
    """
    Select the nearest confirmed structural TP on M15 or H1.
    A target is usable only when it offers at least 1R; never manufacture
    a fixed 2R target when structure does not provide enough room.
    All levels are calculated only from candles fully closed by the trigger
    candle's close time.
    """
    if entry_price is None or sl is None:
        return None

    direction = str(setup.get("direction", "")).upper()
    if direction not in ("LONG", "SHORT"):
        return None
    signal_time = _normalize_timestamp(setup["signal_time"])
    h1_rows, m15_rows = _normalize_rows(h1_rows), _normalize_rows(m15_rows)
    decision_time = signal_time + 900
    entry_price, sl = float(entry_price), float(sl)
    risk = abs(entry_price - sl)
    if risk <= 0:
        return None

    m15_before = [
        x for x in m15_rows
        if int(x["time"]) + 900 <= decision_time
    ]
    h1_before = [
        x for x in h1_rows
        if int(x["time"]) + 3600 <= decision_time
    ]
    supports15, resistances15 = _swing_levels(m15_before, 80) if len(m15_before) >= 10 else ([], [])
    supports1h, resistances1h = _swing_levels(h1_before, 80) if len(h1_before) >= 10 else ([], [])

    if direction == "LONG":
        candidates = (
            [(x, "M15") for x in resistances15 if x > entry_price]
            + [(x, "H1") for x in resistances1h if x > entry_price]
        )
        valid = [(level, tf) for level, tf in candidates if (level - entry_price) >= risk]
        if not valid:
            return None
        target, target_tf = min(valid, key=lambda item: item[0])
        return {"target": target, "rr": (target - entry_price) / risk, "target_tf": target_tf}

    candidates = (
        [(x, "M15") for x in supports15 if x < entry_price]
        + [(x, "H1") for x in supports1h if x < entry_price]
    )
    valid = [(level, tf) for level, tf in candidates if (entry_price - level) >= risk]
    if not valid:
        return None
    target, target_tf = max(valid, key=lambda item: item[0])
    return {"target": target, "rr": (entry_price - target) / risk, "target_tf": target_tf}


def build_entry(setup, m15_rows):
    """
    If the H1 setup candle and M15 trigger candle close at the same boundary,
    the close itself is a valid entry reference. Otherwise use the next M15
    candle open as before. Live execution still uses the executable market quote.
    """
    signal_time = _normalize_timestamp(setup["signal_time"])
    m15_rows = _normalize_rows(m15_rows)
    h1_signal_time = setup.get("h1_signal_time")
    if h1_signal_time is not None:
        h1_signal_time = _normalize_timestamp(h1_signal_time)
    if h1_signal_time is not None:
        h1_close_time = int(h1_signal_time) + 3600
        m15_close_time = signal_time + 900
        if h1_close_time == m15_close_time:
            trigger = next(
                (c for c in m15_rows if int(c["time"]) == signal_time),
                None
            )
            if trigger is not None:
                return {
                    "time": m15_close_time,
                    "price": trigger["close"],
                    "entry_mode": "SIMULTANEOUS_H1_M15_CLOSE",
                }

    for c in sorted(m15_rows, key=lambda x: x["time"]):
        if int(c["time"]) > signal_time:
            return {"time": c["time"], "price": c["open"], "entry_mode": "NEXT_M15_OPEN"}
    return None
