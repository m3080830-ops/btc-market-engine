import unittest
from unittest.mock import patch

import strategy


class EntryFilterRelaxationTests(unittest.TestCase):
    def setUp(self):
        self.signal = {
            "model": "TREND_H4_H1_M15",
            "direction": "LONG",
            "signal_time": 1_800_000_000,
            "price": 100.0,
        }
        self.neutral_h1_state = {
            "ok": False,
            "opposes": False,
            "reason": "neutral_or_micro_swing",
        }
        self.neutral_m15_state = {
            "ok": False,
            "opposes": False,
            "reason": "neutral_or_micro_swing",
        }

    def test_relaxed_swing_profile_allows_neutral_h1_without_opposing_structure(self):
        with patch.object(
            strategy, "_swing_structure_state",
            side_effect=[self.neutral_h1_state, self.neutral_m15_state],
        ):
            strict = strategy._trend_swing_structure_allows([], [], "LONG", filter_profile="strict")
        with patch.object(
            strategy, "_swing_structure_state",
            side_effect=[self.neutral_h1_state, self.neutral_m15_state],
        ):
            relaxed = strategy._trend_swing_structure_allows([], [], "LONG", filter_profile="relaxed")
        self.assertFalse(strict["ok"])
        self.assertTrue(relaxed["ok"])

    def test_relaxed_profile_still_rejects_confirmed_opposing_h1_or_m15(self):
        for h1, m15 in (
            (
                {"ok": False, "opposes": True, "reason": "opposing_confirmed_structure"},
                self.neutral_m15_state,
            ),
            (
                self.neutral_h1_state,
                {"ok": False, "opposes": True, "reason": "opposing_confirmed_structure"},
            ),
        ):
            state = {"ok": False, "h1": h1, "m15": m15}
            with patch.object(strategy, "_trend_swing_structure_allows", return_value=state):
                self.assertFalse(
                    strategy._trend_existing_structure_allows(
                        self.signal, [], [], filter_profile="relaxed"
                    )
                )

    def test_audit_diagnostics_count_neutral_h1_unlock_and_variant_c_conflict(self):
        state = {
            "ok": False,
            "h1": self.neutral_h1_state,
            "m15": self.neutral_m15_state,
        }
        diagnostics = strategy.new_entry_filter_diagnostics()
        with (
            patch.object(strategy, "_trend_swing_structure_allows", return_value=state),
            patch.object(strategy, "_m15_trend_structure_opposes", return_value=True),
        ):
            result = strategy.audit_entry_filter_profile(
                self.signal, [], [], diagnostics=diagnostics
            )

        self.assertFalse(result["strict_pass"])
        self.assertTrue(result["relaxed_pass"])
        self.assertTrue(result["conflict_variant_c_vs_swing"])
        self.assertEqual(diagnostics["candidate_signals"], 1)
        self.assertEqual(diagnostics["strict_pass"], 0)
        self.assertEqual(diagnostics["relaxed_pass"], 1)
        self.assertEqual(diagnostics["variant_c_reject"], 1)
        self.assertEqual(diagnostics["h1_neutral_reject"], 1)
        self.assertEqual(diagnostics["profile_conflicts"], 1)

    def test_legacy_existing_structure_gate_keeps_neutral_behavior(self):
        state = {
            "ok": False,
            "h1": self.neutral_h1_state,
            "m15": self.neutral_m15_state,
        }
        with patch.object(strategy, "_trend_swing_structure_allows", return_value=state):
            self.assertTrue(
                strategy._trend_existing_structure_allows(self.signal, [], [])
            )


if __name__ == "__main__":
    unittest.main()
