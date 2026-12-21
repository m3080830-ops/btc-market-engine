from __future__ import annotations
from dataclasses import dataclass, field
import pandas as pd
from .filters import FilterConfig, atr_series, in_blocked_hours, squeeze_state
from .hedge_engine import Config, HedgeBacktester
from .costs import CostConfig
from .swings import last_confirmed_swings
from .signals import EMA20ReturnConfig, build_ema20_return_signals

@dataclass
class BacktestConfig:
    base_r_points: float = 10.0
    min_sl_spread_pct: float = 0.002
    allow_overlapping_cycles: bool = False
    rr: float = 3.0
    tp_enabled: bool = True
    pivot_left: int = 2
    pivot_right: int = 2
    filter: FilterConfig = field(default_factory=FilterConfig)
    costs: CostConfig = field(default_factory=CostConfig)

def _run_engine(bars: pd.DataFrame, signals: list[int], cfg: BacktestConfig) -> dict:
    pivots = last_confirmed_swings(bars, cfg.pivot_left, cfg.pivot_right)
    engine = HedgeBacktester(Config(sl_points=cfg.base_r_points, rr=cfg.rr,
        tp_enabled=cfg.tp_enabled, point_value=cfg.costs.point_value, tick_size=cfg.costs.tick_size,
        commission_per_side=cfg.costs.commission_per_side,
        slippage_ticks_per_side=cfg.costs.slippage_ticks_per_side,
        allow_overlapping_cycles=cfg.allow_overlapping_cycles,
        min_sl_spread_pct=cfg.min_sl_spread_pct,
        pivot_left=cfg.pivot_left, pivot_right=cfg.pivot_right))
    cycles = engine.run(bars, signal_indices=signals, pivots=pivots)
    gross = sum(c["gross_dollars"] for c in cycles)
    costs = sum(c["costs_dollars"] for c in cycles)
    net_values = [c["net_dollars"] for c in cycles]
    equity, peak, max_dd = 0.0, 0.0, 0.0
    for value in net_values:
        equity += value
        peak = max(peak, equity)
        max_dd = max(max_dd, peak-equity)
    risk_total = sum(c["risk_dollars_per_leg"] for c in cycles)
    return {"cycles": len(cycles), "gross_R": sum(c["gross_R"] for c in cycles),
        "net_R": sum(c["net_R"] for c in cycles), "gross_dollars": gross,
        "net_dollars": gross-costs, "commission_dollars": sum(c["commission_dollars"] for c in cycles),
        "slippage_dollars": sum(c["slippage_dollars"] for c in cycles),
        "costs_dollars": costs, "max_drawdown_dollars": max_dd,
        "risk_dollars_per_leg_total": risk_total, "cycle_details": cycles}

def run_backtest(bars: pd.DataFrame, config: BacktestConfig | None = None) -> dict:
    """Legacy squeeze-filter diagnostic retained for comparison."""
    cfg = config or BacktestConfig()
    bars = bars.sort_values("timestamp_utc").reset_index(drop=True).copy()
    if bars.empty: raise ValueError("No bars supplied")
    atr = atr_series(bars, cfg.filter.atr_period)
    blocked_hours = blocked_squeeze = candidates = 0
    signals, ratios = [], []
    for i in range(len(bars)-1):
        if in_blocked_hours(bars.timestamp_utc.iloc[i+1], cfg.filter):
            blocked_hours += 1; continue
        allowed, ratio = squeeze_state(bars, i, cfg.filter, atr)
        if not allowed: blocked_squeeze += 1; continue
        candidates += 1
        if ratio is not None: ratios.append(ratio)
        signals.append(i+1)
    return {"bars": len(bars), "blocked_hours": blocked_hours,
        "blocked_squeeze": blocked_squeeze, "eligible_signal_bars": candidates,
        "signals_submitted": len(signals),
        **_run_engine(bars, signals, cfg)}

def run_ema20_return_backtest(bars: pd.DataFrame, min_impulse_pct: float,
                              config: BacktestConfig | None = None) -> dict:
    cfg = config or BacktestConfig(filter=FilterConfig(use_squeeze=False))
    ordered = bars.sort_values("timestamp_utc").reset_index(drop=True).copy()
    if ordered.empty: raise ValueError("No bars supplied")
    signals, diagnostics = build_ema20_return_signals(
        ordered, EMA20ReturnConfig(min_impulse_pct=min_impulse_pct), cfg.filter)
    return {"min_impulse_pct": min_impulse_pct, "min_impulse_percent": min_impulse_pct*100,
        "bars": len(ordered), **diagnostics, "signals_submitted": len(signals),
        **_run_engine(ordered, signals, cfg)}
