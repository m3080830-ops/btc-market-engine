import unittest

import strategy
from strategy_test_fixtures import pattern_fixture


class M15BodyCrossTests(unittest.TestCase):
    def test_short_body_cross_uses_open_and_close_not_wick(self):
        candle={"open":102.0,"high":105.0,"low":98.0,"close":102.0}
        self.assertFalse(strategy._body_crosses(candle,100.0,"SHORT"))
        candle["close"]=99.0
        self.assertTrue(strategy._body_crosses(candle,100.0,"SHORT"))

    def test_long_body_cross_is_mirror_of_short(self):
        short={"open":102.0,"high":103.0,"low":98.0,"close":99.0}
        long={"open":98.0,"high":102.0,"low":97.0,"close":101.0}
        self.assertTrue(strategy._body_crosses(short,100.0,"SHORT"))
        self.assertTrue(strategy._body_crosses(long,100.0,"LONG"))

    def test_first_break_and_reclaim_can_complete_over_two_m15_bars(self):
        f=pattern_fixture("SHORT")
        down=strategy._cross_events(f["rows"],f["ema9"],f["ema18"],"SHORT")
        up=strategy._cross_events(f["rows"],f["ema9"],f["ema18"],"LONG")
        self.assertIn({"start":19,"end":20,"first_line":"EMA9"},down)
        self.assertIn({"start":22,"end":23,"first_line":"EMA18"},up)

    def test_wick_piercing_emas_does_not_count_as_body_cross(self):
        candle={"open":102.0,"high":103.0,"low":98.0,"close":101.5}
        self.assertFalse(strategy._body_crosses(candle,101.0,"SHORT"))
        self.assertFalse(strategy._body_crosses(candle,100.0,"SHORT"))


if __name__=="__main__":
    unittest.main()
