"""Final audit list (night, unpublished): provisional inside the
number, mean denominator, mask-sensitivity range, share/median/p95
columns, pinned boundary version, post-mask area rename."""
import json
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


class PedantFinalNightTest(unittest.TestCase):
    def test_ui_provisional_inside_number_and_sensitivity(self):
        html = (REPO / "site/index.html").read_text(encoding="utf-8")
        js = (REPO / "site/app.js").read_text(encoding="utf-8")
        self.assertIn("مؤقت (غير عنواني): ", js)
        self.assertIn("مدى حساسية حجب الشعلة", html)
        self.assertIn("flare_mask.sensitivity", js)
        self.assertIn("مقامه المساحة الصالحة بعد حجب الشعلة", js)
        self.assertIn("الحصة من الوطني", html)
        self.assertIn("وسيط الإشعاع", html)
        self.assertIn("المئوي 95", html)
        self.assertIn("share_of_national_sol", js)
        self.assertIn("median_radiance_valid", js)
        self.assertIn("p95_radiance_valid", js)
        # still unpublished
        self.assertIn("noindex", html)

    def test_outputs_renamed_post_mask_area(self):
        latest = json.loads(
            (REPO / "site/data/latest.json").read_text(encoding="utf-8"))
        text = json.dumps(latest)
        self.assertNotIn('"total_area_km2"', text)
        self.assertIn("total_area_post_mask_km2", text)
        self.assertIn("mean_radiance denominator is valid_area_km2",
                      latest["index_definition"])
        series = (REPO / "site/data/series.csv").read_text(
            encoding="utf-8")
        self.assertIn("total_area_post_mask_km2", series.splitlines()[0])
        self.assertNotIn(",total_area_km2,", series)

    def test_boundary_version_pinned_in_cli(self):
        pipeline = (REPO / "src/pipeline.py").read_text(encoding="utf-8")
        self.assertIn("PINNED_BOUNDARY_SHA256", pipeline)
        self.assertIn(
            "2119d965418a2bc2c43f6bfcd447b90f3337dcebbc1c6231d7590f0972f083de",
            pipeline)
        # the pinned hash is the one recorded in published provenance
        prov = json.loads((
            REPO / "data/processed/monthly/"
            "2026-11_VJ146A3_AllAngle_Composite_Snow_Free_provenance.json"
        ).read_text(encoding="utf-8"))
        self.assertEqual(
            prov["boundaries"]["resource_sha256"],
            "2119d965418a2bc2c43f6bfcd447b90f3337dcebbc1c6231d7590f0972f083de")


if __name__ == "__main__":
    unittest.main()
