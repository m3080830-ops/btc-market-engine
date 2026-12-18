# Futures Hedge L+S M1 research prototype

This is an isolated research package. It does not import, alter, or deploy the production MEXC TREND-only crypto bot.

## Data
Normalized CSV contract: `timestamp_utc,open,high,low,close,volume`. Timestamps are UTC. Download the latest available seven days of 1-minute `NQ=F` data with:

```bash
python research/futures_hedge/data_loader.py --symbol NQ=F
```

Or pass `--csv path/to/vendor.csv` to `run_backtest.py` for Dukascopy/Databento or another source using the same column contract.

## Model
- Both MNQ-simulated legs open at the next bar open after a close-confirmed squeeze/time-filter signal.
- Stop-to-stop spread is `max(2 * base_r_points, entry * 0.002)`; each leg risks half that distance; target is 3R.
- Swing pivots use 2 closed bars on each side and are exposed only on the close of the second right-hand bar.
- Trailing activates only after one leg closes at -1R; the surviving leg trails confirmed swing lows/highs monotonically.
- If stop and target are both inside one candle, stop wins.
- Overlapping cycles are disabled by default.
- Hours are evaluated in Europe/Warsaw; default blocked interval 00:00–07:30, with additional windows configurable.

## MNQ costs
$2/point, 0.25-point tick ($0.50/tick), $0.62 per side, and configurable slippage (default one tick per side). Four fills per completed hedge cycle produce $2.48 commission and $2.00 slippage, $4.48 total.

## Run
```bash
pip install -r research/futures_hedge/requirements.txt
python -m pytest -q research/futures_hedge/tests
python research/futures_hedge/run_backtest.py
```

The report runs the same seven-day bars twice: with the squeeze filter and as a diagnostic without squeeze. This is a rule-based research simulation, not live MNQ execution or evidence of profitability. The Yahoo feed is NQ=F; the P&L multiplier models MNQ.
