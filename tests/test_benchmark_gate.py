"""Fixture tests for frozen benchmark gates A/B/D (no real data)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import benchmark_gate as bg  # noqa: E402

GOVS = [f"SY-{i:02d}" for i in range(14)]


def passing_payload():
    primary = {g: float(14 - i) for i, g in enumerate(GOVS)}
    monthly = [100.0 + (1 if i % 2 else -0.5) * i for i in range(25)]
    return {
        "gate_a": {
            "national_coverage": 0.999,
            "governorate_coverage": {g: 0.99 for g in GOVS},
            "mask_sol_by_radius_km":
                {"1.4": 100.5, "2.5": 100.2, "5": 100.0, "10": 99.8},
            "mask_sol_by_radius_km_by_governorate": {
                g: {"1.4": 10.1, "2.5": 10.05, "5": 10.0, "10": 9.95}
                for g in GOVS},
            "top1pct_share": 0.40},
        "gate_b": {
            "months_overlap": 24,
            "governorate_sol_primary": primary,
            "governorate_sol_secondary":
                {g: v * 0.98 for g, v in primary.items()},
            "national_monthly_primary": monthly,
            "national_monthly_secondary": [v * 0.99 for v in monthly]},
        "gate_d": {"block_changes": [0.3] * 14,
                   "rerun_relative_difference": 0.0005}}


class GateTest(unittest.TestCase):
    def test_passing_fixture_brightness_only(self):
        r = bg.evaluate(passing_payload())
        self.assertEqual([r["gates"][g]["verdict"]
                          for g in ("gate_a", "gate_b", "gate_d")],
                         ["pass"] * 3)
        self.assertTrue(r["headline_brightness_eligible"])
        # Gate C not computed in v1: electrification never licensed here.
        self.assertFalse(r["headline_electrification_eligible"])

    def test_failing_fixture(self):
        p = passing_payload()
        p["gate_a"]["national_coverage"] = 0.90
        p["gate_a"]["governorate_coverage"]["SY-00"] = 0.80
        p["gate_b"]["governorate_sol_secondary"] = {
            g: float(i) for i, g in enumerate(GOVS)}  # reversed ranking
        p["gate_b"]["months_overlap"] = 2  # today's real series length
        r = bg.evaluate(p)
        self.assertEqual(r["gates"]["gate_a"]["verdict"], "fail")
        self.assertEqual(r["gates"]["gate_b"]["verdict"], "fail")
        self.assertFalse(r["headline_brightness_eligible"])

    def test_boundary_coverage_inclusive_mask_strict(self):
        p = passing_payload()
        p["gate_a"]["national_coverage"] = 0.98       # >= passes
        p["gate_a"]["governorate_coverage"] = {g: 0.95 for g in GOVS}
        # (101-99)/100 = 0.02 exactly: strict < fails.
        p["gate_a"]["mask_sol_by_radius_km"] = {"5": 100.0, "10": 99.0,
                                                "1.4": 101.0}
        checks = {c["name"]: c["status"]
                  for c in bg.evaluate_gate_a(p["gate_a"])["checks"]}
        self.assertEqual(checks["national_coverage"], "pass")
        self.assertEqual(checks["governorate_coverage"], "pass")
        self.assertEqual(checks["mask_sensitivity_national"], "fail")

    def test_boundary_sign_agreement_and_zero_exclusion(self):
        # 3 of 4 non-zero months agree = 0.75 exactly; one zero month
        # excluded from the denominator, not counted as agreement.
        share, used, zero = bg.sign_agreement(
            [0, 1, 2, 3, 4, 4], [0, 1, 2, 3, 2, 5])
        self.assertEqual((share, used, zero), (0.75, 4, 1))

    def test_missing_input_is_insufficient_never_pass(self):
        r = bg.evaluate({})
        self.assertEqual([r["gates"][g]["verdict"]
                          for g in ("gate_a", "gate_b", "gate_d")],
                         ["insufficient_data"] * 3)
        self.assertFalse(r["headline_brightness_eligible"])

    def test_concentration_is_conditional_not_fail(self):
        p = passing_payload()
        p["gate_a"]["top1pct_share"] = 0.60
        self.assertEqual(bg.evaluate_gate_a(p["gate_a"])["verdict"],
                         "conditional")

    def test_bootstrap_seeded_reproducible_and_indeterminate(self):
        blocks = [1.0, -1.0] * 7  # centred on zero
        ci1 = bg.block_bootstrap_ci(blocks)
        ci2 = bg.block_bootstrap_ci(blocks)
        self.assertEqual(ci1, ci2)  # fixed seed
        gate = bg.evaluate_gate_d({"block_changes": blocks})
        self.assertEqual(gate["verdict"], "indeterminate")
        self.assertEqual(gate["checks"][0]["detail"]["claim"],
                         "no_distinguishable_change")

    def test_spearman_ties_and_constant(self):
        self.assertAlmostEqual(bg.spearman([1, 2, 2, 4], [1, 2, 2, 4]), 1.0)
        self.assertIsNone(bg.spearman([1, 1, 1], [1, 2, 3]))
        self.assertIsNone(bg.spearman([1, 2], [1, 2]))


if __name__ == "__main__":
    unittest.main()
