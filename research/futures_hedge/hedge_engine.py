from __future__ import annotations
from dataclasses import dataclass, asdict
from typing import Optional
import pandas as pd

@dataclass
class Config:
    sl_points: float = 10.0
    rr: float = 3.0
    point_value: float = 2.0
    tick_size: float = 0.25
    commission_per_side: float = 0.62
    slippage_ticks_per_side: float = 1.0
    pivot_left: int = 2
    pivot_right: int = 2

@dataclass
class Leg:
    side: str
    entry: float
    sl: float
    tp: float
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
        self.cycles = []

    def _confirmed_pivots(self, bars: pd.DataFrame, i: int):
        """Return pivots whose right-hand confirmation bar is i; only closed bars <= i are used."""
        l, r = self.cfg.pivot_left, self.cfg.pivot_right
        center = i - r
        if center < l or i >= len(bars):
            return None, None
        lows = bars["low"].iloc[center-l:center+r+1].tolist()
        highs = bars["high"].iloc[center-l:center+r+1].tolist()
        # Strict comparisons avoid ambiguous equal-high/low plateaus.
        pivot_low = bars["low"].iloc[center] if all(lows[r] < v for j, v in enumerate(lows) if j != l) else None
        pivot_high = bars["high"].iloc[center] if all(highs[l] > v for j, v in enumerate(highs) if j != l) else None
        return pivot_low, pivot_high

    def _exit(self, leg: Leg, price: float, reason: str):
        leg.active = False
        leg.exit_price = price
        leg.exit_reason = reason
        leg.realized_points = (price - leg.entry) if leg.side == "LONG" else (leg.entry - price)

    def run(self, bars: pd.DataFrame, signal_indices=None):
        required = {"timestamp_utc", "open", "high", "low", "close", "volume"}
        if not required.issubset(bars.columns):
            raise ValueError(f"bars must contain {sorted(required)}")
        bars = bars.sort_values("timestamp_utc").reset_index(drop=True)
        if bars.empty:
            return []
        signals = set(signal_indices if signal_indices is not None else [0])
        i, n = 0, len(bars)
        while i < n:
            if i not in signals:
                i += 1
                continue
            entry = float(bars.iloc[i].open)
            d, sl = self.cfg.sl_points, self.cfg.sl_points
            long = Leg("LONG", entry, entry-sl, entry+self.cfg.rr*d)
            short = Leg("SHORT", entry, entry+sl, entry-self.cfg.rr*d)
            legs = {"LONG": long, "SHORT": short}
            trail_active = False
            last_pivot_low = last_pivot_high = None
            start_i = i
            j = i
            while j < n and any(x.active for x in legs.values()):
                bar = bars.iloc[j]
                # Apply stop/target tests before any newly confirmed pivot can move a stop.
                for leg in legs.values():
                    if not leg.active:
                        continue
                    if leg.side == "LONG":
                        hit_sl, hit_tp = float(bar.low) <= leg.sl, float(bar.high) >= leg.tp
                    else:
                        hit_sl, hit_tp = float(bar.high) >= leg.sl, float(bar.low) <= leg.tp
                    if hit_sl:  # conservative when SL and TP are both touched in one M1 bar
                        self._exit(leg, leg.sl, "SL")
                    elif hit_tp:
                        self._exit(leg, leg.tp, "TP")
                stopped = [x for x in legs.values() if not x.active and x.exit_reason == "SL"]
                if stopped and not trail_active:
                    survivor = next((x for x in legs.values() if x.active), None)
                    if survivor is not None:
                        # For a symmetric hedge, the surviving leg is at +1R only if
                        # the bar's range has crossed its +1R threshold.
                        at_plus_r = (float(bar.high) >= survivor.entry + d) if survivor.side == "LONG" else (float(bar.low) <= survivor.entry - d)
                        if at_plus_r:
                            survivor.trailing = True
                            trail_active = True
                # A pivot is usable only at its right-confirmation candle close.
                if j >= start_i and trail_active:
                    p_low, p_high = self._confirmed_pivots(bars, j)
                    survivor = next((x for x in legs.values() if x.active), None)
                    if survivor:
                        if survivor.side == "LONG" and p_low is not None:
                            candidate = float(p_low)
                            if candidate > survivor.sl and candidate < float(bar.close):
                                survivor.sl = candidate
                        elif survivor.side == "SHORT" and p_high is not None:
                            candidate = float(p_high)
                            if candidate < survivor.sl and candidate > float(bar.close):
                                survivor.sl = candidate
                if not any(x.active for x in legs.values()):
                    break
                j += 1
            # Mark remaining leg to last close, if data ends before exit.
            for leg in legs.values():
                if leg.active:
                    px = float(bars.iloc[min(j, n-1)].close)
                    self._exit(leg, px, "EOD")
            self.cycles.append(self._summarize(start_i, min(j, n-1), legs))
            i = max(j + 1, start_i + 1)
        return self.cycles

    def _summarize(self, start_i, end_i, legs):
        gross_points = sum(x.realized_points for x in legs.values())
        # Four fills per completed L+S cycle; entry and exit on both legs.
        fills = sum(2 for _ in legs.values())
        commission = fills * self.cfg.commission_per_side
        slippage_points = fills * self.cfg.slippage_ticks_per_side * self.cfg.tick_size
        slippage_dollars = slippage_points * self.cfg.point_value
        gross_dollars = gross_points * self.cfg.point_value
        costs = commission + slippage_dollars
        net_dollars = gross_dollars - costs
        return {
            "start_index": start_i, "end_index": end_i,
            "legs": {k: asdict(v) for k, v in legs.items()},
            "gross_points": gross_points, "gross_dollars": gross_dollars,
            "commission_dollars": commission, "slippage_dollars": slippage_dollars,
            "costs_dollars": costs, "net_dollars": net_dollars,
            "gross_R": gross_points / self.cfg.sl_points,
            "net_R": net_dollars / (self.cfg.sl_points * self.cfg.point_value),
        }
