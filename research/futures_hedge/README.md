# Futures Hedge L+S M1 research prototype

This is an isolated research package. It does not import, alter, or deploy the production MEXC TREND-only crypto bot.

## Signal
- Completed M15 EMA20 impulse-return signal; execute at first M1 open at/after M15 close.
- Thresholds 0.20%, 0.30%, 0.40%, 0.50%, 0.60%.
- Block new cycles 00:00-07:30 Europe/Warsaw.
- No overlapping cycles.

## Exit variants under test
A. No TP. Open LONG and SHORT together. When either leg hits its symmetric SL, the surviving leg starts trailing. The LONG trails confirmed M1 swing lows; SHORT trails confirmed M1 swing highs.
B. Fixed TP = 1R on both legs. Because the hedge is symmetric, a 1R TP on one side coincides with the opposite leg's 1R SL. A same-bar stop/target ambiguity is resolved conservatively per leg.

## Swing confirmation and no lookahead
- Swing pivots require 2 completed M1 candles to the left and 2 completed M1 candles to the right.
- The pivot is exposed only when the second right-hand candle closes.
- A trailing stop update is made at that close and becomes active from the next M1 candle.
- Stops only move in the favorable direction.

## Risk and MNQ
- MNQ contracts are whole units; simulation uses 1 MNQ per leg, $2/point, 0.25 tick.
- Both legs use the same entry and equal absolute stop distance, so nominal per-leg dollar risk is symmetric.
- Stop distance = max(base R points, 0.1% of entry) for each leg in this experiment.
- Commission $0.62 per side and default one tick slippage per side.
- Yahoo Finance NQ=F is the price feed; P&L is modeled using MNQ multiplier. This is a research simulation, not live execution or evidence of profitability.

## Run
```bash
pip install -r research/futures_hedge/requirements.txt
python -m pytest -q research/futures_hedge/tests
python -m research.futures_hedge.run_exit_variants
```
