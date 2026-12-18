import pandas as pd
from research.futures_hedge.hedge_engine import Config, HedgeBacktester, Leg

def bars(rows):
    return pd.DataFrame(rows, columns=["timestamp_utc","open","high","low","close","volume"])

def test_opens_both_legs_same_price_rr_1_to_3():
    bt = HedgeBacktester(Config(sl_points=10, rr=3))
    data = bars([["2026-01-01T00:00:00Z",100,101,99,100,1],
                 ["2026-01-01T00:01:00Z",100,100,100,100,1]])
    result = bt.run(data, signal_indices=[0])[0]
    legs = result["legs"]
    assert legs["LONG"]["entry"] == legs["SHORT"]["entry"] == 100
    assert legs["LONG"]["sl"] == 90 and legs["LONG"]["tp"] == 130
    assert legs["SHORT"]["sl"] == 110 and legs["SHORT"]["tp"] == 70

def test_trailing_only_after_losing_leg_closes_at_minus_one_r():
    bt = HedgeBacktester(Config(sl_points=10, rr=3))
    data = bars([["2026-01-01T00:00:00Z",100,101,99,100,1],
                 ["2026-01-01T00:01:00Z",100,100,89,95,1]])
    result = bt.run(data, signal_indices=[0])[0]
    legs = result["legs"]
    assert legs["LONG"]["exit_reason"] == "SL"
    assert legs["SHORT"]["trailing"] is True

def test_pivot_is_not_available_until_right_confirmation_bar_closes():
    bt = HedgeBacktester(Config(pivot_left=2, pivot_right=2))
    df = bars([
        ["2026-01-01T00:00:00Z",10,11,9,10,1],
        ["2026-01-01T00:01:00Z",10,11,8,9,1],
        ["2026-01-01T00:02:00Z",9,10,5,8,1],
        ["2026-01-01T00:03:00Z",8,10,7,9,1],
        ["2026-01-01T00:04:00Z",9,11,8,10,1],
    ])
    assert bt._confirmed_pivots(df, 3)[0] is None
    assert bt._confirmed_pivots(df, 4)[0] == 5

def test_costs_four_sides_cycle_commission_and_slippage():
    bt = HedgeBacktester(Config(sl_points=10, point_value=2, tick_size=.25,
                                commission_per_side=.62, slippage_ticks_per_side=1))
    result = bt._summarize(0, 1, {
        "LONG": Leg("LONG",100,90,130,False,110,"TP",False,10),
        "SHORT": Leg("SHORT",100,110,70,False,110,"SL",False,-10),
    })
    assert result["commission_dollars"] == 2.48
    assert result["slippage_dollars"] == 2.00
    assert result["costs_dollars"] == 4.48

def test_yfinance_multilevel_columns_normalize_to_vendor_csv_contract():
    from research.futures_hedge.data_loader import normalize_ohlcv
    cols = pd.MultiIndex.from_product([["Open","High","Low","Close","Volume"], ["NQ=F"]])
    frame = pd.DataFrame([[100,102,99,101,50]], columns=cols,
                         index=pd.to_datetime(["2026-01-01T00:00:00Z"]))
    normalized = normalize_ohlcv(frame)
    assert list(normalized.columns) == ["timestamp_utc","open","high","low","close","volume"]
    assert normalized.iloc[0]["open"] == 100
