"""Derived-data licence propagation + NASA/LAADS wording tests.

Regression context (2026-12-24 licensing review, section 3): the
``derived_data_license`` field reached ``site/data/latest.json`` only,
so a downloaded governorates/series/manifest file detached from its
CC BY scope; and the operative attribution text described LAADS DAAC
data as shared "without restriction" / "دون قيود", broader than the
project's own wording should be. The adopted wording is "used subject
to NASA/LAADS terms, with acknowledgement and citation" (وفق شروط
NASA/LAADS مع الإقرار والاقتباس). Verbatim source quotes in
docs/licensing-attribution.md section 2.1 are evidence, not operative
text, and are intentionally not asserted here.
"""
import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import manifest as manifest_mod  # noqa: E402
import pipeline as pl  # noqa: E402
import validate_outputs as vo  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
LICENCE = pl.DERIVED_DATA_LICENSE


def govs_and_doc():
    refs, _ = pl.load_governorate_refs(
        REPO / "data" / "reference" / "governorates.json")
    govs = [pl.MatchedGovernorate(
        ref=r, rings=[[(35.0 + i, 33.0), (36.0 + i, 33.0),
                       (36.0 + i, 34.0), (35.0 + i, 34.0)]],
        matched_by="test", source_pcode=None,
        source_name_en=None, source_name_ar=None)
        for i, r in enumerate(refs)]
    base = {"status": "ok", "coverage_share": 1.0,
            "headline_eligible": False,
            "headline_blockers": ["reference_lit_coverage_not_evaluated"],
            "flare_masked": False}
    rows = [{"level": "national", "iso3166_2": "SY", "sol": 100.0,
             "mean_radiance": 1.0, "share_of_national_sol": 1.0,
             **base}] + [
        {"level": "governorate", "iso3166_2": r.iso3166_2,
         "pcode_legacy": r.pcode_legacy, "name_ar": r.name_ar,
         "name_en": r.name_en, "sol": 100.0 / 14,
         "mean_radiance": 0.5, "share_of_national_sol": 1 / 14,
         **base} for r in refs]
    doc = {"period": "2026-11", "product": "VJ146A3",
           "layer": pl.MAIN_LAYER, "rows": rows, "flare_masked": False}
    return govs, doc


class WordingTest(unittest.TestCase):
    def test_licence_statement_identical_across_modules(self):
        self.assertEqual(manifest_mod.DERIVED_DATA_LICENSE, LICENCE)
        self.assertEqual(vo.DERIVED_DATA_LICENSE, LICENCE)

    def test_attribution_wording_tightened(self):
        for product in ("VJ146A3", "VNP46A3"):
            attr = pl.nasa_attribution(product)
            self.assertIn("Subject to NASA/LAADS terms", attr["terms"])
            self.assertIn(
                "used subject to NASA/LAADS terms, with acknowledgement "
                "and citation", attr["acknowledgement"])
            self.assertNotIn("without restriction", json.dumps(attr))

    def test_operative_texts_have_no_unrestricted_claim(self):
        for rel in ("README.md", "LICENSE-DATA.md", "site/app.js",
                    "src/pipeline.py"):
            text = (REPO / rel).read_text(encoding="utf-8")
            self.assertNotIn("without restriction", text, rel)
            self.assertNotIn("دون قيود", text, rel)
        for rel in ("README.md", "LICENSE-DATA.md", "site/app.js"):
            self.assertIn("وفق شروط", (REPO / rel).read_text(
                encoding="utf-8"), rel)


class SitePropagationTest(unittest.TestCase):
    def write_site(self, td):
        govs, doc = govs_and_doc()
        site = Path(td) / "site" / "data"
        pl.write_site_data(site, out_dir=Path(td) / "processed",
                           aggregates_doc=doc, governorates=govs,
                           generated_at="2026-12-24T00:00:00Z")
        return site

    def test_every_site_output_carries_licence(self):
        with tempfile.TemporaryDirectory() as td:
            site = self.write_site(td)
            for name in ("latest.json", "cities.json",
                         "governorates.geojson"):
                doc = json.loads((site / name).read_text())
                self.assertEqual(doc["derived_data_license"], LICENCE, name)
                self.assertNotIn("without restriction",
                                 json.dumps(doc), name)
            with (site / "series.csv").open(newline="") as fh:
                rows = list(csv.DictReader(fh))
            self.assertTrue(rows)
            self.assertTrue(all(
                r["derived_data_license"] == LICENCE for r in rows))
            self.assertEqual(vo.validate(site), [])

    def test_validator_rejects_missing_licence_anywhere(self):
        for name in ("latest.json", "cities.json",
                     "governorates.geojson"):
            with self.subTest(name=name), \
                    tempfile.TemporaryDirectory() as td:
                site = self.write_site(td)
                doc = json.loads((site / name).read_text())
                del doc["derived_data_license"]
                (site / name).write_text(json.dumps(doc))
                errors = vo.validate(site)
                self.assertTrue(
                    any(name in e and "derived_data_license" in e
                        for e in errors), errors)
        with tempfile.TemporaryDirectory() as td:
            site = self.write_site(td)
            with (site / "series.csv").open(newline="") as fh:
                rows = list(csv.DictReader(fh))
                fields = [f for f in rows[0]
                          if f != "derived_data_license"]
            with (site / "series.csv").open(
                    "w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=fields)
                writer.writeheader()
                writer.writerows(
                    {k: r[k] for k in fields} for r in rows)
            errors = vo.validate(site)
            self.assertTrue(
                any("series.csv" in e and "derived_data_license" in e
                    for e in errors), errors)


class ManifestPropagationTest(unittest.TestCase):
    def test_build_carries_and_validate_rejects_absence(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "monthly").mkdir()
            (root / "monthly" / "2026-11_governorates.csv").write_text(
                "period,sol\n2026-11,1\n")
            manifest = manifest_mod.build_manifest(root)
            self.assertEqual(manifest["derived_data_license"], LICENCE)
            for broken in ({k: v for k, v in manifest.items()
                            if k != "derived_data_license"},
                           {**manifest, "derived_data_license": "CC BY"}):
                with self.assertRaises(manifest_mod.ManifestError):
                    manifest_mod.write_manifest(
                        broken, root / "manifest.json")


class CommittedOutputsTest(unittest.TestCase):
    def test_committed_outputs_carry_licence_and_tightened_wording(self):
        monthly = REPO / "data" / "processed" / "monthly"
        json_paths = sorted(monthly.glob("*.json")) + [
            REPO / "data" / "manifest.json",
            REPO / "site" / "data" / "latest.json",
            REPO / "site" / "data" / "cities.json",
            REPO / "site" / "data" / "governorates.geojson",
        ]
        self.assertGreater(len(json_paths), 10)
        for path in json_paths:
            doc = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(
                doc.get("derived_data_license"), LICENCE, str(path))
            self.assertNotIn("without restriction",
                             path.read_text(encoding="utf-8"), str(path))
        for path in sorted(monthly.glob("*.csv")) + [
                REPO / "site" / "data" / "series.csv"]:
            with path.open(newline="", encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
            self.assertTrue(rows, str(path))
            self.assertTrue(all(
                r.get("derived_data_license") == LICENCE for r in rows),
                str(path))
        self.assertEqual(vo.validate(REPO / "site" / "data"), [])
        manifest_mod.load_manifest(REPO / "data" / "manifest.json")


if __name__ == "__main__":
    unittest.main()
