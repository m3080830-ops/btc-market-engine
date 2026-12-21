import pandas as pd
from research.futures_hedge.signals import EMA20ReturnConfig, build_ema20_return_signals

def make_m1(start, closes, highs=None, lows=None):
    idx = pd.date_range(start, periods=len(closes), freq="1min", tz="UTC")
    highs = highs or [x+0.2 for x in closes]
    lows = lows or [x-0.2 for x in closes]
    return pd.DataFrame({"timestamp_utc":idx,"open":closes,"high":highs,"low":lows,
                         "close":closes,"volume":1})

def test_ema20_contact_requires_prior_impulse_and_executes_after_m15_close():
    closes, highs, lows = [], [], []
    for _ in range(20):
        closes += [100.0]*15; highs += [100.1]*15; lows += [99.9]*15
    closes += [100.3]*15; highs += [100.55]*15; lows += [100.4]*15
    closes += [100.0]*15; highs += [100.1]*15; lows += [99.8]*15
    # Add the first M1 bar after the completed M15 contact candle; that is
    # the earliest executable bar, not the first minute inside the contact.
    closes += [100.0]; highs += [100.1]; lows += [99.9]
    df = make_m1("2026-01-01T08:00:00", closes, highs, lows)
    signals, diag = build_ema20_return_signals(df, EMA20ReturnConfig(min_impulse_pct=0.003))
    assert signals == [len(df)-1]
    assert diag["qualified_impulses"] == 1 and diag["triggers"] == 1

def test_ema20_touch_without_prior_minimum_impulse_does_not_trigger():
    df = make_m1("2026-01-01T08:00:00", [100.0]*(22*15))
    signals, diag = build_ema20_return_signals(df, EMA20ReturnConfig(min_impulse_pct=0.003))
    assert signals == [] and diag["triggers"] == 0

def test_ema20_contact_is_range_intersection_not_close_side():
    closes, highs, lows = [], [], []
    for _ in range(20):
        closes += [100.0]*15; highs += [100.1]*15; lows += [99.9]*15
    closes += [100.4]*15; highs += [100.6]*15; lows += [100.3]*15
    closes += [100.2]*15; highs += [100.3]*15; lows += [99.9]*15
    closes += [100.2]; highs += [100.3]; lows += [99.9]
    df = make_m1("2026-01-01T08:00:00", closes, highs, lows)
    signals, diag = build_ema20_return_signals(df, EMA20ReturnConfig(min_impulse_pct=0.003))
    assert diag["ema20_contacts"] >= 1
    assert signals and signals[0] == len(df)-1
