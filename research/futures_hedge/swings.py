from __future__ import annotations

import pandas as pd


def confirmed_swings(bars: pd.DataFrame, left: int = 2, right: int = 2) -> pd.DataFrame:
    """Return swing values at their availability bar (center + right); no future leak."""
    if left < 1 or right < 1:
        raise ValueError("left and right must be >= 1")
    out = pd.DataFrame(index=bars.index, columns=["swing_low", "swing_high"])
    out["swing_low"] = float("nan")
    out["swing_high"] = float("nan")
    for center in range(left, len(bars) - right):
        available = center + right
        lows = bars.low.iloc[center-left:center+right+1]
        highs = bars.high.iloc[center-left:center+right+1]
        if bars.low.iloc[center] == lows.min() and (lows == lows.min()).sum() == 1:
            out.iloc[available, out.columns.get_loc("swing_low")] = float(bars.low.iloc[center])
        if bars.high.iloc[center] == highs.max() and (highs == highs.max()).sum() == 1:
            out.iloc[available, out.columns.get_loc("swing_high")] = float(bars.high.iloc[center])
    return out


def last_confirmed_swings(bars: pd.DataFrame, left: int = 2, right: int = 2) -> pd.DataFrame:
    pivots = confirmed_swings(bars, left, right)
    return pivots.ffill()
