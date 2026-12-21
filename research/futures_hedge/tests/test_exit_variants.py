import pandas as pd
from research.futures_hedge.hedge_engine import Config, HedgeBacktester

def _bars(rows):
    return pd.DataFrame(rows, columns=["timestamp_utc","open","high","low","close","volume"])

def test_trailing_variant_has_no_take_profit_and_activates_after_opposite_sl():
    df = _bars([
        ["2026-01-01T00:00:00Z",100,101,99,100,1],
        ["2026-01-01T00:01:00Z",100,111,100,110,1],
        ["2026-01-01T00:02:00Z",110,114,108,113,1],
        ["2026-01-01T00:03:00Z",113,116,112,115,1],
        ["2026-01-01T00:04:00Z",115,117,113,116,1],
    ])
    result = HedgeBacktester(Config(sl_points=10,min_sl_spread_pct=0,rr=1,tp_enabled=False)).run(df,[0])[0]
    assert result["legs"]["SHORT"]["exit_reason"] == "SL"
    assert result["legs"]["LONG"]["trailing"] is True
    assert result["legs"]["LONG"]["tp"] is None

def test_fixed_tp_one_r_closes_opposite_leg_at_same_symmetric_level():
    df = _bars([
        ["2026-01-01T00:00:00Z",100,101,99,100,1],
        ["2026-01-01T00:01:00Z",100,111,99,110,1],
    ])
    result = HedgeBacktester(Config(sl_points=10,min_sl_spread_pct=0,rr=1,tp_enabled=True)).run(df,[0])[0]
    assert result["legs"]["LONG"]["exit_reason"] == "TP"
    assert result["legs"]["SHORT"]["exit_reason"] == "SL"
    assert result["legs"]["LONG"]["exit_price"] == 110
    assert result["legs"]["SHORT"]["exit_price"] == 110

def test_pair_sl_risk_is_symmetric_per_leg():
    df = _bars([["2026-01-01T00:00:00Z",25000,25001,24999,25000,1]])
    result = HedgeBacktester(Config(sl_points=10,min_sl_spread_pct=.002)).run(df,[0])[0]
    assert result["legs"]["LONG"]["entry"] == result["legs"]["SHORT"]["entry"]
    assert result["r_points"] == 25
    assert result["risk_dollars_per_leg"] == 50
    assert result["legs"]["LONG"]["entry"]-result["legs"]["LONG"]["sl"] == result["legs"]["SHORT"]["sl"]-result["legs"]["SHORT"]["entry"]
