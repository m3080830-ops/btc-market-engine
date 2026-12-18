import pandas as pd
import pytest

from research.futures_hedge.costs import CostConfig
from research.futures_hedge.filters import FilterConfig, in_blocked_hours, risk_distance
from research.futures_hedge.hedge_engine import Config, HedgeBacktester
from research.futures_hedge.swings import confirmed_swings


def bars(rows):
    return pd.DataFrame(rows, columns=["timestamp_utc","open","high","low","close","volume"])


def test_swings_2_left_2_right_available_only_on_second_right_close():
    df = bars([
        ["2026-01-01T00:00:00Z", 10, 11, 9, 10, 1],
        ["2026-01-01T00:01:00Z", 9, 10, 7, 8, 1],
        ["2026-01-01T00:02:00Z", 8, 9, 4, 7, 1],  # swing low center
        ["2026-01-01T00:03:00Z", 8, 10, 6, 9, 1],
        ["2026-01-01T00:04:00Z", 9, 12, 8, 11, 1],  # confirmation close
    ])
    pivots = confirmed_swings(df, 2, 2)
    assert pd.isna(pivots.iloc[3].swing_low)
    assert pivots.iloc[4].swing_low == 4


def test_minimum_sl_to_sl_spread_is_point_two_percent():
    total, r_points = risk_distance(25_000, 10, .002)
    assert total == 50
    assert r_points == 25
    assert 2 * r_points == pytest.approx(25_000 * .002)


def test_risk_distance_uses_base_r_when_it_is_larger_than_percent_floor():
    total, r_points = risk_distance(1_000, 15, .002)
    assert total == 30
    assert r_points == 15


def test_trailing_activates_only_after_one_leg_hits_minus_one_r():
    df = bars([
        ["2026-01-01T00:00:00Z", 100, 101, 99, 100, 1],
        ["2026-01-01T00:01:00Z", 100, 105, 99, 104, 1],
    ])
    bt = HedgeBacktester(Config(sl_points=10, min_sl_spread_pct=0))
    before_stop = bt.run(df, signal_indices=[0])[0]
    assert before_stop["legs"]["LONG"]["trailing"] is False
    assert before_stop["legs"]["SHORT"]["trailing"] is False

    df2 = bars([
        ["2026-01-01T00:00:00Z", 100, 101, 99, 100, 1],
        ["2026-01-01T00:01:00Z", 100, 111, 99, 110, 1],
        ["2026-01-01T00:02:00Z", 110, 112, 108, 111, 1],
    ])
    after_stop = HedgeBacktester(Config(sl_points=10, min_sl_spread_pct=0)).run(df2, signal_indices=[0])[0]
    assert after_stop["legs"]["SHORT"]["exit_reason"] == "SL"
    assert after_stop["legs"]["LONG"]["trailing"] is True


def test_hour_filter_uses_europe_warsaw_and_configurable_windows():
    cfg = FilterConfig(blocked_windows=(("00:00", "07:30"), ("16:55", "17:10")))
    assert in_blocked_hours("2026-01-01T23:30:00Z", cfg)  # 00:30 Warsaw
    assert not in_blocked_hours("2026-01-01T08:00:00Z", cfg)  # 09:00 Warsaw
    assert in_blocked_hours("2026-01-01T16:00:00Z", cfg)  # 17:00 Warsaw


def test_mnq_four_side_costs():
    costs = CostConfig().cycle_costs(4)
    assert costs["commission_dollars"] == pytest.approx(2.48)
    assert costs["slippage_dollars"] == pytest.approx(2.00)
    assert costs["costs_dollars"] == pytest.approx(4.48)


def test_conservative_same_bar_sl_and_tp_resolves_to_sl():
    df = bars([
        ["2026-01-01T00:00:00Z", 100, 131, 89, 100, 1],
    ])
    result = HedgeBacktester(Config(sl_points=10, min_sl_spread_pct=0)).run(df, [0])[0]
    assert result["legs"]["LONG"]["exit_reason"] == "SL"
    assert result["legs"]["SHORT"]["exit_reason"] == "SL"


def test_swing_high_is_also_available_only_after_two_right_bars():
    df = bars([
        ["2026-01-01T00:00:00Z", 10, 11, 9, 10, 1],
        ["2026-01-01T00:01:00Z", 11, 12, 10, 11, 1],
        ["2026-01-01T00:02:00Z", 12, 15, 11, 14, 1],  # swing high center
        ["2026-01-01T00:03:00Z", 14, 13, 10, 11, 1],
        ["2026-01-01T00:04:00Z", 11, 12, 9, 10, 1],   # second right bar close
    ])
    pivots = confirmed_swings(df, 2, 2)
    assert pd.isna(pivots.iloc[3].swing_high)
    assert pivots.iloc[4].swing_high == 15


def test_squeeze_filter_requires_completed_range_and_atr_window():
    from research.futures_hedge.filters import atr_series, squeeze_state
    df = bars([
        ["2026-01-01T00:00:00Z", 100, 100.5, 99.5, 100, 1],
        ["2026-01-01T00:01:00Z", 100, 100.5, 99.5, 100, 1],
    ])
    cfg = FilterConfig(squeeze_lookback=2, atr_period=2, squeeze_threshold=2.0)
    atr = atr_series(df, 2)
    assert squeeze_state(df, 0, cfg, atr)[0] is False
    allowed, ratio = squeeze_state(df, 1, cfg, atr)
    assert allowed is True
    assert ratio == pytest.approx(1.0)


def test_yfinance_multiindex_normalizes_to_common_utc_csv_schema():
    from research.futures_hedge.data_loader import normalize_ohlcv
    columns = pd.MultiIndex.from_product(
        [["Open", "High", "Low", "Close", "Volume"], ["NQ=F"]]
    )
    raw = pd.DataFrame(
        [[100, 102, 99, 101, 50]],
        columns=columns,
        index=pd.to_datetime(["2026-01-01T00:00:00Z"]),
    )
    normalized = normalize_ohlcv(raw)
    assert list(normalized.columns) == [
        "timestamp_utc", "open", "high", "low", "close", "volume"
    ]
    assert normalized.iloc[0].open == 100
    assert str(normalized.iloc[0].timestamp_utc.tz) == "UTC"


def test_external_vendor_csv_uses_same_loader_contract(tmp_path):
    from research.futures_hedge.data_loader import load_csv
    path = tmp_path / "vendor.csv"
    path.write_text(
        "timestamp_utc,open,high,low,close,volume\\n"
        "2026-01-01T00:00:00Z,100,101,99,100.5,12\\n",
        encoding="utf-8",
    )
    loaded = load_csv(path)
    assert len(loaded) == 1
    assert loaded.iloc[0].close == 100.5
    assert str(loaded.iloc[0].timestamp_utc.tz) == "UTC"
