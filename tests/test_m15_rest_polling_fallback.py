import sqlite3
import unittest

from m15_polling import (
    claim_m15_close,
    claim_m15_close_after_success,
    last_claimed_m15_close,
    m15_poll_interval_seconds,
)


class M15RestPollingFallbackTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")

    def tearDown(self):
        self.conn.close()

    def test_rest_claim_succeeds_without_any_websocket_event(self):
        # Models a WS 403: no WS callback is received, but REST observes the
        # next M15 boundary and can independently claim/trigger its analysis.
        self.assertTrue(
            claim_m15_close(
                self.conn, "BTC_USDT", 1_797_939_900,
                source="REST_POLL", triggered_at=1_797_939_907,
            )
        )
        self.assertEqual(last_claimed_m15_close(self.conn, "BTC_USDT"), 1_797_939_900)


    def test_failed_analysis_does_not_advance_cursor_and_can_retry(self):
        self.assertFalse(claim_m15_close_after_success(
            self.conn, "BTC_USDT", 1_797_939_900,
            source="REST_POLL", triggered_at=1_797_939_907,
            analysis_succeeded=False,
        ))
        self.assertEqual(last_claimed_m15_close(self.conn, "BTC_USDT"), 0)
        self.assertTrue(claim_m15_close_after_success(
            self.conn, "BTC_USDT", 1_797_939_900,
            source="REST_POLL", triggered_at=1_797_939_915,
            analysis_succeeded=True,
        ))
        self.assertEqual(last_claimed_m15_close(self.conn, "BTC_USDT"), 1_797_939_900)

    def test_same_candle_is_not_claimed_twice_across_sources(self):
        self.assertTrue(
            claim_m15_close(
                self.conn, "BTC_USDT", 1_797_939_900,
                source="REST_POLL", triggered_at=1_797_939_907,
            )
        )
        self.assertFalse(
            claim_m15_close(
                self.conn, "BTC_USDT", 1_797_939_900,
                source="WS", triggered_at=1_797_939_910,
            )
        )

    def test_older_candle_cannot_move_cursor_backwards(self):
        self.assertTrue(
            claim_m15_close(
                self.conn, "BTC_USDT", 1_797_940_800,
                source="REST_POLL", triggered_at=1_797_940_805,
            )
        )
        self.assertFalse(
            claim_m15_close(
                self.conn, "BTC_USDT", 1_797_939_900,
                source="WS", triggered_at=1_797_940_810,
            )
        )

    def test_symbols_have_independent_cursors(self):
        self.assertTrue(
            claim_m15_close(
                self.conn, "BTC_USDT", 1_797_939_900,
                source="REST_POLL", triggered_at=1_797_939_907,
            )
        )
        self.assertTrue(
            claim_m15_close(
                self.conn, "ETH_USDT", 1_797_939_900,
                source="REST_POLL", triggered_at=1_797_939_907,
            )
        )

    def test_polling_is_faster_near_m15_boundary(self):
        self.assertEqual(m15_poll_interval_seconds(1_797_939_905), 8)
        self.assertEqual(m15_poll_interval_seconds(1_797_940_000), 25)
        self.assertEqual(m15_poll_interval_seconds(1_797_940_795), 8)


if __name__ == "__main__":
    unittest.main()
