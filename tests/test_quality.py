"""Tests for src/quality.py. Runnable with unittest or pytest, no deps."""

import math
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from quality import (  # noqa: E402
    FLARE_RADIUS_PRIMARY_KM,
    FLARE_RADIUS_SENSITIVITY_KM,
    CoverageReport,
    MonthAcceptancePolicy,
    apply_mask,
    assess_month,
    build_flare_mask,
    coverage_by_group,
    decode_qf_cloud_mask,
    detect_outliers,
    detect_temporal_anomalies,
    find_missing_months,
    flare_mask_cells,
    flare_mask_sensitivity,
    haversine_km,
    is_high_quality_daily,
    masked_share,
    quality_coverage,
    reference_radiance_coverage,
    weighted_quality_coverage,
)


class TestCoverage(unittest.TestCase):
    def test_counts_and_shares(self):
        cov = quality_coverage([0, 0, 0, 1, 2, 255, None])
        self.assertEqual((cov.total, cov.good, cov.poor, cov.gap_filled, cov.unknown),
                         (7, 3, 1, 1, 2))
        self.assertAlmostEqual(cov.good_share, 3 / 7)
        self.assertAlmostEqual(cov.unknown_share, 2 / 7)

    def test_empty_scope_shares_are_none_not_zero(self):
        cov = quality_coverage([])
        self.assertEqual(cov.total, 0)
        self.assertIsNone(cov.good_share)
        self.assertIsNone(cov.gap_filled_share)

    def test_coverage_by_group(self):
        records = [
            ("Hasaka", "2024-01", 0), ("Hasaka", "2024-01", 2),
            ("Hasaka", "2024-02", 0),
            ("Homs", "2024-01", 1),
        ]
        grouped = coverage_by_group(records)
        self.assertEqual(grouped[("Hasaka", "2024-01")].gap_filled, 1)
        self.assertEqual(grouped[("Hasaka", "2024-02")].good_share, 1.0)
        self.assertEqual(grouped[("Homs", "2024-01")].poor, 1)


class TestDailyQA(unittest.TestCase):
    def test_decode_clear_night(self):
        # night(0) | land(0) | quality high(3<<4) | confident clear(0)
        qf = decode_qf_cloud_mask(3 << 4)
        self.assertTrue(qf["is_night"])
        self.assertEqual(qf["cloud_mask_quality"], 3)
        self.assertEqual(qf["cloud_confidence"], 0)
        self.assertFalse(qf["cirrus_detected"])

    def test_decode_rejects_negative(self):
        with self.assertRaises(ValueError):
            decode_qf_cloud_mask(-1)

    def test_high_quality_daily_pass_and_fail_closed(self):
        clear = 3 << 4
        self.assertTrue(is_high_quality_daily(0, 0, clear))
        self.assertFalse(is_high_quality_daily(1, 0, clear))   # poor (Coll. 2)
        self.assertFalse(is_high_quality_daily(0, 1, clear))   # snow
        self.assertFalse(is_high_quality_daily(0, 0, None))    # missing
        self.assertFalse(is_high_quality_daily(None, 0, clear))
        cloudy = clear | (3 << 6)                              # confident cloudy
        self.assertFalse(is_high_quality_daily(0, 0, cloudy))
        probably_clear = clear | (1 << 6)
        self.assertTrue(is_high_quality_daily(0, 0, probably_clear))
        self.assertFalse(
            is_high_quality_daily(0, 0, probably_clear, allow_probably_clear=False)
        )


class TestFlareMask(unittest.TestCase):
    # Synthetic coordinates only -- not real flare locations.
    FLARE = (35.0, 40.0)

    def test_haversine_known_distance(self):
        # 1 degree of latitude ~= 111.19 km.
        self.assertAlmostEqual(haversine_km(35.0, 40.0, 36.0, 40.0), 111.19, delta=0.1)
        self.assertEqual(haversine_km(35.0, 40.0, 35.0, 40.0), 0.0)

    def test_haversine_validates_coords(self):
        with self.assertRaises(ValueError):
            haversine_km(91.0, 40.0, 35.0, 40.0)

    def test_mask_radius(self):
        near = (35.01, 40.0)   # ~1.1 km away
        far = (35.20, 40.0)    # ~22 km away
        mask = build_flare_mask([near, far, self.FLARE], [self.FLARE], radius_km=5.0)
        self.assertEqual(mask, [True, False, True])
        # Empty flare source fails closed: it must never silently produce
        # an unmasked "flare-free" series.
        with self.assertRaises(ValueError):
            build_flare_mask([near], [], radius_km=5.0)
        self.assertEqual(
            build_flare_mask([near], [], radius_km=5.0, allow_empty_flare_points=True),
            [False],
        )

    def test_mask_rejects_negative_radius(self):
        with self.assertRaises(ValueError):
            build_flare_mask([(35.0, 40.0)], [self.FLARE], radius_km=-1)

    def test_apply_mask_excludes_not_zeroes(self):
        self.assertEqual(apply_mask([10.0, 99.0, 5.0], [False, True, False]),
                         [10.0, None, 5.0])

    def test_apply_mask_length_mismatch_raises(self):
        with self.assertRaises(ValueError):
            apply_mask([1.0, 2.0], [True])

    def test_masked_share(self):
        share = masked_share([10.0, 90.0, None], [False, True, False])
        self.assertEqual(share["masked_pixels"], 1)
        self.assertAlmostEqual(share["masked_pixel_share"], 1 / 3)
        self.assertAlmostEqual(share["masked_radiance_share"], 0.9)

    def test_masked_share_no_light(self):
        share = masked_share([0.0, 0.0], [True, False])
        self.assertIsNone(share["masked_radiance_share"])


class TestFlareMaskCells(unittest.TestCase):
    """Windowed grid mask must equal build_flare_mask on the cell centres."""

    # Synthetic grid only -- not real flare locations.  ~0.005 deg cells
    # (~500 m, Black-Marble-like), lat 34.90..35.10, lon 39.90..40.10.
    ROWS, COLS = 40, 40
    WEST, NORTH, DX, DY = 39.90, 35.10, 0.005, 0.005
    FLARES = [(35.0, 40.0), (35.08, 40.07), (34.88, 39.95)]  # 3rd: outside, S

    def centres(self, rows=ROWS, cols=COLS, west=WEST, north=NORTH, dx=DX, dy=DY):
        return [
            (north - (r + 0.5) * dy, west + (c + 0.5) * dx)
            for r in range(rows)
            for c in range(cols)
        ]

    def expected(self, flares, radius, **grid):
        rows = grid.get("rows", self.ROWS)
        cols = grid.get("cols", self.COLS)
        mask = build_flare_mask(self.centres(**grid), flares, radius_km=radius)
        return {(i // cols, i % cols) for i, m in enumerate(mask) if m} \
            if rows and cols else set()

    def cells(self, flares, radius, **grid):
        return flare_mask_cells(
            grid.get("rows", self.ROWS), grid.get("cols", self.COLS),
            grid.get("west", self.WEST), grid.get("north", self.NORTH),
            grid.get("dx", self.DX), grid.get("dy", self.DY),
            flares, radius_km=radius,
        )

    def test_equivalent_to_build_flare_mask_all_sensitivity_radii(self):
        counts = []
        for radius in FLARE_RADIUS_SENSITIVITY_KM:
            got = self.cells(self.FLARES, radius)
            self.assertEqual(got, self.expected(self.FLARES, radius),
                             msg=f"radius {radius}")
            self.assertTrue(got)  # every sensitivity radius masks something
            counts.append(len(got))
        self.assertEqual(counts, sorted(counts))  # monotonic in radius
        self.assertLess(counts[0], counts[-1])

    def test_equivalent_rectangular_cells_and_edge_flares(self):
        # dx != dy, flares on/just outside each edge and corner.
        grid = dict(rows=25, cols=60, west=39.9, north=35.1, dx=0.004, dy=0.008)
        flares = [(35.1, 39.9), (34.9, 40.14), (35.0, 39.89), (35.0, 40.15),
                  (35.0, 40.02)]
        for radius in (0.0, 1.4, 5.0, 10.0, 25.0):
            self.assertEqual(self.cells(flares, radius, **grid),
                             self.expected(flares, radius, **grid),
                             msg=f"radius {radius}")

    def test_outside_flare_masks_only_reachable_edge_cells(self):
        # Flare ~2.2 km south of the grid: nothing at 1.4 km, edge row at 5 km.
        south = [(34.88, 40.0)]
        self.assertEqual(self.cells(south, 1.4), set())
        got = self.cells(south, 5.0)
        self.assertTrue(got)
        # Only the southernmost rows are within 5 km of the outside flare.
        self.assertTrue(all(r >= self.ROWS - 5 for r, _ in got))
        self.assertIn(self.ROWS - 1, {r for r, _ in got})

    def test_far_flare_masks_nothing_but_empty_source_fails_closed(self):
        self.assertEqual(self.cells([(0.0, 0.0)], 5.0), set())
        with self.assertRaises(ValueError):
            self.cells([], 5.0)
        self.assertEqual(
            flare_mask_cells(self.ROWS, self.COLS, self.WEST, self.NORTH,
                             self.DX, self.DY, [], radius_km=5.0,
                             allow_empty_flare_points=True),
            set(),
        )

    def test_radius_zero_and_inclusive_boundary(self):
        centre = self.centres()[20 * self.COLS + 20]
        self.assertEqual(self.cells([centre], 0.0), {(20, 20)})
        neighbour = self.centres()[20 * self.COLS + 21]
        distance = haversine_km(*neighbour, *centre)
        got = self.cells([centre], distance)
        self.assertIn((20, 21), got)  # centre exactly at radius: masked
        self.assertEqual(got, self.expected([centre], distance))

    def test_antimeridian_wrap(self):
        # Grid hugging +180; flare just across the dateline masks its edge.
        grid = dict(rows=20, cols=20, west=179.9, north=0.05, dx=0.005, dy=0.005)
        flares = [(0.0, -179.99)]
        for radius in (1.4, 5.0, 10.0):
            got = self.cells(flares, radius, **grid)
            self.assertEqual(got, self.expected(flares, radius, **grid),
                             msg=f"radius {radius}")
            if radius >= 5.0:
                self.assertTrue(got)

    def test_huge_radius_masks_whole_grid(self):
        got = self.cells(self.FLARES, 30_000.0)
        self.assertEqual(len(got), self.ROWS * self.COLS)

    def test_empty_grid(self):
        self.assertEqual(self.cells(self.FLARES, 5.0, rows=0), set())
        self.assertEqual(self.cells(self.FLARES, 5.0, cols=0), set())

    def test_validation_fails_closed(self):
        bad_calls = [
            dict(rows=-1), dict(rows=2.5), dict(rows=True), dict(cols=-1),
            dict(dx=0.0), dict(dx=-0.005), dict(dy=math.nan), dict(dy=math.inf),
            dict(west=181.0), dict(north=91.0), dict(west=math.nan),
            # Grid spilling past the antimeridian / south pole.
            dict(west=179.99), dict(north=-89.99),
        ]
        for override in bad_calls:
            with self.assertRaises(ValueError, msg=repr(override)):
                self.cells(self.FLARES, 5.0, **override)
        for radius in (-1.0, math.nan, math.inf, True, "5"):
            with self.assertRaises(ValueError, msg=repr(radius)):
                self.cells(self.FLARES, radius)
        for flares in ([(91.0, 40.0)], [(35.0, 181.0)], [(math.nan, 40.0)]):
            with self.assertRaises(ValueError, msg=repr(flares)):
                self.cells(flares, 5.0)


class TestOutliersAndMissing(unittest.TestCase):
    def test_detects_spike(self):
        values = [10.0, 11.0, 9.0, 10.5, 10.2, 9.8, 200.0]
        anomalies = detect_outliers(values)
        self.assertEqual([a.index for a in anomalies], [6])
        self.assertIsNotNone(anomalies[0].robust_z)

    def test_none_is_missing_not_outlier(self):
        values = [10.0, None, 11.0, 9.0, 10.5, 10.2]
        self.assertEqual(detect_outliers(values), [])

    def test_too_few_points_no_flags(self):
        self.assertEqual(detect_outliers([1.0, 1000.0]), [])

    def test_constant_series_deviation_flagged_without_fake_z(self):
        anomalies = detect_outliers([5.0] * 9 + [50.0])
        self.assertEqual([a.index for a in anomalies], [9])
        self.assertIsNone(anomalies[0].robust_z)

    def test_missing_months_across_year_boundary(self):
        missing = find_missing_months(
            ["2023-11", "2024-02"], "2023-11", "2024-03"
        )
        self.assertEqual(missing, ["2023-12", "2024-01", "2024-03"])

    def test_missing_months_validates_input(self):
        with self.assertRaises(ValueError):
            find_missing_months(["2024-13"], "2024-01", "2024-12")
        with self.assertRaises(ValueError):
            find_missing_months([], "2024-12", "2024-01")

    def test_temporal_anomalies_keyed_by_month(self):
        series = {f"2024-{m:02d}": 10.0 + (m % 3) for m in range(1, 13)}
        series["2024-06"] = 500.0
        anomalies = detect_temporal_anomalies(series)
        self.assertIn("2024-06", anomalies)


class TestAssessMonth(unittest.TestCase):
    def test_accept(self):
        # Methodology 4.3: >=90% good area AND >=95% lit coverage.
        decision = assess_month(
            quality_coverage([0] * 95 + [1] * 5), lit_coverage_share=0.97
        )
        self.assertEqual(decision.status, "accept")
        self.assertEqual(decision.reasons, [])

    def test_no_lit_coverage_cannot_accept(self):
        # Area coverage alone cannot verify the headline gate.
        decision = assess_month(quality_coverage([0] * 100))
        self.assertEqual(decision.status, "warn")
        self.assertTrue(any("lit_coverage" in r for r in decision.reasons))

    def test_warn_between_thresholds(self):
        # 85% good: above the 80% reject floor, below the 90% accept bar.
        decision = assess_month(
            quality_coverage([0] * 85 + [1] * 15), lit_coverage_share=0.99
        )
        self.assertEqual(decision.status, "warn")
        self.assertTrue(decision.reasons)

    def test_reject_low_good_share(self):
        # 70% good was "warn" under the old provisional policy; methodology
        # 4.3 makes <80% a missing value, not a low-quality publish.
        decision = assess_month(
            quality_coverage([0] * 70 + [1] * 30), lit_coverage_share=0.99
        )
        self.assertEqual(decision.status, "reject")

    def test_reject_gap_filled_dominance(self):
        decision = assess_month(quality_coverage([0] * 75 + [2] * 25))
        self.assertEqual(decision.status, "reject")
        self.assertTrue(any("gap_filled" in r for r in decision.reasons))

    def test_reject_unknown_flags(self):
        decision = assess_month(quality_coverage([0] * 90 + [255] * 10))
        self.assertEqual(decision.status, "reject")

    def test_reject_empty(self):
        decision = assess_month(quality_coverage([]))
        self.assertEqual(decision.status, "reject")

    def test_policy_is_configurable(self):
        strict = MonthAcceptancePolicy(min_good_share_accept=0.99)
        decision = assess_month(
            quality_coverage([0] * 95 + [1] * 5), strict, lit_coverage_share=0.99
        )
        self.assertEqual(decision.status, "warn")


class TestCoverageEdges(unittest.TestCase):
    """Edge cases: corrupt flags must surface as unknown, never as good."""

    def test_bool_float_string_nan_flags_are_unknown(self):
        cov = quality_coverage([False, True, 0.9, -0.5, "0", math.nan, math.inf, 0.0, 1.0, 2.0])
        self.assertEqual((cov.good, cov.poor, cov.gap_filled, cov.unknown), (1, 1, 1, 7))

    def test_inconsistent_coverage_report_rejected(self):
        with self.assertRaises(ValueError):
            CoverageReport(total=10, good=11, poor=0, gap_filled=0, unknown=0)
        with self.assertRaises(ValueError):
            CoverageReport(total=1, good=-1, poor=2, gap_filled=0, unknown=0)
        with self.assertRaises(ValueError):
            CoverageReport(total=True, good=1, poor=0, gap_filled=0, unknown=0)

    def test_weighted_coverage_area_shares(self):
        # One large dark pixel (area 9) good, one small lit pixel (area 1) poor:
        # pixel-count good share would be 50%, area good share is 90%.
        cov = weighted_quality_coverage([0, 1], [9.0, 1.0])
        self.assertAlmostEqual(cov.good_share, 0.9)
        self.assertAlmostEqual(cov.poor_share, 0.1)
        self.assertEqual(cov.as_dict()["total_weight"], 10.0)

    def test_weighted_coverage_rejects_bad_weights(self):
        for weights in ([1.0], [1.0, -1.0], [1.0, math.nan], [1.0, True]):
            with self.assertRaises(ValueError, msg=repr(weights)):
                weighted_quality_coverage([0, 0], weights)

    def test_weighted_zero_area_shares_none_and_rejects(self):
        cov = weighted_quality_coverage([0, 0], [0.0, 0.0])
        self.assertIsNone(cov.good_share)
        self.assertEqual(assess_month(cov, lit_coverage_share=1.0).status, "reject")

    def test_reference_radiance_coverage_bounds_sol_bias(self):
        # Synthetic: 90 dark pixels (radiance 0) + 10 lit pixels (radiance 10).
        # Losing every lit pixel keeps area coverage at 90% but lit coverage 0.
        flags = [0] * 90 + [1] * 10
        reference = [0.0] * 90 + [10.0] * 10
        self.assertAlmostEqual(quality_coverage(flags).good_share, 0.90)
        self.assertEqual(reference_radiance_coverage(flags, reference), 0.0)
        decision = assess_month(
            quality_coverage(flags),
            lit_coverage_share=reference_radiance_coverage(flags, reference),
        )
        self.assertEqual(decision.status, "reject")

    def test_reference_coverage_threshold_and_undefined(self):
        flags = [0, 1, 0]
        reference = [0.4, 5.0, 10.0]
        # All reference radiance: good share = (0.4+10)/15.4.
        self.assertAlmostEqual(
            reference_radiance_coverage(flags, reference), 10.4 / 15.4
        )
        # Lit mask >=1 drops the 0.4 pixel from the denominator.
        self.assertAlmostEqual(
            reference_radiance_coverage(flags, reference, lit_threshold=1.0),
            10.0 / 15.0,
        )
        # No reference radiance -> undefined, not 100%.
        self.assertIsNone(reference_radiance_coverage([0, 0], [0.0, 0.0]))
        with self.assertRaises(ValueError):
            reference_radiance_coverage([0], [1.0, 2.0])
        with self.assertRaises(ValueError):
            reference_radiance_coverage([0], [-1.0])


class TestDailyQAEdges(unittest.TestCase):
    def test_bool_and_undecoded_bits_fail_closed(self):
        clear = 3 << 4
        self.assertFalse(is_high_quality_daily(False, False, clear))
        self.assertFalse(is_high_quality_daily(0, 0, clear | (1 << 11)))
        self.assertFalse(is_high_quality_daily(0, 0, clear | (1 << 14)))
        self.assertEqual(decode_qf_cloud_mask(clear | (1 << 11))["undecoded_bits"], 1 << 11)
        with self.assertRaises(ValueError):
            decode_qf_cloud_mask(True)
        with self.assertRaises(ValueError):
            is_high_quality_daily(0, 0, clear, min_cloud_mask_quality=4)

    def test_each_bad_bit_rejects(self):
        clear = 3 << 4
        for bit in (0, 8, 9, 10, 12, 13):  # day, shadow, cirrus, snow, aurora, eclipse
            self.assertFalse(
                is_high_quality_daily(0, 0, clear | (1 << bit)), msg=f"bit {bit}"
            )
        # Low cloud-mask quality rejects at the default minimum of 2.
        self.assertFalse(is_high_quality_daily(0, 0, 1 << 4))
        self.assertTrue(is_high_quality_daily(0, 0, 2 << 4))


class TestFlareMaskEdges(unittest.TestCase):
    FLARE = (35.0, 40.0)

    def test_radius_validation(self):
        for radius in (-1.0, math.nan, math.inf, True, "5"):
            with self.assertRaises(ValueError, msg=repr(radius)):
                build_flare_mask([(35.0, 40.0)], [self.FLARE], radius_km=radius)

    def test_radius_zero_and_boundary_inclusive(self):
        # Pixel centre exactly at the radius is masked (<= rule).
        point = (35.01, 40.0)
        distance = haversine_km(*point, *self.FLARE)
        self.assertEqual(
            build_flare_mask([point], [self.FLARE], radius_km=distance), [True]
        )
        self.assertEqual(
            build_flare_mask([point, self.FLARE], [self.FLARE], radius_km=0.0),
            [False, True],
        )

    def test_dateline_and_antipode_distances(self):
        # Across the dateline is ~22 km at the equator, not ~40,000 km.
        self.assertAlmostEqual(
            haversine_km(0.0, 179.9, 0.0, -179.9), 22.24, delta=0.1
        )
        self.assertAlmostEqual(
            haversine_km(0.0, 0.0, 0.0, 180.0), math.pi * 6371.0088, delta=1.0
        )
        with self.assertRaises(ValueError):
            haversine_km(math.nan, 40.0, 35.0, 40.0)
        with self.assertRaises(ValueError):
            haversine_km(True, 40.0, 35.0, 40.0)

    def test_masked_share_rejects_corrupt_values(self):
        for values in ([-1.0], [math.nan], [math.inf], [True], ["3"]):
            with self.assertRaises(ValueError, msg=repr(values)):
                masked_share(values, [True])
        with self.assertRaises(ValueError):
            masked_share([1.0], [1])  # mask must be bool
        with self.assertRaises(ValueError):
            apply_mask([1.0], ["yes"])

    def test_sensitivity_radii_monotonic_and_validated(self):
        self.assertEqual(FLARE_RADIUS_PRIMARY_KM, 5.0)
        self.assertEqual(FLARE_RADIUS_SENSITIVITY_KM, (1.4, 2.5, 5.0, 10.0))
        # Synthetic transect east of a flare: bright centre, dim town at ~3 km.
        coords = [(35.0, 40.0), (35.0, 40.033), (35.0, 40.10)]
        values = [1000.0, 20.0, 5.0]
        rows = flare_mask_sensitivity(coords, [self.FLARE], values)
        self.assertEqual([r["radius_km"] for r in rows], [1.4, 2.5, 5.0, 10.0])
        retained = [r["retained_radiance"] for r in rows]
        self.assertEqual(retained, sorted(retained, reverse=True))
        self.assertEqual(retained[0], 25.0)   # 1.4 km keeps the town
        self.assertEqual(retained[2], 5.0)    # 5 km masks the town too
        with self.assertRaises(ValueError):
            flare_mask_sensitivity(coords, [self.FLARE], values, radii_km=(5.0, 1.4))
        with self.assertRaises(ValueError):
            flare_mask_sensitivity(coords, [self.FLARE], values, radii_km=(5.0, 5.0))
        with self.assertRaises(ValueError):
            flare_mask_sensitivity(coords, [], values)


class TestOutlierAndMonthEdges(unittest.TestCase):
    def test_outliers_reject_corrupt_inputs(self):
        for values in ([1.0, math.nan, 2.0, 3.0], [1.0, True, 2.0, 3.0],
                       [1.0, "2", 2.0, 3.0], [1.0, math.inf, 2.0, 3.0]):
            with self.assertRaises(ValueError, msg=repr(values)):
                detect_outliers(values)
        for threshold in (0, -1, math.nan, math.inf, True):
            with self.assertRaises(ValueError, msg=repr(threshold)):
                detect_outliers([1.0, 2.0, 3.0, 4.0], threshold=threshold)

    def test_strict_month_format(self):
        for bad in ("2024-1", "24-01", "2024-00", "2024-13", " 2024-01", "2024/01"):
            with self.assertRaises(ValueError, msg=bad):
                find_missing_months([bad], "2024-01", "2024-03")
            with self.assertRaises(ValueError, msg=bad):
                detect_temporal_anomalies({bad: 1.0})

    def test_missing_months_empty_and_full(self):
        self.assertEqual(
            find_missing_months([], "2024-01", "2024-03"),
            ["2024-01", "2024-02", "2024-03"],
        )
        self.assertEqual(
            find_missing_months(["2024-01", "2024-01"], "2024-01", "2024-01"), []
        )


class TestAssessMonthBoundaries(unittest.TestCase):
    """Exact-boundary behaviour of the calibrated gates (synthetic counts)."""

    def assess(self, flags, lit):
        return assess_month(quality_coverage(flags), lit_coverage_share=lit)

    def test_exact_accept_boundaries(self):
        # Exactly 90% good, exactly 95% lit, gap 5% at its bound: accept.
        decision = self.assess([0] * 90 + [2] * 5 + [1] * 5, 0.95)
        self.assertEqual(decision.status, "accept")

    def test_exact_warn_boundaries_not_reject(self):
        self.assertEqual(self.assess([0] * 80 + [1] * 20, 0.99).status, "warn")
        self.assertEqual(self.assess([0] * 95 + [1] * 5, 0.90).status, "warn")
        self.assertEqual(self.assess([0] * 89 + [1] * 11, 0.99).status, "warn")
        self.assertEqual(self.assess([0] * 95 + [1] * 5, 0.949).status, "warn")

    def test_just_below_reject_boundaries(self):
        self.assertEqual(self.assess([0] * 79 + [1] * 21, 0.99).status, "reject")
        self.assertEqual(self.assess([0] * 100, 0.899).status, "reject")

    def test_unknown_and_gap_sub_gates(self):
        # 2% unknown: integrity warn even with perfect area/lit coverage.
        self.assertEqual(self.assess([0] * 98 + [255] * 2, 0.99).status, "warn")
        # 6% unknown: reject.  6% gap-filled: warn (excluded from headline).
        self.assertEqual(self.assess([0] * 94 + [255] * 6, 0.99).status, "reject")
        self.assertEqual(self.assess([0] * 94 + [2] * 6, 0.99).status, "warn")
        self.assertEqual(self.assess([0] * 75 + [2] * 25, 0.99).status, "reject")

    def test_lit_share_validation_and_policy_validation(self):
        with self.assertRaises(ValueError):
            self.assess([0] * 10, 1.01)
        with self.assertRaises(ValueError):
            self.assess([0] * 10, math.nan)
        with self.assertRaises(ValueError):
            MonthAcceptancePolicy(min_good_share_accept=1.5)
        with self.assertRaises(ValueError):
            MonthAcceptancePolicy(
                min_good_share_accept=0.8, min_good_share_reject_below=0.9
            )
        with self.assertRaises(ValueError):
            MonthAcceptancePolicy(max_unknown_share_accept=math.nan)

    def test_synthetic_concentrated_missingness(self):
        # Calibration scenario (docs/calibration.md): 90% dark, 7% dim,
        # 2% town, 0.9% urban, 0.1% core.  Missing the brightest 5% of
        # area removes ~91% of SOL while good-area share stays 95%.
        strata = [(9000, 0.0), (700, 2.0), (200, 10.0), (90, 50.0), (10, 300.0)]
        flags, reference = [], []
        for count, radiance in strata:
            flags += [0] * count
            reference += [radiance] * count
        # Brightest-first missing: core+urban+town+200 dim pixels = 500 px.
        missing = set(range(9500, 10000))
        flags = [1 if i in missing else f for i, f in enumerate(flags)]
        cov = quality_coverage(flags)
        lit = reference_radiance_coverage(flags, reference)
        self.assertAlmostEqual(cov.good_share, 0.95)
        self.assertAlmostEqual(lit, 1 - 0.9083, delta=0.001)
        self.assertEqual(assess_month(cov, lit_coverage_share=lit).status, "reject")



if __name__ == "__main__":
    unittest.main()
