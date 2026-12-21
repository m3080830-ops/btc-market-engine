# Futures Hedge L+S M1 research prototype

This is an isolated research package. It does not import, alter, or deploy the production MEXC TREND-only crypto bot.

## EMA20 return cycle trigger
- Build completed 15-minute OHLC candles from the M1 source.
- Calculate EMA20 on completed M15 candles only.
- First require price to move at least the tested percentage away from EMA20 (maximum high-to-EMA or EMA-to-low distance, measured against the M15 close).
- A later completed M15 candle triggers when its full range intersects EMA20: low <= EMA20 <= high. Candle close may be above or below EMA20.
- Execute at the first M1 bar open at or after the M15 close. No partial M15 candle or future data is used.
- Test thresholds 0.20%, 0.30%, 0.40%, 0.50%, 0.60%.
- Block new cycles from 00:00 to 07:30 Europe/Warsaw. Existing cycles continue to be managed.
- No overlapping cycles: the next cycle can start only after both legs of the previous cycle are closed.

## Cycle mechanics retained
- Simultaneous LONG + SHORT legs.
- Stop-to-stop spread is max(2 * base_r_points, entry * 0.002); each leg risks half that distance; target is 3R.
- Swing pivots use 2 closed bars on each side and are exposed only on the close of the second right-hand bar.
- Trailing activates only after one leg closes at -1R; the surviving leg trails confirmed swing lows/highs monotonically.
- If stop and target are both inside one candle, stop wins.

## MNQ costs and data
- Yahoo Finance price feed: NQ=F, not a direct MNQ feed.
- P&L simulation uses MNQ $2/point, 0.25-point tick, $0.62 commission per side, and configurable slippage (default one tick per side).
- Four fills per completed cycle: $2.48 commission + $2.00 slippage at one tick/side.
- This is a research simulation, not live execution or evidence of profitability.

## Run
```bash
pip install -r research/futures_hedge/requirements.txt
python -m pytest -q research/futures_hedge/tests
python -m research.futures_hedge.run_ema20_return
```
