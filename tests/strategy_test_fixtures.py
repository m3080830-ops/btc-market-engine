from unittest.mock import patch

import strategy


def pattern_fixture(direction="SHORT", slope_valid=True):
    """Deterministic mirrored double-break sequence for integration tests."""
    pattern_rows = [
        {"time": i * 900, "open": 102.0, "high": 103.0, "low": 101.0, "close": 102.0}
        for i in range(17)
    ]
    prefix_rows = [
        {"time": (i + 1) * 900, "open": 102.0, "high": 103.0, "low": 101.0, "close": 102.0}
        for i in range(14)
    ]
    overrides = {
        0: (102.0, 103.0, 101.0, 102.0),
        1: (103.0, 104.0, 102.0, 103.0),
        2: (104.0, 105.0, 103.0, 104.0),
        3: (103.0, 103.5, 102.5, 103.0),
        4: (102.0, 102.5, 101.5, 102.0),
        5: (102.0, 102.5, 101.5, 102.0),
        6: (102.0, 102.0, 100.2, 100.5),
        7: (100.5, 100.6, 98.9, 99.0),
        8: (99.0, 99.3, 98.8, 99.0),
        9: (99.0, 100.6, 98.9, 100.5),
        10: (100.5, 101.6, 100.4, 101.5),
        11: (101.5, 101.8, 101.0, 101.5),
        12: (101.5, 102.5, 101.3, 102.0),
        13: (102.0, 102.2, 101.7, 102.1),
        14: (102.1, 102.1, 101.5, 102.0),
        15: (102.0, 102.1, 100.4, 100.5),
        16: (100.5, 100.6, 98.9, 99.0),
    }
    for i, (opening, high, low, close) in overrides.items():
        pattern_rows[i].update(
            time=(i + 15) * 900,
            open=opening, high=high, low=low, close=close,
        )
    short_rows = prefix_rows + pattern_rows

    ema9_short = [101.0] * len(prefix_rows) + [101.0] * len(pattern_rows)
    ema18_short = [100.0] * len(prefix_rows) + [100.0] * len(pattern_rows)
    if slope_valid:
        ema9_short[-1] = 100.9
        ema18_short[-1] = 99.9
    else:
        ema9_short[-1] = 101.1
        ema18_short[-1] = 100.1

    short_high_pivots = [
        {
            "index": 16, "price": 105.0, "range": 2.0,
            "confirmed_index": 18, "time": 15300, "confirmed_time": 18000,
        },
        {
            "index": 26, "price": 102.5, "range": 1.2,
            "confirmed_index": 28, "time": 24300, "confirmed_time": 27000,
        },
    ]

    if direction == "SHORT":
        return {
            "rows": short_rows,
            "ema9": ema9_short,
            "ema18": ema18_short,
            "high_pivots": short_high_pivots,
            "low_pivots": [],
        }

    if direction != "LONG":
        raise ValueError("direction must be LONG or SHORT")

    long_rows = []
    for row in short_rows:
        long_rows.append({
            "time": row["time"],
            "open": 200.0 - row["open"],
            "high": 200.0 - row["low"],
            "low": 200.0 - row["high"],
            "close": 200.0 - row["close"],
        })

    long_ema9 = [200.0 - x for x in ema9_short]
    long_ema18 = [200.0 - x for x in ema18_short]
    long_low_pivots = [
        dict(short_high_pivots[0], price=95.0),
        dict(short_high_pivots[1], price=97.5),
    ]
    return {
        "rows": long_rows,
        "ema9": long_ema9,
        "ema18": long_ema18,
        "high_pivots": [],
        "low_pivots": long_low_pivots,
    }


def detect_pattern(fixture):
    def ema_for_period(_values, period):
        return fixture["ema9"] if period == 9 else fixture["ema18"]

    def pivots_for_side(_rows, side):
        return fixture["high_pivots"] if side == "high" else fixture["low_pivots"]

    with patch.object(strategy, "_ema", side_effect=ema_for_period), patch.object(
        strategy, "_confirmed_pivots", side_effect=pivots_for_side
    ):
        return strategy._detect_setups(fixture["rows"])


class UnreadableRows:
    """Sentinel proving a legacy timeframe parameter is not consulted."""
    def __iter__(self):
        raise AssertionError("higher-timeframe rows must not be read")
    def __len__(self):
        raise AssertionError("higher-timeframe rows must not be inspected")
