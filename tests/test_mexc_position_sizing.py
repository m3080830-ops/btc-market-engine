import unittest
from unittest.mock import Mock

import strategy

from mexc_futures_live import (
    MexcLiveError, MexcFuturesLive, calculate_position_sizing,
    build_market_open_payload,
    is_current_m1_entry_candle, MIN_RR,
)


class PositionSizingTests(unittest.TestCase):
    def test_live_and_strategy_minimum_rr_share_one_constant(self):
        self.assertEqual(MIN_RR, strategy.MIN_RR)
        self.assertEqual(MIN_RR, 1.0)

    def make_sizing(self, stop_pct, **overrides):
        entry = 100_000.0
        stop = entry * (1.0 - stop_pct / 100.0)
        args = {
            "entry_price": entry,
            "stop_price": stop,
            "available_balance": 10.0,
            "contract_size": 0.0001,
            "vol_unit": 1,
            "min_vol": 1,
            "contract_max_vol": 50000,
            "taker_fee_rate": 0.0005,
            "slippage_buffer_bps": 5,
            "margin_use_fraction": 0.80,
            "risk_fraction": 0.10,
            "min_leverage": 1,
            "contract_max_leverage": 500,
            "account_max_leverage": 500,
            "risk_limit_rows": [{
                "positionType": 1, "openType": 1, "maxVol": 50000,
                "maxLeverage": 500, "imr": 0.002, "mmr": 0.001
            }],
            "position_type": 1,
            "open_type": 1,
        }
        args.update(overrides)
        return calculate_position_sizing(**args)

    def test_closer_stop_sizes_larger_notional_at_same_risk_budget(self):
        tight = self.make_sizing(0.10)
        wide = self.make_sizing(1.00)
        self.assertLessEqual(tight["leverage"], 500)
        self.assertLess(wide["leverage"], tight["leverage"])
        self.assertGreater(tight["notional_usdt"], wide["notional_usdt"])
        self.assertLessEqual(tight["estimated_total_risk_usdt"], 1.0)
        self.assertLessEqual(wide["estimated_total_risk_usdt"], 1.0)

    def test_risk_matches_paper_price_only_calculation(self):
        result = self.make_sizing(0.10)
        self.assertLessEqual(result["estimated_total_risk_usdt"], 1.0)
        self.assertAlmostEqual(result["estimated_total_risk_usdt"], result["estimated_price_loss_usdt"], places=8)
        # Trading 1R is price loss to the initial SL only. Execution costs
        # remain visible as separate estimates and must not inflate 1R.
        self.assertGreater(result["estimated_round_trip_fees_usdt"], 0.0)
        self.assertGreater(result["estimated_slippage_buffer_usdt"], 0.0)
        self.assertGreater(result["estimated_entry_fee_usdt"], 0.0)

    def test_margin_budget_keeps_at_least_twenty_percent_free_without_fee_adjustment(self):
        result = self.make_sizing(0.10)
        # Fees are reported separately; the initial-margin cap is checked
        # against margin alone, not used to silently resize the 1R volume.
        self.assertLessEqual(result["estimated_initial_margin_usdt"], 8.0)
        self.assertGreaterEqual(result["reserve_after_entry_usdt"], 2.0)

    def test_risk_tier_volume_limit_is_enforced(self):
        with self.assertRaises(MexcLiveError):
            self.make_sizing(
                0.10,
                contract_max_vol=50000,
                risk_limit_rows=[{
                    "positionType": 1, "openType": 1, "maxVol": 10,
                    "maxLeverage": 500, "imr": 0.002, "mmr": 0.001
                }],
            )

    def test_lower_account_leverage_requires_more_margin_or_rejects(self):
        with self.assertRaisesRegex(MexcLiveError, "Full 10% ENTRY-to-SL risk size"):
            self.make_sizing(0.10, account_max_leverage=10)

    def test_hard_leverage_cap_is_500(self):
        result = self.make_sizing(
            0.10,
            contract_max_leverage=1000,
            account_max_leverage=1000,
            risk_limit_rows=[{
                "positionType": 1, "openType": 1, "maxVol": 50000,
                "maxLeverage": 1000, "imr": 0.0, "mmr": 0.001, "mmr": 0.001
            }],
        )
        self.assertLessEqual(result["leverage"], 500)

    def test_margin_shortfall_rejects_instead_of_reducing_risk_size(self):
        with self.assertRaisesRegex(MexcLiveError, "Full 10% ENTRY-to-SL risk size"):
            self.make_sizing(0.10, margin_use_fraction=0.0001)

    def test_minimum_order_volume_cannot_exceed_one_r(self):
        with self.assertRaises(MexcLiveError):
            self.make_sizing(0.10, min_vol=1000)

    def test_invalid_stop_is_rejected(self):
        with self.assertRaises(MexcLiveError):
            self.make_sizing(0.10, stop_price=100000.0)

    def test_sizing_rejects_risk_fraction_above_ten_percent(self):
        with self.assertRaises(MexcLiveError):
            self.make_sizing(0.10, risk_fraction=0.100001)


class MarketOrderPayloadTests(unittest.TestCase):
    def test_long_payload_uses_mexc_futures_fields(self):
        payload = build_market_open_payload(
            direction="LONG", volume=10, leverage=20, position_mode=1,
            external_oid="BTCM123", stop_loss_price=65000.0,
        )
        self.assertEqual(payload["symbol"], "BTC_USDT")
        self.assertEqual(payload["side"], 1)
        self.assertEqual(payload["sideType"], "buy")
        self.assertEqual(payload["positionType"], "long")
        self.assertEqual(payload["type"], 5)
        self.assertEqual(payload["openType"], 1)
        self.assertEqual(payload["positionMode"], 1)
        self.assertEqual(payload["stopLossPrice"], 65000.0)

    def test_short_payload_uses_sell_side(self):
        payload = build_market_open_payload(
            direction="SHORT", volume=10, leverage=20, position_mode=1,
            external_oid="BTCM124", stop_loss_price=70000.0,
        )
        self.assertEqual(payload["side"], 3)
        self.assertEqual(payload["sideType"], "sell")
        self.assertEqual(payload["positionType"], "short")

    def test_invalid_direction_and_one_way_mode_are_rejected(self):
        with self.assertRaises(MexcLiveError):
            build_market_open_payload(
                direction="SOL", volume=10, leverage=20, position_mode=1,
                external_oid="BTCM125", stop_loss_price=70000.0,
            )
        with self.assertRaises(MexcLiveError):
            build_market_open_payload(
                direction="LONG", volume=10, leverage=20, position_mode=2,
                external_oid="BTCM126", stop_loss_price=65000.0,
            )



class FuturesPreflightTests(unittest.TestCase):
    def make_client(self):
        client = object.__new__(MexcFuturesLive)
        client.enabled = True
        client._position_mode = Mock(return_value=1)
        client._usdt_available = Mock(return_value=100.0)
        client._contract = Mock(return_value={
            "contractSize": 0.0001, "volUnit": 1, "minVol": 1,
        })
        client._fee_info = Mock(return_value={"maxLeverage": 100})
        client._risk_limits = Mock(return_value=[
            {"positionType": 1, "openType": 1, "maxVol": 10000, "maxLeverage": 100},
            {"positionType": 2, "openType": 1, "maxVol": 10000, "maxLeverage": 100},
        ])
        client._leverage_info = Mock(side_effect=[
            {"maxLeverageView": 100}, {"maxLeverageView": 100},
        ])
        client._positions = Mock(return_value=[])
        client._request = Mock()
        return client

    def test_preflight_is_read_only_and_keeps_existing_position_manageable(self):
        client = self.make_client()
        client._positions.return_value = [{"symbol": "BTC_USDT", "positionId": 123}]
        result = client.preflight()
        self.assertEqual(result["existing_position_count"], 1)
        self.assertEqual(result["position_mode"], 1)
        self.assertEqual(result["available_usdt"], 100.0)
        self.assertEqual(set(result["side_limits"]), {"LONG", "SHORT"})
        client._request.assert_not_called()

    def test_preflight_blocks_one_way_mode(self):
        client = self.make_client()
        client._position_mode.return_value = 2
        with self.assertRaises(MexcLiveError):
            client.preflight()
        client._usdt_available.assert_not_called()
        client._request.assert_not_called()


class StrategyModelGateTests(unittest.TestCase):
    def test_adapter_rejects_missing_or_legacy_strategy_model_before_execution(self):
        for model in (None, "TREND_ONLY_LEGACY"):
            client = object.__new__(MexcFuturesLive)
            client.enabled = True
            client.symbol = "BTC_USDT"
            client._log = Mock()
            setup = {
                "symbol": "BTC_USDT",
                "signal_time": 1_794_178_140,
                "direction": "LONG",
            }
            if model is not None:
                setup["model"] = model
            result = client.maybe_open(
                setup,
                {"time": 1_794_178_200, "price": 75000.0},
                74625.0,
                1.0,
                75000.0,
                1_794_178_230,
                planned_target=75375.0,
            )
            self.assertFalse(result)
            client._log.assert_called_once()
            self.assertEqual(
                client._log.call_args.kwargs["reason"],
                "unsupported_strategy_model",
            )


class M1LiveEntryFreshnessTests(unittest.TestCase):
    def test_only_current_m1_candle_is_eligible(self):
        now = 1_794_178_205
        current_open = (now // 60) * 60
        self.assertTrue(is_current_m1_entry_candle(current_open, now))
        self.assertFalse(is_current_m1_entry_candle(current_open - 60, now))
        self.assertFalse(is_current_m1_entry_candle(current_open - 4 * 60, now))
        self.assertFalse(is_current_m1_entry_candle(current_open + 60, now))

    def test_invalid_timestamps_are_not_eligible(self):
        self.assertFalse(is_current_m1_entry_candle(None, 1_794_178_205))
        self.assertFalse(is_current_m1_entry_candle("bad", 1_794_178_205))
        self.assertFalse(is_current_m1_entry_candle(0, 1_794_178_205))

    def test_maybe_open_skips_old_signal_before_any_exchange_or_database_call(self):
        client = object.__new__(MexcFuturesLive)
        client.enabled = True
        client.symbol = "BTC_USDT"
        client._log = Mock()

        now = 1_794_178_205
        current_open = (now // 60) * 60
        result = client.maybe_open(
            {"symbol": "BTC_USDT", "signal_time": current_open - 60 - 900, "direction": "SHORT", "model": "EMA9_EMA18_M15_DOUBLE_BREAK"},
            {"time": current_open - 60, "price": 75_565.5},
            75_910.97,
            2.0,
            74_500.0,
            now,
            planned_target=75_220.0,
        )

        self.assertFalse(result)
        client._log.assert_called_once()
        logged = client._log.call_args
        self.assertEqual(logged.args[0], "ENTRY_SKIPPED")
        self.assertEqual(logged.kwargs["reason"], "stale_entry_candle")
        self.assertEqual(logged.kwargs["current_m1_candle"], current_open)
        self.assertEqual(logged.kwargs["age_seconds"], now - (current_open - 60))

    def test_maybe_open_rejects_m1_entry_more_than_one_bar_after_signal_close(self):
        client = object.__new__(MexcFuturesLive)
        client.enabled = True
        client.symbol = "BTC_USDT"
        client._log = Mock()
        now = 1_794_178_205
        current_open = (now // 60) * 60
        client.maybe_open(
            {"symbol": "BTC_USDT", "signal_time": current_open - 2 * 60 - 900, "direction": "SHORT", "model": "EMA9_EMA18_M15_DOUBLE_BREAK"},
            {"time": current_open, "price": 75_565.5},
            75_910.97,
            2.0,
            74_500.0,
            now,
            planned_target=75_220.0,
        )
        client._log.assert_called_once()
        self.assertEqual(
            client._log.call_args.kwargs["reason"],
            "entry_too_late_after_signal_close",
        )


if __name__ == "__main__":
    unittest.main()
