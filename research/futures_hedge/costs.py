from __future__ import annotations
from dataclasses import dataclass


@dataclass(frozen=True)
class CostConfig:
    point_value: float = 2.0
    tick_size: float = 0.25
    commission_per_side: float = 0.62
    slippage_ticks_per_side: float = 1.0

    @property
    def slippage_dollars_per_side(self) -> float:
        return self.slippage_ticks_per_side * self.tick_size * self.point_value

    def cycle_costs(self, sides: int = 4) -> dict[str, float]:
        commission = sides * self.commission_per_side
        slippage = sides * self.slippage_dollars_per_side
        return {"commission_dollars": commission, "slippage_dollars": slippage,
                "costs_dollars": commission + slippage}
