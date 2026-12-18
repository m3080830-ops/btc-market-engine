# Futures Hedge L+S M1 research prototype

This package is isolated from the production MEXC TREND-only strategy. It does not import or modify `strategy.py`, `main.py`, or `mexc_futures_live.py`.

## Data contract
CSV columns: `timestamp_utc,open,high,low,close,volume`. Use `data_loader.load_csv(path)` for yfinance, Dukascopy, Databento, or any other feed exported to this schema. Download: `python research/futures_hedge/data_loader.py --symbol NQ=F`.

## Run
```bash
pip install -r research/futures_hedge/requirements.txt
python -m pytest -q research/futures_hedge/tests
python research/futures_hedge/run_backtest.py
```

Defaults: MNQ point value $2/point, tick 0.25, $0.62 per side, one tick slippage per side, 10-point initial stop and 3R target.

The initial run is deliberately a one-cycle mechanics smoke test (one simultaneous L+S cycle from the first bar), not an optimized entry strategy. A meaningful multi-cycle performance test requires a defined cycle-entry signal. The Actions workflow downloads the latest available seven-day 1-minute NQ=F data and publishes the JSON/CSV as an artifact.
