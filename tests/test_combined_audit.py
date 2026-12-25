"""Combined-audit regression tests (2026-12-24).

Context: the provisional/headline label and units travelled only in
latest.json; cities.json, governorates.geojson, the monthly processed
files (NearNadir without even layer_role) and series.csv carried the
number with status="ok" alone. CI's canonical template guarded the
outputs while the live workflow did not, and docs claimed otherwise.
The manifest's total_records double-counted CSV+JSON copies. The
benchmark evaluator accepted cherry-picked mask radii, fewer than 14
governorates, and a claimed 24-month overlap backed by a short series.
"""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import benchmark_gate as bg  # noqa: E402
import manifest as manifest_mod  # noqa: E402
import validate_outputs as vo  # noqa: E402

REPO = Path(__file__).resolve().parents[1]


class CommittedOutputsTest(unittest.TestCase):
    def test_repo_tree_validates(self):
        self.assertEqual(vo.validate(REPO / "site" / "data"), [])

    def test_stripped_cities_headline_label_fails(self):
        with tempfile.TemporaryDirectory() as td:
            site = Path(td) / "data"
            shutil.copytree(REPO / "site" / "data", site)
            cities = json.loads((site / "cities.json").read_text())
            del cities["headline_status"]
            del cities["cities"][0]["headline_eligible"]
            (site / "cities.json").write_text(json.dumps(cities))
            errors = vo.validate(site)
            self.assertTrue(any("cities.json" in e for e in errors),
                            errors)

    def test_manifest_unique_counts_deduplicate_csv_json(self):
        manifest = json.loads((REPO / "data" / "manifest.json").read_text())
        self.assertEqual(manifest["total_records"], 90)
        self.assertEqual(manifest["unique_total_records"], 45)
        self.assertEqual(manifest["unique_main_series_records"], 30)
        self.assertIn("coverage_scope", manifest)
        report = manifest_mod.verify_manifest(
            REPO / "data" / "processed", manifest, check_extra=True)
        self.assertTrue(report.ok, report.errors)

    def test_nearnadir_identifies_itself_as_sensitivity(self):
        monthly = REPO / "data" / "processed" / "monthly"
        for path in monthly.glob("*NearNadir*.json"):
            doc = json.loads(path.read_text())
            self.assertEqual(doc["layer_role"], "sensitivity", path.name)
            if "rows" in doc:
                self.assertTrue(all(
                    r["layer_role"] == "sensitivity"
                    and r["headline_status"] == "withheld"
                    for r in doc["rows"] if r["sol"] is None))


class SiteAndDocsContractTest(unittest.TestCase):
    def test_site_noindex_and_robots(self):
        html = (REPO / "site" / "index.html").read_text()
        self.assertIn('<meta name="robots" content="noindex, nofollow">',
                      html)
        self.assertIn("Disallow: /",
                      (REPO / "site" / "robots.txt").read_text())

    def test_coverage_badge_is_qualified_post_mask(self):
        app = (REPO / "site" / "app.js").read_text()
        self.assertIn("badge-coverage", app)
        self.assertIn("المساحة المتبقية بعد استبعاد قناع الشعلة", app)

    def test_ci_canonical_template_validates_outputs(self):
        template = (REPO / "docs" / "workflows" / "ci.yml").read_text()
        self.assertIn("python src/validate_outputs.py site/data", template)
        self.assertNotIn("NOT active yet.\n# Activation", template)
        # Owner copied the template over in c5544ad (2026-12-24), so
        # docs must record the live file matching the canonical source
        # while the KNOWN LAG header paragraph stays documented as
        # stale -- not claim the header itself was cleaned.
        testing = (REPO / "docs" / "testing.md").read_text()
        self.assertIn("مطابق له حرفياً منذ `c5544ad`", testing)
        self.assertIn("فقرة `KNOWN LAG` في ترويسة الملفين متقادمة",
                      testing)
        self.assertNotIn("متأخر عن المصدر القانوني", testing)
        self.assertNotIn("نسخة حرفية من قالب", testing)


class BenchmarkHardeningTest(unittest.TestCase):
    def test_cherry_picked_mask_radii_are_insufficient(self):
        gate = bg.evaluate_gate_a({
            "national_coverage": 0.999,
            "governorate_coverage": {f"SY-{i:02d}": 0.99
                                     for i in range(14)},
            "mask_sol_by_radius_km": {"2.5": 100.1, "5": 100.0},
            "mask_sol_by_radius_km_by_governorate": {
                f"SY-{i:02d}": {"1.4": 10.1, "2.5": 10.05,
                                "5": 10.0, "10": 9.95}
                for i in range(14)},
            "top1pct_share": 0.4})
        checks = {c["name"]: c["status"] for c in gate["checks"]}
        self.assertEqual(checks["mask_sensitivity_national"],
                         "insufficient_data")

    def test_short_series_cannot_back_overlap_claim(self):
        govs = {f"SY-{i:02d}": float(14 - i) for i in range(14)}
        gate = bg.evaluate_gate_b({
            "months_overlap": 24,
            "governorate_sol_primary": govs,
            "governorate_sol_secondary": dict(govs),
            "national_monthly_primary": [100.0, 101.0, 102.0],
            "national_monthly_secondary": [100.0, 101.0, 102.0]})
        checks = {c["name"]: c["status"] for c in gate["checks"]}
        self.assertEqual(checks["sign_agreement_sensors"],
                         "insufficient_data")
        self.assertNotEqual(gate["verdict"], "pass")

    def test_fewer_than_14_governorates_is_insufficient(self):
        gate = bg.evaluate_gate_a({
            "national_coverage": 0.999,
            "governorate_coverage": {"SY-DI": 0.99},
            "mask_sol_by_radius_km": {"1.4": 100.5, "2.5": 100.2,
                                      "5": 100.0, "10": 99.8},
            "mask_sol_by_radius_km_by_governorate": {},
            "top1pct_share": 0.4})
        checks = {c["name"]: c["status"] for c in gate["checks"]}
        self.assertEqual(checks["governorate_coverage"],
                         "insufficient_data")


if __name__ == "__main__":
    unittest.main()
