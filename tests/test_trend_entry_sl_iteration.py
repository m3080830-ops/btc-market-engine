import unittest
import strategy


def mirrored_rows(direction, count=12):
    rows = []
    for i in range(count):
        base = 100.0 + i * 0.1
        up_open, up_close = base, (base - 0.03 if i % 2 else base + 0.02)
        if direction == "LONG":
            op, cl = up_open, up_close
        else:
            op, cl = 200.0 - up_open, 200.0 - up_close
        rows.append({"open": op, "close": cl, "high": max(op, cl) + 0.2,
                     "low": min(op, cl) - 0.2, "time": i * 900})
    return rows


class TrendEntryIterationTests(unittest.TestCase):
    def test_pullback_quality_is_symmetric(self):
        long_rows, short_rows = mirrored_rows("LONG"), mirrored_rows("SHORT")
        self.assertEqual(
            strategy._trend_pullback_quality(long_rows, 11, "LONG", 1.0),
            strategy._trend_pullback_quality(short_rows, 11, "SHORT", 1.0),
        )

    def test_serial_counter_direction_candles_are_rejected_both_sides(self):
        for direction in ("LONG", "SHORT"):
            rows = []
            for i in range(8):
                if direction == "LONG":
                    op, cl = 100 + i, 100 + i - 0.2
                else:
                    op, cl = 100 - i, 100 - i + 0.2
                rows.append({"time": i * 900, "open": op, "close": cl,
                             "high": max(op, cl) + 0.2, "low": min(op, cl) - 0.2})
            self.assertFalse(strategy._trend_pullback_quality(rows, 7, direction, 1.0))

    def test_future_candle_cannot_change_pullback_quality(self):
        rows = mirrored_rows("LONG")
        before = strategy._trend_pullback_quality(rows, 11, "LONG", 1.0)
        rows.append({"time": 999999, "open": 1000, "close": 1, "high": 1001, "low": 0})
        after = strategy._trend_pullback_quality(rows, 11, "LONG", 1.0)
        self.assertEqual(before, after)

    def test_invalid_or_incomplete_context_is_rejected(self):
        self.assertFalse(strategy._trend_pullback_quality([], 0, "LONG", 1.0))
        self.assertFalse(strategy._trend_pullback_quality(mirrored_rows("LONG"), 8, "LONG", 0.0))


if __name__ == "__main__":
    unittest.main()
