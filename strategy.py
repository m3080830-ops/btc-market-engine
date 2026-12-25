# ============================================================
# BTC MARKET ENGINE - MULTI-TIMEFRAME ENTRY STRATEGY
#
# H4 = market context / directional bias
# H1 = setup location + reaction
# M15 = entry trigger
#
# Two models:
# 1) TREND: H4 bias + H1 EMA/level reaction + M15 confirmation
# 2) RANGE: H4 neutral + H1 support/resistance reaction + M15 confirmation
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


def _closed(rows):
    return rows[:-1] if len(rows) > 1 else []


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
    return [x for x in rows if x["time"] <= ts]


def _h4_context_closed(h4_closed_rows):
    r = h4_closed_rows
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


def _h4_context(h4_rows):
    return _h4_context_closed(_closed(h4_rows))

def market_context(h1_rows):
    # Compatibility helper for callers that still ask for a context from H1.
    # The new decision path is H4 -> H1 -> M15.
    r = _closed(h1_rows)
    if len(r) < 120:
        return {"regime": "RANGE", "direction": None}
    closes = [x["close"] for x in r]
    e9 = _ema(closes, 9)
    e18 = _ema(closes, 18)
    e50 = _ema(closes, 50)
    e100 = _ema(closes, 100)
    i = len(r) - 1
    if e9[i] > e18[i] > e50[i] > e100[i]:
        return {"regime": "TREND", "direction": "LONG"}
    if e9[i] < e18[i] < e50[i] < e100[i]:
        return {"regime": "TREND", "direction": "SHORT"}
    return {"regime": "RANGE", "direction": None}


def _ema_state(rows):
    closes = [x["close"] for x in rows]
    return (
        _ema(closes, 9),
        _ema(closes, 18),
        _ema(closes, 50),
        _ema(closes, 100),
        _atr(rows, 14)
    )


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


def _h1_reaction_closed(h1_closed_rows, direction):
    r = h1_closed_rows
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


def _h1_reaction(h1_rows, direction):
    return _h1_reaction_closed(_closed(h1_rows), direction)

def _h1_range_reaction_closed(h1_closed_rows):
    r = h1_closed_rows
    if len(r) < 60:
        return None

    e9, e18, e50, e100, av = _ema_state(r)
    i = len(r) - 1
    c = r[i]
    a = av[i]
    supports, resistances = _swing_levels(r, 60)

    if supports:
        support = min(supports, key=lambda x: abs(c["low"] - x))
        if abs(c["low"] - support) <= a * LEVEL_ATR_TOLERANCE:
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
        if abs(c["high"] - resistance) <= a * LEVEL_ATR_TOLERANCE:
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


def _h1_range_reaction(h1_rows):
    return _h1_range_reaction_closed(_closed(h1_rows))

def _m15_trigger_closed(
    m15_closed_rows,
    direction,
    after_time,
    anchor_low=None,
    anchor_high=None,
    max_bars=4
):
    """
    M15 is a veto check, not a second setup filter.

    It must happen after the H1 reaction and remain close to the H1 zone.
    Do not demand a bullish/bearish pattern or a candle in trade direction.
    Reject only when the closed M15 candle shows a clear opposing signal.
    """
    r = m15_closed_rows
    if not r:
        return None

    # H1 reaction candles are timestamped by OPEN time. The H1 decision is
    # not actionable until that candle has fully closed. Start the M15
    # trigger timer at that close, then inspect ONLY the newest closed M15
    # candle. Never return an earlier M15 trigger from the history prefix.
    h1_confirmed_at = int(after_time) + 3600
    latest = r[-1]
    if int(latest["time"]) < h1_confirmed_at:
        return None

    elapsed_m15_bars = (int(latest["time"]) - h1_confirmed_at) // 900
    if elapsed_m15_bars < 0 or elapsed_m15_bars >= int(max_bars):
        return None

    # The trigger is evaluated once per newly closed M15 candle.
    candidates = [latest]
    e9, e18, e50, e100, av = _ema_state(r)

    for c in candidates:
        i = r.index(c)
        a = av[i]
        prev = r[:i]

        # Keep the existing H1-zone proximity guard. M15 should not trigger
        # an entry after price has already moved far away from the setup.
        if anchor_low is not None and anchor_high is not None:
            tolerance = max(a * 0.60, _range(c) * 0.25)
            touches_zone = (
                c["low"] <= anchor_high + tolerance
                and c["high"] >= anchor_low - tolerance
            )
            if not touches_zone:
                continue

        # Veto only a clear signal in the opposite direction. A neutral,
        # small, or same-direction candle is sufficient; no positive PA
        # pattern or matching candle colour is required.
        opposite = "SHORT" if direction == "LONG" else "LONG"
        opposing_pa = price_action(c, prev, opposite)
        if opposing_pa["ok"]:
            continue

        pa = price_action(c, prev, direction)
        return {
            "signal_time": c["time"],
            "direction": direction,
            "price": c["close"],
            "model": "TREND_H4_H1_M15" if direction else "M15_TRIGGER",
            "pa": pa["signals"],
            "ema9": e9[i],
            "ema18": e18[i],
            "ema50": e50[i],
            "ema100": e100[i]
        }

    return None


def _m15_trigger(m15_rows, direction, after_time, anchor_low=None, anchor_high=None, max_bars=4):
    """Compatibility wrapper for an input ending in the current unfinished candle."""
    return _m15_trigger_closed(
        _closed(m15_rows), direction, after_time,
        anchor_low=anchor_low, anchor_high=anchor_high, max_bars=max_bars
    )

def _find_h1_setup_before_closed(h1_closed_rows, m15_signal_time, direction):
    # Look at the latest closed H1 candle before the M15 trigger and a
    # small window before it. This prevents a missed H1 reaction when the
    # M15 trigger arrives later in the hour.
    r = [x for x in h1_closed_rows if x["time"] <= m15_signal_time]
    if len(r) < 60:
        return None

    # Search a small recent window, but never reuse a stale H1 reaction if
    # later closed candles have clearly moved against it.
    for end in range(len(r), max(len(r) - 3, 60), -1):
        prefix = r[:end]
        reaction = _h1_reaction_closed(prefix, direction)
        if not reaction:
            continue

        reaction_idx = next(
            (j for j, candle in enumerate(r) if candle["time"] == reaction["signal_time"]),
            None
        )
        if reaction_idx is None:
            continue

        later = r[reaction_idx + 1:]
        # A reaction is still usable if the following H1 candles have not
        # materially invalidated it. Avoid strict candle-colour requirements.
        invalidated = False
        for candle in later:
            body = _body(candle)
            rng = _range(candle)
            if direction == "SHORT":
                strong_bullish = (
                    candle["close"] > candle["open"]
                    and body / rng >= 0.55
                    and candle["close"] > reaction["level"] + _atr(r, 14)[reaction_idx] * 0.15
                )
                if strong_bullish:
                    invalidated = True
                    break
            else:
                strong_bearish = (
                    candle["close"] < candle["open"]
                    and body / rng >= 0.55
                    and candle["close"] < reaction["level"] - _atr(r, 14)[reaction_idx] * 0.15
                )
                if strong_bearish:
                    invalidated = True
                    break

        if not invalidated:
            return reaction
    return None


def _find_h1_setup_before(h1_rows, m15_signal_time, direction):
    return _find_h1_setup_before_closed(_closed(h1_rows), m15_signal_time, direction)

def _d1_ema50_conflict_closed(d1_closed_rows, direction, price, signal_time):
    """
    Protect trend entries around D1 EMA50.
    Require a completed daily candle to confirm a break through EMA50 before
    taking a trade on the opposite side while price is still near that level.
    """
    if not d1_closed_rows:
        return False

    daily = [x for x in d1_closed_rows if x["time"] <= signal_time]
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


def _trend_signal_closed(h4_closed_rows, h1_closed_rows, m15_closed_rows, d1_closed_rows=None):
    h4 = _h4_context_closed(h4_closed_rows)
    if h4["bias"] is None:
        return None

    direction = h4["bias"]
    r15 = m15_closed_rows
    if len(r15) < 110:
        return None

    # IMPORTANT: H1 reaction comes first. Only then may M15 trigger.
    h1_setup = _find_h1_setup_before_closed(h1_closed_rows, r15[-1]["time"], direction)
    if not h1_setup:
        return None

    if h1_setup.get("level_type") == "EMA9_18":
        anchor_low = min(h1_setup["ema9"], h1_setup["ema18"])
        anchor_high = max(h1_setup["ema9"], h1_setup["ema18"])
    elif h1_setup.get("level_type") == "EMA50":
        anchor_low = h1_setup["ema50"]
        anchor_high = h1_setup["ema50"]
    else:
        level = h1_setup.get("level")
        if level is None:
            return None
        anchor_low = level
        anchor_high = level

    trigger = _m15_trigger_closed(
        r15,
        direction,
        h1_setup["signal_time"],
        anchor_low=anchor_low,
        anchor_high=anchor_high,
        max_bars=4
    )
    if not trigger:
        return None

    # Do not enter directly into a nearby D1 EMA50 reaction unless the daily
    # close has confirmed a break through that level in the trade direction.
    if _d1_ema50_conflict_closed(
        d1_closed_rows, direction, trigger["price"], trigger["signal_time"]
    ):
        return None

    trigger["model"] = "TREND_H4_H1_M15"
    trigger["h4_bias"] = direction
    trigger["h4_strength"] = h4["strength"]
    trigger["h1_signal_time"] = h1_setup["signal_time"]
    trigger["h1_pa"] = h1_setup["pa"]
    trigger["h1_level_type"] = h1_setup.get("level_type", "EMA9_18")
    return trigger


def _trend_signal(h4_rows, h1_rows, m15_rows, d1_rows=None):
    return _trend_signal_closed(
        _closed(h4_rows), _closed(h1_rows), _closed(m15_rows),
        _closed(d1_rows) if d1_rows else []
    )

def _range_signal_closed(h4_closed_rows, h1_closed_rows, m15_closed_rows):
    h4 = _h4_context_closed(h4_closed_rows)
    # Range entries are reserved for genuinely neutral H4 context.
    # A soft directional bias belongs to the trend/pullback model, not RANGE.
    if h4["regime"] != "NEUTRAL" or h4.get("bias") is not None:
        return None

    h1 = h1_closed_rows
    if len(h1) < 60:
        return None

    r15 = m15_closed_rows
    if len(r15) < 60:
        return None

    # H1 identifies the range level; M15 confirms the reaction at that level.
    h1_reaction = _h1_range_reaction_closed(h1)
    if not h1_reaction:
        return None

    direction = h1_reaction["direction"]
    level = h1_reaction.get("level")
    if level is None:
        return None

    trigger = _m15_trigger_closed(
        r15,
        direction,
        h1_reaction["signal_time"],
        anchor_low=level,
        anchor_high=level,
        max_bars=4
    )
    if not trigger:
        return None

    trigger.update({
        "model": h1_reaction["model"],
        "h4_bias": h4.get("bias"),
        "h4_strength": h4.get("strength"),
        "h1_signal_time": h1_reaction["signal_time"],
        "h1_level": level,
        "h1_pa": h1_reaction["pa"],
    })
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


def _range_signal(h4_rows, h1_rows, m15_rows):
    return _range_signal_closed(
        _closed(h4_rows), _closed(h1_rows), _closed(m15_rows)
    )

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


def _variant_c_allows(signal, closed_m15_rows):
    """Keep all RANGE setups; veto only TREND setups against intact M15 structure."""
    if not signal or not str(signal.get("model", "")).upper().startswith("TREND"):
        return True
    return not _m15_trend_structure_opposes(closed_m15_rows, signal["direction"])

def find_latest_setup_closed(h4_closed_rows, h1_closed_rows, m15_closed_rows, d1_closed_rows=None):
    """Evaluate a decision using only fully closed candles; no row is dropped."""
    if len(m15_closed_rows) < 120:
        return None

    trend = _trend_signal_closed(
        h4_closed_rows, h1_closed_rows, m15_closed_rows,
        d1_closed_rows if d1_closed_rows is not None else []
    )
    if trend:
        # Variant C: block counter-structure TREND entries, never RANGE entries.
        return trend if _variant_c_allows(trend, m15_closed_rows) else None

    return _range_signal_closed(
        h4_closed_rows, h1_closed_rows, m15_closed_rows
    )


def find_latest_setup(h4_rows, h1_rows, m15_rows, d1_rows=None):
    """Live-compatible API: inputs include each timeframe's current candle."""
    return find_latest_setup_closed(
        _closed(h4_rows), _closed(h1_rows), _closed(m15_rows),
        _closed(d1_rows) if d1_rows else []
    )


def find_historical_setups(h4_rows, h1_rows, m15_rows, d1_rows=None):
    r15 = _closed(m15_rows)
    if len(r15) < 120:
        return []

    out = []
    last_signal = None

    # Re-evaluate historical M15 closes. For each trigger, use only H1/H4
    # candles that were already closed at that moment (no future leakage).
    for i in range(120, len(r15)):
        signal_time = r15[i]["time"]
        h4_at = _context_at(h4_rows, signal_time)
        h1_at = _context_at(h1_rows, signal_time)
        m15_prefix = r15[:i + 1]

        d1_at = _context_at(d1_rows, signal_time) if d1_rows else None
        signal = _trend_signal_closed(
            _closed(h4_at), _closed(h1_at), m15_prefix,
            _closed(d1_at) if d1_at else []
        )
        if signal is not None:
            # m15_prefix contains only candles closed by signal_time.
            if not _variant_c_allows(signal, m15_prefix):
                continue
        else:
            signal = _range_signal_closed(
                _closed(h4_at), _closed(h1_at), m15_prefix
            )

        if signal is None:
            continue

        if last_signal is not None and i - last_signal < COOLDOWN_CANDLES:
            continue

        out.append(signal)
        last_signal = i

    return out


def choose_structural_sl_from_closed(m15_closed_rows, setup):
    """
    Structural SL must sit behind a meaningful level, not a tiny micro-swing.

    Important: this only affects NEW setups. Existing/open trades keep the
    SL already stored in the database, so changing the rule cannot rewrite
    or invalidate historical trades.
    """
    direction = setup["direction"]
    signal_time = setup["signal_time"]
    m15 = [x for x in m15_closed_rows if x["time"] <= signal_time]
    if len(m15) < 20:
        return None

    av = _atr(m15, 14)[-1]
    signal = m15[-1]
    signal_range = _range(signal)

    # Minimum room is volatility/structure based. This prevents an SL from
    # being only a few ticks behind a nearby micro swing.
    min_distance = max(
        av * 0.80,
        signal_range * 1.25
    )
    buffer = av * 0.15

    supports, resistances = _swing_levels(m15, 80)
    candidates = []

    if direction == "LONG":
        for level in supports:
            if level < setup["price"]:
                sl = level - buffer
                if setup["price"] - sl >= min_distance:
                    candidates.append(sl)

        if setup.get("h1_level") is not None and setup["h1_level"] < setup["price"]:
            sl = setup["h1_level"] - buffer
            if setup["price"] - sl >= min_distance:
                candidates.append(sl)

        if setup.get("level") is not None and setup["level"] < setup["price"]:
            sl = setup["level"] - buffer
            if setup["price"] - sl >= min_distance:
                candidates.append(sl)

        # If the nearest structural level is too close, use a wider recent
        # structure rather than throwing away the setup immediately.
        if not candidates:
            wider = min(
                x["low"] for x in m15[-12:]
            ) - buffer
            candidates.append(wider)

        # Prefer the tightest SL that is still structurally meaningful.
        return max(candidates)

    for level in resistances:
        if level > setup["price"]:
            sl = level + buffer
            if sl - setup["price"] >= min_distance:
                candidates.append(sl)

    if setup.get("h1_level") is not None and setup["h1_level"] > setup["price"]:
        sl = setup["h1_level"] + buffer
        if sl - setup["price"] >= min_distance:
            candidates.append(sl)

    if setup.get("level") is not None and setup["level"] > setup["price"]:
        sl = setup["level"] + buffer
        if sl - setup["price"] >= min_distance:
            candidates.append(sl)

    if not candidates:
        wider = max(
            x["high"] for x in m15[-12:]
        ) + buffer
        candidates.append(wider)

    # Prefer the tightest structurally valid SL.
    return min(candidates)


def choose_structural_sl(h1_rows, m15_rows, setup):
    """Compatibility wrapper for live inputs ending in an unfinished candle."""
    return choose_structural_sl_from_closed(_closed(m15_rows), setup)

def planned_trade_from_closed(m15_closed_rows, setup, entry_price, sl):
    if entry_price is None or sl is None:
        return None

    direction = setup["direction"]
    before = [x for x in m15_closed_rows if x["time"] <= setup["signal_time"]]
    if len(before) < 10:
        return None

    supports, resistances = _swing_levels(before, 80)
    if direction == "LONG":
        targets = [x for x in resistances if x > entry_price]
        target = min(targets) if targets else entry_price + abs(entry_price - sl) * 2.0
        reward = target - entry_price
    else:
        targets = [x for x in supports if x < entry_price]
        target = max(targets) if targets else entry_price - abs(entry_price - sl) * 2.0
        reward = entry_price - target

    risk = abs(entry_price - sl)
    if risk <= 0:
        return None

    return {"target": target, "rr": reward / risk}


def planned_trade(h1_rows, m15_rows, setup, entry_price, sl):
    """Compatibility wrapper for live inputs ending in an unfinished candle."""
    return planned_trade_from_closed(
        _closed(m15_rows), setup, entry_price, sl
    )

def build_entry(setup, m15_rows):
    # Closed M15 trigger -> next M15 candle open.
    for c in sorted(m15_rows, key=lambda x: x["time"]):
        if c["time"] > setup["signal_time"]:
            return {"time": c["time"], "price": c["open"]}
    return None
