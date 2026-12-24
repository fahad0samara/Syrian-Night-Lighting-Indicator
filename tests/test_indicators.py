"""Tests for src/indicators.py.

All numbers here are synthetic fixtures chosen for arithmetic clarity.
They are NOT Syrian data and must never be quoted as such.

Run from the project root:
    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from indicators import (  # noqa: E402
    absolute_change,
    base_index,
    governorate_share,
    governorate_shares,
    lit_area,
    lit_area_by_thresholds,
    mean_radiance,
    median_radiance,
    month_over_month_change,
    moving_average,
    moving_average_3m,
    moving_average_12m,
    percent_change,
    total_radiance,
    year_over_year_change,
)


class TestAggregates(unittest.TestCase):
    def test_total_mean_median(self) -> None:
        values = [1.0, 2.0, 3.0, 10.0]
        self.assertEqual(total_radiance(values).value, 16.0)
        self.assertEqual(mean_radiance(values).value, 4.0)
        self.assertEqual(median_radiance(values).value, 2.5)

    def test_missing_excluded_but_counted(self) -> None:
        result = total_radiance([1.0, None, 2.0, None])
        self.assertEqual(result.value, 3.0)
        self.assertEqual(result.n_valid, 2)
        self.assertEqual(result.n_missing, 2)

    def test_no_valid_is_none_not_zero(self) -> None:
        for func in (total_radiance, mean_radiance, median_radiance):
            self.assertIsNone(func([]).value)
            self.assertIsNone(func([None, None]).value)

    def test_genuine_zero_is_zero(self) -> None:
        self.assertEqual(total_radiance([0.0, 0.0]).value, 0.0)
        self.assertEqual(median_radiance([0.0]).value, 0.0)

    def test_generator_input(self) -> None:
        self.assertEqual(total_radiance(iter([1.0, 2.0])).value, 3.0)

    def test_invalid_values_rejected(self) -> None:
        for bad in ([-1.0], [math.nan], [math.inf], [True], ["3"]):
            with self.assertRaises((ValueError, TypeError), msg=repr(bad)):
                total_radiance(bad)  # type: ignore[arg-type]


class TestLitArea(unittest.TestCase):
    def test_threshold_is_strict_and_echoed(self) -> None:
        # Methodology 3.2 defines lit as L > threshold (strict), matching
        # the pipeline's lit_area_km2_gt_* fields; exactly-at-threshold
        # pixels are not lit.
        result = lit_area([0.0, 0.5, 1.0, 2.0], pixel_area_km2=0.25, threshold=1.0)
        self.assertEqual(result.lit_pixel_count, 1)  # only 2.0 (> threshold)
        self.assertEqual(result.area_km2, 0.25)
        self.assertEqual(result.threshold, 1.0)
        self.assertEqual(result.lit_fraction_of_valid, 0.25)

    def test_missing_pixels_not_lit_and_not_valid(self) -> None:
        result = lit_area([5.0, None], pixel_area_km2=1.0, threshold=1.0)
        self.assertEqual(result.area_km2, 1.0)
        self.assertEqual((result.n_valid, result.n_missing), (1, 1))
        self.assertEqual(result.lit_fraction_of_valid, 1.0)

    def test_no_valid_pixels_area_unknown(self) -> None:
        result = lit_area([None], pixel_area_km2=1.0, threshold=1.0)
        self.assertIsNone(result.area_km2)
        self.assertIsNone(result.lit_fraction_of_valid)

    def test_threshold_and_pixel_area_required_and_validated(self) -> None:
        with self.assertRaises(TypeError):
            lit_area([1.0])  # type: ignore[call-arg]
        with self.assertRaises(ValueError):
            lit_area([1.0], pixel_area_km2=0.0, threshold=1.0)
        with self.assertRaises(ValueError):
            lit_area([1.0], pixel_area_km2=1.0, threshold=-0.5)

    def test_sensitivity_curve_monotonic_non_increasing(self) -> None:
        values = [0.0, 0.2, 0.6, 1.5, 4.0, None]
        results = lit_area_by_thresholds(
            iter(values), pixel_area_km2=1.0, thresholds=[0.1, 0.5, 1.0, 5.0]
        )
        areas = [r.area_km2 for r in results]
        self.assertEqual(areas, [4.0, 3.0, 2.0, 0.0])
        self.assertEqual([r.threshold for r in results], [0.1, 0.5, 1.0, 5.0])

    def test_sensitivity_rejects_empty_or_duplicate_thresholds(self) -> None:
        with self.assertRaises(ValueError):
            lit_area_by_thresholds([1.0], pixel_area_km2=1.0, thresholds=[])
        with self.assertRaises(ValueError):
            lit_area_by_thresholds([1.0], pixel_area_km2=1.0, thresholds=[1.0, 1.0])


class TestGovernorateShares(unittest.TestCase):
    def test_single_share(self) -> None:
        self.assertEqual(governorate_share(25.0, 100.0), 0.25)
        self.assertEqual(governorate_share(0.0, 100.0), 0.0)

    def test_single_share_undefined_cases(self) -> None:
        self.assertIsNone(governorate_share(None, 100.0))
        self.assertIsNone(governorate_share(25.0, None))
        self.assertIsNone(governorate_share(0.0, 0.0))

    def test_part_exceeding_total_is_an_error(self) -> None:
        with self.assertRaises(ValueError):
            governorate_share(101.0, 100.0)

    def test_shares_sum_to_one(self) -> None:
        shares = governorate_shares({"A": 1.0, "B": 3.0})
        self.assertEqual(shares, {"A": 0.25, "B": 0.75})
        self.assertAlmostEqual(sum(v for v in shares.values() if v is not None), 1.0)

    def test_missing_governorate_voids_all_shares(self) -> None:
        # No silent renormalisation over observed governorates only.
        self.assertEqual(
            governorate_shares({"A": 1.0, "B": None}), {"A": None, "B": None}
        )

    def test_zero_total_and_empty(self) -> None:
        self.assertEqual(governorate_shares({"A": 0.0}), {"A": None})
        self.assertEqual(governorate_shares({}), {})


class TestPercentChange(unittest.TestCase):
    def test_percent_units(self) -> None:
        self.assertEqual(percent_change(110.0, 100.0), 10.0)
        self.assertEqual(percent_change(50.0, 100.0), -50.0)
        self.assertEqual(percent_change(100.0, 100.0), 0.0)
        self.assertEqual(absolute_change(110.0, 100.0), 10.0)

    def test_zero_denominator_and_missing(self) -> None:
        self.assertIsNone(percent_change(5.0, 0.0))
        self.assertIsNone(percent_change(0.0, 0.0))  # undefined, not 0%
        self.assertIsNone(percent_change(None, 100.0))
        self.assertIsNone(percent_change(100.0, None))
        self.assertIsNone(absolute_change(None, 100.0))


class TestSeriesChanges(unittest.TestCase):
    def test_month_over_month(self) -> None:
        series = {"2024-01": 100.0, "2024-02": 110.0, "2024-03": 99.0}
        self.assertEqual(
            month_over_month_change(series),
            {"2024-01": None, "2024-02": 10.0, "2024-03": -10.0},
        )

    def test_month_over_month_gap_is_none_not_last_available(self) -> None:
        # February absent: March must not be compared against January.
        series = {"2024-01": 100.0, "2024-03": 120.0}
        self.assertIsNone(month_over_month_change(series)["2024-03"])
        # February present but missing: same rule.
        series_none = {"2024-01": 100.0, "2024-02": None, "2024-03": 120.0}
        self.assertIsNone(month_over_month_change(series_none)["2024-03"])

    def test_month_over_month_year_boundary_and_zero_base(self) -> None:
        series = {"2023-12": 0.0, "2024-01": 10.0, "2024-02": 20.0}
        result = month_over_month_change(series)
        self.assertIsNone(result["2024-01"])  # previous month zero
        self.assertEqual(result["2024-02"], 100.0)

    def test_year_over_year(self) -> None:
        series = {"2023-06": 80.0, "2024-06": 100.0, "2024-07": 100.0}
        result = year_over_year_change(series)
        self.assertEqual(result["2024-06"], 25.0)
        self.assertIsNone(result["2024-07"])  # 2023-07 absent

    def test_series_input_forms_and_validation(self) -> None:
        pairs = [("2024-02", 110.0), ("2024-01", 100.0)]  # unsorted pairs OK
        self.assertEqual(month_over_month_change(pairs)["2024-02"], 10.0)
        with self.assertRaises(ValueError):
            month_over_month_change([("2024-01", 1.0), ("2024-01", 2.0)])
        with self.assertRaises(ValueError):
            month_over_month_change({"2024-13": 1.0})
        with self.assertRaises(ValueError):
            month_over_month_change({"2024-1": 1.0})
        with self.assertRaises(ValueError):
            month_over_month_change({"2024-01": -1.0})


class TestMovingAverage(unittest.TestCase):
    def test_3m_trailing(self) -> None:
        series = {"2024-01": 3.0, "2024-02": 6.0, "2024-03": 9.0, "2024-04": 12.0}
        self.assertEqual(
            moving_average_3m(series),
            {"2024-01": None, "2024-02": None, "2024-03": 6.0, "2024-04": 9.0},
        )

    def test_gap_inside_window_voids_average(self) -> None:
        # March absent: April's 3m window (Feb-Apr) is incomplete, and so
        # is May's (Mar-May).  June's window (Apr-Jun) is complete again.
        series = {
            "2024-01": 3.0,
            "2024-02": 6.0,
            "2024-04": 12.0,
            "2024-05": 15.0,
            "2024-06": 18.0,
        }
        result = moving_average_3m(series)
        self.assertIsNone(result["2024-04"])
        self.assertIsNone(result["2024-05"])
        self.assertEqual(result["2024-06"], 15.0)

    def test_none_inside_window_voids_average(self) -> None:
        series = {"2024-01": 3.0, "2024-02": None, "2024-03": 9.0, "2024-04": 12.0}
        result = moving_average_3m(series)
        self.assertIsNone(result["2024-03"])
        self.assertIsNone(result["2024-04"])

    def test_12m_requires_twelve_consecutive_months(self) -> None:
        series = {f"2024-{month:02d}": float(month) for month in range(1, 13)}
        series["2025-01"] = 13.0
        result = moving_average_12m(series)
        self.assertIsNone(result["2024-11"])
        self.assertEqual(result["2024-12"], 6.5)  # mean of 1..12
        self.assertEqual(result["2025-01"], 7.5)  # mean of 2..13

    def test_window_validation(self) -> None:
        with self.assertRaises(ValueError):
            moving_average({"2024-01": 1.0}, 0)
        with self.assertRaises(TypeError):
            moving_average({"2024-01": 1.0}, 3.0)  # type: ignore[arg-type]


class TestBaseIndex(unittest.TestCase):
    def test_single_month_base(self) -> None:
        series = {"2024-01": 50.0, "2024-02": 75.0, "2024-03": None}
        self.assertEqual(
            base_index(series, "2024-01"),
            {"2024-01": 100.0, "2024-02": 150.0, "2024-03": None},
        )

    def test_multi_month_base_uses_mean(self) -> None:
        series = {"2024-01": 40.0, "2024-02": 60.0, "2024-03": 25.0}
        result = base_index(series, ["2024-01", "2024-02"])  # base mean 50
        self.assertEqual(result["2024-03"], 50.0)

    def test_missing_or_zero_base_voids_index(self) -> None:
        self.assertEqual(
            base_index({"2024-01": None, "2024-02": 10.0}, "2024-01"),
            {"2024-01": None, "2024-02": None},
        )
        self.assertEqual(
            base_index({"2024-01": 0.0, "2024-02": 10.0}, "2024-01"),
            {"2024-01": None, "2024-02": None},
        )

    def test_undeclared_or_absent_base_is_an_error(self) -> None:
        with self.assertRaises(ValueError):
            base_index({"2024-01": 1.0}, [])
        with self.assertRaises(ValueError):
            base_index({"2024-01": 1.0}, "2023-01")  # typo guard
        with self.assertRaises(ValueError):
            base_index({"2024-01": 1.0}, ["2024-01", "2024-01"])


if __name__ == "__main__":
    unittest.main()
