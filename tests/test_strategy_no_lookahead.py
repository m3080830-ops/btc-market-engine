import unittest
from unittest.mock import patch

import strategy


def candles(start, step, count, base=100.0):
    return [
        {
            "time": start + i * step,
            "open": base,
            "high": base + 2,
            "low": base - 2,
            "close": base + 0.1,
        }
        for i in range(count)
    ]


class TimestampNormalizationTests(unittest.TestCase):
    def test_seconds_and_milliseconds_normalize_to_same_second(self):
        seconds = 1_798_000_000
        self.assertEqual(strategy._normalize_timestamp(seconds), seconds)
        self.assertEqual(strategy._normalize_timestamp(seconds * 1000), seconds)

    def test_normalize_rows_does_not_mutate_source(self):
        source = candles(1_798_000_000_000, 900_000, 1)
        normalized = strategy._normalize_rows(source)
        self.assertEqual(normalized[0]["time"], 1_798_000_000)
        self.assertEqual(source[0]["time"], 1_798_000_000_000)


class NoLookaheadTests(unittest.TestCase):
    def test_future_candles_cannot_change_latest_setup_at_as_of(self):
        as_of = 1_798_000_000
        h4 = candles(as_of - 20 * 14400, 14400, 20)
        h1 = candles(as_of - 80 * 3600, 3600, 80)
        m15 = candles(as_of - 130 * 900, 900, 130)
        d1 = candles(as_of - 10 * 86400, 86400, 10)

        # The decision boundary includes only fully closed candles.
        # A mocked trend evaluator exposes exactly the data it receives;
        # this isolates and verifies the public function's time filtering.
        def fake_trend(h4_rows, h1_rows, m15_rows, d1_rows, rows_are_closed=False):
            return {
                "model": "TREND_TEST",
                "direction": "LONG",
                "counts": (len(h4_rows), len(h1_rows), len(m15_rows), len(d1_rows)),
                "last_times": tuple(
                    rows[-1]["time"] if rows else None
                    for rows in (h4_rows, h1_rows, m15_rows, d1_rows)
                ),
            }

        with patch.object(strategy, "_trend_signal", side_effect=fake_trend), \
             patch.object(strategy, "_variant_c_allows", return_value=True):
            original = strategy.find_latest_setup(h4, h1, m15, d1, as_of_ts=as_of)

            future_h4 = h4 + candles(as_of + 1, 14400, 5, base=500)
            future_h1 = h1 + candles(as_of + 1, 3600, 5, base=500)
            future_m15 = m15 + candles(as_of + 1, 900, 8, base=500)
            future_d1 = d1 + candles(as_of + 1, 86400, 5, base=500)

            with_future = strategy.find_latest_setup(
                future_h4, future_h1, future_m15, future_d1, as_of_ts=as_of
            )

        self.assertEqual(original, with_future)


if __name__ == "__main__":
    unittest.main()
