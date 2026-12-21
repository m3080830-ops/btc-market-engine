from __future__ import annotations
from dataclasses import dataclass
import pandas as pd
from .filters import FilterConfig, in_blocked_hours

@dataclass(frozen=True)
class EMA20ReturnConfig:
    min_impulse_pct: float = 0.003
    ema_period: int = 20
    timeframe: str = "15min"

def build_ema20_return_signals(bars: pd.DataFrame, config: EMA20ReturnConfig | None = None,
                               hour_filter: FilterConfig | None = None) -> tuple[list[int], dict]:
    """Completed M15 EMA20 impulse -> later EMA20 range-contact; execute next M1 open."""
    cfg = config or EMA20ReturnConfig()
    if cfg.min_impulse_pct < 0:
        raise ValueError("min_impulse_pct must be non-negative")
    ordered = bars.sort_values("timestamp_utc").reset_index(drop=True).copy()
    if ordered.empty:
        return [], {"m15_bars": 0, "ema_ready_bars": 0, "ema20_contacts": 0,
                    "qualified_impulses": 0, "triggers": 0, "blocked_hours": 0}
    times = pd.to_datetime(ordered.timestamp_utc, utc=True)
    m1 = ordered.set_index(times)
    m15 = m1.resample(cfg.timeframe, label="right", closed="left").agg(
        open=("open", "first"), high=("high", "max"), low=("low", "min"),
        close=("close", "last"), volume=("volume", "sum"), count=("close", "count"))
    m15 = m15[m15["count"] == 15].dropna(subset=["open", "high", "low", "close"])
    m15["ema20"] = m15.close.ewm(span=cfg.ema_period, adjust=False, min_periods=cfg.ema_period).mean()
    index_by_time = {ts: i for i, ts in enumerate(times)}
    signals, max_up_pct, max_down_pct = [], 0.0, 0.0
    ready = contacts = qualified = blocked = 0
    filter_cfg = hour_filter or FilterConfig(use_squeeze=False)
    for close_time, row in m15.iterrows():
        ema = row.ema20
        if pd.isna(ema):
            continue
        ready += 1
        high, low, close = float(row.high), float(row.low), float(row.close)
        if low <= float(ema) <= high:
            contacts += 1
            if max(max_up_pct, max_down_pct) >= cfg.min_impulse_pct:
                qualified += 1
                execution_index = index_by_time.get(close_time)
                if execution_index is not None:
                    if in_blocked_hours(times.iloc[execution_index], filter_cfg):
                        blocked += 1
                    else:
                        signals.append(execution_index)
            max_up_pct = max_down_pct = 0.0
        else:
            denominator = max(abs(close), 1e-12)
            max_up_pct = max(max_up_pct, max(0.0, high-float(ema))/denominator)
            max_down_pct = max(max_down_pct, max(0.0, float(ema)-low)/denominator)
    return sorted(set(signals)), {"m15_bars": int(len(m15)), "ema_ready_bars": ready,
        "ema20_contacts": contacts, "qualified_impulses": qualified,
        "triggers": len(signals), "blocked_hours": blocked}
