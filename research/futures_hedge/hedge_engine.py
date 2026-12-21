from __future__ import annotations
from dataclasses import dataclass, asdict
from typing import Optional
import pandas as pd

from .swings import confirmed_swings


@dataclass
class Config:
    sl_points: float = 10.0
    rr: float = 3.0
    tp_enabled: bool = True
    point_value: float = 2.0
    tick_size: float = 0.25
    commission_per_side: float = 0.62
    slippage_ticks_per_side: float = 1.0
    pivot_left: int = 2
    pivot_right: int = 2
    min_sl_spread_pct: float = 0.002
    allow_overlapping_cycles: bool = False


@dataclass
class Leg:
    side: str
    entry: float
    sl: float
    tp: Optional[float]
    active: bool = True
    exit_price: Optional[float] = None
    exit_reason: Optional[str] = None
    trailing: bool = False
    realized_points: float = 0.0


class HedgeBacktester:
    def __init__(self, config: Config | None = None):
        self.cfg = config or Config()
        if self.cfg.sl_points <= 0 or self.cfg.rr <= 0 or self.cfg.tick_size <= 0:
            raise ValueError("sl_points, rr and tick_size must be positive")
        if self.cfg.min_sl_spread_pct < 0:
            raise ValueError("min_sl_spread_pct must be non-negative")
        if self.cfg.pivot_left < 1 or self.cfg.pivot_right < 1:
            raise ValueError("pivot_left and pivot_right must be >= 1")
        self.cycles = []

    def _exit(self, leg: Leg, price: float, reason: str):
        leg.active = False
        leg.exit_price = price
        leg.exit_reason = reason
        leg.realized_points = (price - leg.entry) if leg.side == "LONG" else (leg.entry - price)

    def run(self, bars: pd.DataFrame, signal_indices=None, pivots: pd.DataFrame | None = None):
        required = {"timestamp_utc", "open", "high", "low", "close", "volume"}
        if not required.issubset(bars.columns):
            raise ValueError(f"bars must contain {sorted(required)}")
        bars = bars.sort_values("timestamp_utc").reset_index(drop=True)
        if bars.empty:
            return []
        if pivots is None:
            pivots = confirmed_swings(bars, self.cfg.pivot_left, self.cfg.pivot_right)
        else:
            pivots = pivots.reset_index(drop=True)
        signals = sorted(set(signal_indices if signal_indices is not None else [0]))
        i, n, signal_pos = 0, len(bars), 0
        while i < n and signal_pos < len(signals):
            while signal_pos < len(signals) and signals[signal_pos] < i:
                signal_pos += 1
            if signal_pos >= len(signals):
                break
            start_i = signals[signal_pos]
            if start_i < i or start_i >= n:
                signal_pos += 1
                continue
            entry = float(bars.iloc[start_i].open)
            total_spread = max(2.0 * self.cfg.sl_points, entry * self.cfg.min_sl_spread_pct)
            r_points = total_spread / 2.0
            long_tp = entry + self.cfg.rr * r_points if self.cfg.tp_enabled else None
            short_tp = entry - self.cfg.rr * r_points if self.cfg.tp_enabled else None
            long = Leg("LONG", entry, entry-r_points, long_tp)
            short = Leg("SHORT", entry, entry+r_points, short_tp)
            legs = {"LONG": long, "SHORT": short}
            trail_active = False
            j = start_i
            while j < n and any(x.active for x in legs.values()):
                bar = bars.iloc[j]
                # Conservative OHLC assumption: each leg's stop wins if its SL and TP
                # are both touched in the same candle.
                for leg in legs.values():
                    if not leg.active:
                        continue
                    if leg.side == "LONG":
                        hit_sl = float(bar.low) <= leg.sl
                        hit_tp = leg.tp is not None and float(bar.high) >= leg.tp
                    else:
                        hit_sl = float(bar.high) >= leg.sl
                        hit_tp = leg.tp is not None and float(bar.low) <= leg.tp
                    if hit_sl:
                        self._exit(leg, leg.sl, "SL")
                    elif hit_tp:
                        self._exit(leg, leg.tp, "TP")
                stopped = any((not leg.active and leg.exit_reason == "SL") for leg in legs.values())
                survivor = next((leg for leg in legs.values() if leg.active), None)
                # The surviving leg starts trailing only after the opposing leg is stopped.
                if stopped and survivor is not None and not trail_active:
                    survivor.trailing = True
                    trail_active = True
                # A 2-left / 2-right pivot is available only after the second right
                # M1 candle has closed. A newly moved stop applies from the next candle.
                if trail_active and survivor is not None and j < len(pivots):
                    p_low = pivots.iloc[j].get("swing_low")
                    p_high = pivots.iloc[j].get("swing_high")
                    if survivor.side == "LONG" and pd.notna(p_low):
                        candidate = float(p_low)
                        if candidate > survivor.sl and candidate < float(bar.close):
                            survivor.sl = candidate
                    elif survivor.side == "SHORT" and pd.notna(p_high):
                        candidate = float(p_high)
                        if candidate < survivor.sl and candidate > float(bar.close):
                            survivor.sl = candidate
                if not any(x.active for x in legs.values()):
                    break
                j += 1
            end_i = min(j, n-1)
            for leg in legs.values():
                if leg.active:
                    self._exit(leg, float(bars.iloc[end_i].close), "EOD")
            self.cycles.append(self._summarize(start_i, end_i, legs, r_points))
            signal_pos += 1
            if not self.cfg.allow_overlapping_cycles:
                while signal_pos < len(signals) and signals[signal_pos] <= end_i:
                    signal_pos += 1
            i = end_i + 1
        return self.cycles

    def _summarize(self, start_i, end_i, legs, r_points=None):
        r_points = float(r_points if r_points is not None else self.cfg.sl_points)
        gross_points = sum(x.realized_points for x in legs.values())
        fills = sum(2 for _ in legs.values())
        commission = fills * self.cfg.commission_per_side
        slippage_points = fills * self.cfg.slippage_ticks_per_side * self.cfg.tick_size
        slippage_dollars = slippage_points * self.cfg.point_value
        gross_dollars = gross_points * self.cfg.point_value
        costs = commission + slippage_dollars
        risk_dollars = r_points * self.cfg.point_value
        net_dollars = gross_dollars - costs
        return {
            "start_index": start_i, "end_index": end_i, "r_points": r_points,
            "sl_distance_total": 2.0*r_points,
            "risk_dollars_per_leg": risk_dollars,
            "legs": {k: asdict(v) for k, v in legs.items()},
            "gross_points": gross_points, "gross_dollars": gross_dollars,
            "commission_dollars": commission, "slippage_dollars": slippage_dollars,
            "costs_dollars": costs, "net_dollars": net_dollars,
            "risk_dollars": risk_dollars,
            "gross_R": gross_dollars / risk_dollars,
            "net_R": net_dollars / risk_dollars,
        }
