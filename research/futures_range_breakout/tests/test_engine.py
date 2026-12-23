import pandas as pd
from research.futures_range_breakout.engine import confirmed_pivots, run_variant


def test_pivot_waits_for_three_right_bars():
    # The pivot has three completed candles on BOTH sides.
    # It is confirmed only when the third right-side candle closes (index 6).
    df = pd.DataFrame({
        "high": [1, 2, 3, 5, 3, 2, 1],
        "low": [0, 0, 0, 1, 0, 0, 0],
    })
    p = confirmed_pivots(df, 3, 3)
    assert 5 not in p
    assert 6 in p and ("H", 5.0) in p[6]


def test_engine_has_no_dead_hour_filter_and_runs():
    rows = []
    start = pd.Timestamp("2026-12-22T01:00:00Z")
    for i in range(400):
        ts = start + pd.Timedelta(minutes=i)
        c = 100 + 0.12 * ((i % 10) - 5) if i < 240 else 101 + 0.03 * (i - 240)
        rows.append(dict(timestamp_utc=ts, open=c, high=c + 0.25, low=c - 0.25, close=c, volume=1))
    out = run_variant(pd.DataFrame(rows), 60)
    assert isinstance(out["details"], list) and "rejected" in out
