from __future__ import annotations

from dataclasses import dataclass, field
import pandas as pd

from .filters import FilterConfig, atr_series, in_blocked_hours, squeeze_state
from .hedge_engine import Config, HedgeBacktester
from .costs import CostConfig
from .swings import last_confirmed_swings


@dataclass
class BacktestConfig:
    base_r_points: float = 10.0
    min_sl_spread_pct: float = 0.002
    allow_overlapping_cycles: bool = False
    filter: FilterConfig = field(default_factory=FilterConfig)
    costs: CostConfig = field(default_factory=CostConfig)


def run_backtest(bars: pd.DataFrame, config: BacktestConfig | None = None) -> dict:
    cfg = config or BacktestConfig()
    bars = bars.sort_values("timestamp_utc").reset_index(drop=True).copy()
    if bars.empty:
        raise ValueError("No bars supplied")
    atr = atr_series(bars, cfg.filter.atr_period)
    pivots = last_confirmed_swings(bars)
    blocked_hours = blocked_squeeze = candidates = 0
    signals: list[int] = []
    ratios: list[float] = []
    for i in range(len(bars) - 1):
        # The filter uses the completed signal bar; hour eligibility is checked
        # at the actual next-bar-open execution timestamp.
        if in_blocked_hours(bars.timestamp_utc.iloc[i + 1], cfg.filter):
            blocked_hours += 1
            continue
        allowed, ratio = squeeze_state(bars, i, cfg.filter, atr)
        if not allowed:
            blocked_squeeze += 1
            continue
        candidates += 1
        if ratio is not None:
            ratios.append(ratio)
        signals.append(i + 1)  # close-confirmed signal, next bar open execution
    engine = HedgeBacktester(Config(
        sl_points=cfg.base_r_points, rr=3.0,
        point_value=cfg.costs.point_value, tick_size=cfg.costs.tick_size,
        commission_per_side=cfg.costs.commission_per_side,
        slippage_ticks_per_side=cfg.costs.slippage_ticks_per_side,
        allow_overlapping_cycles=cfg.allow_overlapping_cycles,
        min_sl_spread_pct=cfg.min_sl_spread_pct,
    ))
    cycles = engine.run(bars, signal_indices=signals, pivots=pivots)
    gross_dollars = sum(c["gross_dollars"] for c in cycles)
    costs_dollars = sum(c["costs_dollars"] for c in cycles)
    return {
        "bars": len(bars), "cycles": len(cycles),
        "blocked_hours": blocked_hours, "blocked_squeeze": blocked_squeeze,
        "eligible_signal_bars": candidates, "signals_submitted": len(signals),
        "mean_squeeze_ratio": (sum(ratios) / len(ratios)) if ratios else None,
        "gross_R": sum(c["gross_R"] for c in cycles),
        "net_R": sum(c["net_R"] for c in cycles),
        "gross_dollars": gross_dollars, "net_dollars": gross_dollars - costs_dollars,
        "commission_dollars": sum(c["commission_dollars"] for c in cycles),
        "slippage_dollars": sum(c["slippage_dollars"] for c in cycles),
        "costs_dollars": costs_dollars, "cycle_details": cycles,
    }
