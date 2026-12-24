"""Headline-gate, manifest series-role, and masked-zero tests.

Regression context (2026-12-23 audit): 2026-10/11 published
latest.json `index` with headline_eligible=false on every row and no
provisional label; data/manifest.json counted NearNadir sensitivity
records inside total_records with no series split; Ar-Raqqa's masked
SOL is exactly 0.0 over 146.75 km2 of valid masked area and read as
a possible aggregation bug instead of exact-zero data.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import black_marble as bm  # noqa: E402
import manifest as manifest_mod  # noqa: E402
import pipeline as pl  # noqa: E402
import validate_outputs as vo  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
GOVERNORATES = REPO / "data" / "reference" / "governorates.json"


def govs_and_doc(sol=100.0, eligible=False, blockers=None):
    refs, _ = pl.load_governorate_refs(GOVERNORATES)
    govs = [pl.MatchedGovernorate(
        ref=r, rings=[[(35.0 + i, 33.0), (36.0 + i, 33.0),
                       (36.0 + i, 34.0), (35.0 + i, 34.0)]],
        matched_by="test", source_pcode=None,
        source_name_en=None, source_name_ar=None)
        for i, r in enumerate(refs)]
    if blockers is None:
        blockers = ([] if eligible
                    else ["reference_lit_coverage_not_evaluated"])
    base = {"status": "ok", "coverage_share": 1.0,
            "headline_eligible": eligible,
            "headline_blockers": blockers, "flare_masked": False}
    rows = [{"level": "national", "iso3166_2": "SY", "sol": sol,
             "mean_radiance": 1.0, "share_of_national_sol": 1.0,
             **base}] + [
        {"level": "governorate", "iso3166_2": r.iso3166_2,
         "pcode_legacy": r.pcode_legacy, "name_ar": r.name_ar,
         "name_en": r.name_en,
         "sol": (sol / 14 if sol is not None else None),
         "mean_radiance": 0.5, "share_of_national_sol": 1 / 14,
         **base} for r in refs]
    doc = {"period": "2026-11", "product": "VJ146A3",
           "layer": pl.MAIN_LAYER, "rows": rows, "flare_masked": False}
    return govs, doc


class HeadlineGateTest(unittest.TestCase):
    def write_site(self, td, doc):
        govs, _ = govs_and_doc()
        site = Path(td) / "site" / "data"
        pl.write_site_data(site, out_dir=Path(td) / "processed",
                           aggregates_doc=doc, governorates=govs,
                           generated_at="2026-12-23T00:00:00Z")
        return site

    def test_non_eligible_index_is_labelled_provisional(self):
        _, doc = govs_and_doc()
        with tempfile.TemporaryDirectory() as td:
            site = self.write_site(td, doc)
            latest = json.loads((site / "latest.json").read_text())
            self.assertEqual(latest["index"], 100.0)
            self.assertIs(latest["headline_eligible"], False)
            self.assertEqual(latest["headline_status"],
                             "provisional_not_headline_eligible")
            self.assertEqual(
                latest["headline_blockers"],
                ["reference_lit_coverage_not_evaluated"])
            self.assertEqual(vo.validate(site), [])

    def test_validator_rejects_unlabelled_non_eligible_index(self):
        # The 2026-10/11 regression: index published, no label.
        _, doc = govs_and_doc()
        with tempfile.TemporaryDirectory() as td:
            site = self.write_site(td, doc)
            latest = json.loads((site / "latest.json").read_text())
            del latest["headline_status"]
            del latest["headline_eligible"]
            del latest["headline_blockers"]
            (site / "latest.json").write_text(json.dumps(latest))
            errors = vo.validate(site)
            self.assertTrue(
                any("provisional" in e or "headline_eligible" in e
                    for e in errors), errors)

    def test_validator_rejects_headline_label_on_non_eligible(self):
        _, doc = govs_and_doc()
        with tempfile.TemporaryDirectory() as td:
            site = self.write_site(td, doc)
            latest = json.loads((site / "latest.json").read_text())
            latest["headline_status"] = "headline_eligible"
            (site / "latest.json").write_text(json.dumps(latest))
            errors = vo.validate(site)
            self.assertTrue(any("provisional" in e for e in errors),
                            errors)

    def test_eligible_and_withheld_statuses(self):
        _, doc = govs_and_doc(eligible=True)
        with tempfile.TemporaryDirectory() as td:
            site = self.write_site(td, doc)
            latest = json.loads((site / "latest.json").read_text())
            self.assertEqual(latest["headline_status"],
                             "headline_eligible")
            self.assertEqual(vo.validate(site), [])
        _, doc = govs_and_doc(sol=None)
        with tempfile.TemporaryDirectory() as td:
            site = self.write_site(td, doc)
            latest = json.loads((site / "latest.json").read_text())
            self.assertIsNone(latest["index"])
            self.assertEqual(latest["headline_status"], "withheld")
            self.assertEqual(vo.validate(site), [])


class MaskedZeroTest(unittest.TestCase):
    def test_exact_zero_masked_sol_is_flagged_data(self):
        # Masked cell radiance exactly 0, retained cell bright:
        # masked SOL 0.0 over valid masked area must be flagged,
        # not null and not an unflagged zero (Ar-Raqqa pattern).
        radiance = bm.RasterGrid(
            data=((0.0, 2.0),), bbox=bm.BBox(0.0, 0.0, 2.0, 1.0),
            layer=pl.DEFAULT_LAYER)
        quality = bm.RasterGrid(
            data=((0.0, 0.0),), bbox=bm.BBox(0.0, 0.0, 2.0, 1.0),
            layer=pl.DEFAULT_LAYER)
        ref = pl.GovernorateRef(
            iso3166_2="SY-A", name_ar="A", name_en="A",
            name_en_iso="A", pcode_legacy="SY01")
        gov = pl.MatchedGovernorate(
            ref=ref, rings=[((0, 0), (2, 0), (2, 1), (0, 1), (0, 0))],
            matched_by="test", source_pcode=None,
            source_name_en="A", source_name_ar=None)
        config = pl.PipelineConfig(expected_total_area_km2=None)
        weights, _ = pl.rasterize_weights([gov], radiance, supersample=1)
        mask = pl.FlareMask(
            reference=pl.FlareReference(points=((0.5, 0.5),), meta={}),
            radius_km=5.0, primary_cells=frozenset({(0, 0)}),
            cells_by_radius={r: frozenset({(0, 0)})
                             for r in pl.FLARE_SENSITIVITY_RADII_KM})
        rows, sensitivity = pl.aggregate_with_flare_sensitivity(
            radiance, quality, None, weights, [gov], config, "2026-11",
            flare_mask=mask)
        national = rows[0]
        self.assertGreater(national["flare_masked_valid_area_km2"], 0)
        self.assertEqual(national["flare_masked_sol_observed"], 0.0)
        self.assertIs(national["flare_masked_sol_zero_valid"], True)
        primary = next(e for e in sensitivity if e["is_primary"])
        self.assertIs(
            primary["national"]["flare_masked_sol_zero_valid"], True)

    def test_validator_requires_zero_flag(self):
        _, doc = govs_and_doc()
        for row in doc["rows"]:
            row.update({"flare_masked_valid_area_km2": 146.75,
                        "flare_masked_sol_observed": 0.0})
        govs, _ = govs_and_doc()
        with tempfile.TemporaryDirectory() as td:
            site = Path(td) / "site" / "data"
            pl.write_site_data(site, out_dir=Path(td) / "processed",
                               aggregates_doc=doc, governorates=govs,
                               generated_at="2026-12-23T00:00:00Z")
            errors = vo.validate(site)
            self.assertTrue(
                any("flare_masked_sol_zero_valid" in e for e in errors),
                errors)


class ManifestSeriesRoleTest(unittest.TestCase):
    def test_nearnadir_tagged_outside_main_series(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            monthly = root / "monthly"
            monthly.mkdir()
            header = "period,sol\n"
            (monthly / "2026-10_VJ146A3_AllAngle_Composite_Snow_Free"
                       "_governorates.csv").write_text(
                           header + "2026-10,1\n" * 15)
            (monthly / "2026-10_VJ146A3_NearNadir_Composite_Snow_Free"
                       "_governorates.csv").write_text(
                           header + "2026-10,2\n" * 15)
            (monthly / "2026-11_VJ146A3_AllAngle_Composite_Snow_Free"
                       "_governorates.csv").write_text(
                           header + "2026-11,3\n" * 15)
            manifest = manifest_mod.build_manifest(root)
            self.assertEqual(manifest["total_records"], 45)
            self.assertEqual(manifest["main_series_records"], 30)
            self.assertEqual(
                manifest["records_by_layer_role"]["sensitivity"], 15)
            self.assertEqual(manifest["main_series_periods"],
                             ["2026-10", "2026-11"])
            by_path = {e["path"]: e for e in manifest["files"]}
            near = next(e for p, e in by_path.items()
                        if "NearNadir" in p)
            self.assertEqual(near["layer_role"], "sensitivity")
            self.assertIs(near["in_main_series"], False)
            # A sensitivity file relabelled as main must be rejected.
            near["layer_role"] = "main"
            near["in_main_series"] = True
            with self.assertRaises(manifest_mod.ManifestError):
                manifest_mod._validate_manifest(manifest)


if __name__ == "__main__":
    unittest.main()
