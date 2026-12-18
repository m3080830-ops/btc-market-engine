from __future__ import annotations

from dataclasses import dataclass
from datetime import time
from zoneinfo import ZoneInfo
import pandas as pd


@dataclass
class FilterConfig:
    squeeze_lookback: int = 20
    atr_period: int = 14
    squeeze_threshold: float = 4.0
    min_sl_spread_pct: float = 0.002
    timezone: str = "Europe/Warsaw"
    blocked_windows: tuple[tuple[str, str], ...] = (("00:00", "07:30"),)
    use_squeeze: bool = True


def atr_series(bars: pd.DataFrame, period: int = 14) -> pd.Series:
    prev_close = bars["close"].shift(1)
    tr = pd.concat([
        bars["high"] - bars["low"],
        (bars["high"] - prev_close).abs(),
        (bars["low"] - prev_close).abs(),
    ], axis=1).max(axis=1)
    return tr.rolling(period, min_periods=period).mean()


def in_blocked_hours(timestamp, config: FilterConfig) -> bool:
    ts = pd.Timestamp(timestamp)
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    local = ts.tz_convert(ZoneInfo(config.timezone)).time().replace(tzinfo=None)
    for start_s, end_s in config.blocked_windows:
        start, end = time.fromisoformat(start_s), time.fromisoformat(end_s)
        blocked = start <= local < end if start <= end else (local >= start or local < end)
        if blocked:
            return True
    return False


def squeeze_state(bars: pd.DataFrame, index: int, config: FilterConfig,
                  atr: pd.Series | None = None) -> tuple[bool, float | None]:
    if not config.use_squeeze:
        return True, None
    start = index - config.squeeze_lookback + 1
    if start < 0:
        return False, None
    atr = atr if atr is not None else atr_series(bars, config.atr_period)
    atr_value = atr.iloc[index]
    if pd.isna(atr_value) or atr_value <= 0:
        return False, None
    window = bars.iloc[start:index + 1]
    ratio = float(window.high.max() - window.low.min()) / float(atr_value)
    return ratio < config.squeeze_threshold, ratio


def risk_distance(entry: float, base_r_points: float,
                  min_sl_spread_pct: float = 0.002) -> tuple[float, float]:
    if entry <= 0 or base_r_points <= 0 or min_sl_spread_pct < 0:
        raise ValueError("entry/base_r_points must be positive and spread pct non-negative")
    total = max(2.0 * base_r_points, entry * min_sl_spread_pct)
    return total, total / 2.0
