"""Tests for src/manifest.py -- offline, stdlib only.

Run with either:
    python -m unittest discover -s tests -v
    python -m pytest tests/test_manifest.py -q   (if pytest is available)
"""

import hashlib
import json
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import manifest as m  # noqa: E402


def write(root: Path, rel: str, content: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


CSV_OCT = "governorate,sum_radiance\nDamascus,10\nAleppo,20\n"
CSV_NOV = "governorate,sum_radiance\nDamascus,11\nAleppo,21\nHoms,5\n"


class ManifestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def build_two_months(self):
        write(self.root, "monthly/2026-10_governorates.csv", CSV_OCT)
        write(self.root, "monthly/2026-11_governorates.csv", CSV_NOV)
        return m.build_manifest(
            self.root, generated_at="2026-12-23T00:00:00+00:00"
        )


class TestFingerprintAndBuild(ManifestCase):
    def test_sha256_known_vector(self):
        path = write(self.root, "a.bin", "abc")
        self.assertEqual(
            m.sha256_file(path),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
        )

    def test_build_summary_periods_and_records(self):
        manifest = self.build_two_months()
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(manifest["file_count"], 2)
        self.assertEqual(manifest["periods"], ["2026-10", "2026-11"])
        self.assertEqual(manifest["latest_period"], "2026-11")
        self.assertEqual(manifest["total_records"], 5)
        paths = [e["path"] for e in manifest["files"]]
        self.assertEqual(paths, sorted(paths))
        for entry in manifest["files"]:
            data = (self.root / entry["path"]).read_bytes()
            self.assertEqual(entry["sha256"], hashlib.sha256(data).hexdigest())
            self.assertEqual(entry["size_bytes"], len(data))

    def test_build_is_deterministic(self):
        first = self.build_two_months()
        second = m.build_manifest(
            self.root, generated_at="2026-12-23T00:00:00+00:00"
        )
        self.assertEqual(first, second)

    def test_extract_period(self):
        self.assertEqual(m.extract_period("2026-11_governorates.csv"), "2026-11")
        self.assertEqual(m.extract_period("agg_2026_11.csv"), "2026-11")
        self.assertIsNone(m.extract_period("governorates.csv"))
        # NASA granule day-of-year stamps must not be guessed into a month.
        self.assertIsNone(m.extract_period("VJ146A3.A2025244.h21v05.002.h5"))
        self.assertIsNone(m.extract_period("2026-13_bad.csv"))

    def test_metadata_period_wins_and_provenance_kept(self):
        write(self.root, "granule_record.json", "[]")
        manifest = m.build_manifest(
            self.root,
            metadata_by_path={
                "granule_record.json": {
                    "period": "2026-11",
                    "product": "VJ146A3",
                    "tile": "h21v05",
                }
            },
        )
        entry = manifest["files"][0]
        self.assertEqual(entry["period"], "2026-11")
        self.assertEqual(entry["metadata"]["product"], "VJ146A3")
        self.assertEqual(manifest["latest_period"], "2026-11")

    def test_secret_metadata_rejected(self):
        write(self.root, "x.csv", CSV_OCT)
        with self.assertRaises(m.ManifestError):
            m.build_manifest(
                self.root,
                metadata_by_path={"x.csv": {"earthdata_token": "nope"}},
            )

    def test_path_escape_and_duplicate_rejected(self):
        write(self.root, "x.csv", CSV_OCT)
        with self.assertRaises(m.ManifestError):
            m.build_manifest(self.root, ["../outside.csv"])
        with self.assertRaises(m.ManifestError):
            m.build_manifest(self.root, ["x.csv", "x.csv"])

    def test_symlink_rejected(self):
        target = write(self.root, "real.csv", CSV_OCT)
        link = self.root / "link.csv"
        try:
            link.symlink_to(target)
        except OSError:
            self.skipTest("symlinks unavailable")
        with self.assertRaises(m.ManifestError):
            m.sha256_file(link)
        with self.assertRaises(m.ManifestError):
            m.build_manifest(self.root, ["link.csv"])

    def test_json_and_jsonl_record_counts(self):
        write(self.root, "2026-11_rows.json", json.dumps([{"a": 1}, {"a": 2}]))
        write(self.root, "2026-11_log.jsonl", '{"a":1}\n\n{"a":2}\n{"a":3}\n')
        manifest = m.build_manifest(self.root)
        counts = {e["path"]: e.get("record_count") for e in manifest["files"]}
        self.assertEqual(counts["2026-11_rows.json"], 2)
        self.assertEqual(counts["2026-11_log.jsonl"], 3)


class TestWriteLoadVerify(ManifestCase):
    def test_roundtrip_and_verify_ok(self):
        manifest = self.build_two_months()
        out = self.root / "manifest.json"
        m.write_manifest(manifest, out)
        loaded = m.load_manifest(out)
        self.assertEqual(loaded, manifest)
        report = m.verify_manifest(self.root, loaded)
        self.assertTrue(report.ok, report.errors)
        self.assertEqual(report.checked_files, 2)

    def test_verify_detects_tamper_missing_and_extra(self):
        manifest = self.build_two_months()
        write(self.root, "monthly/2026-11_governorates.csv", CSV_NOV + "X,1\n")
        report = m.verify_manifest(self.root, manifest)
        self.assertFalse(report.ok)
        self.assertTrue(any("2026-11" in e for e in report.errors))

        manifest = self.build_two_months()  # rebuild over tampered bytes
        (self.root / "monthly/2026-10_governorates.csv").unlink()
        report = m.verify_manifest(self.root, manifest)
        self.assertTrue(any("missing" in e for e in report.errors))

        write(self.root, "monthly/2026-10_governorates.csv", CSV_OCT)
        write(self.root, "monthly/2026-12_unrecorded.csv", CSV_NOV)
        report = m.verify_manifest(self.root, manifest, check_extra=True)
        self.assertTrue(any("not in manifest" in e for e in report.errors))

    def test_verify_same_size_content_change(self):
        path = write(self.root, "2026-11_a.csv", "h\n1\n")
        manifest = m.build_manifest(self.root)
        path.write_text("h\n2\n", encoding="utf-8")  # same size, new bytes
        report = m.verify_manifest(self.root, manifest)
        self.assertFalse(report.ok)
        self.assertTrue(any("sha256 mismatch" in e for e in report.errors))

    def test_load_rejects_tampered_summary_and_bad_schema(self):
        manifest = self.build_two_months()
        manifest["file_count"] = 99
        out = write(self.root, "bad.json", json.dumps(manifest))
        with self.assertRaises(m.ManifestError):
            m.load_manifest(out)
        manifest = self.build_two_months()
        manifest["schema_version"] = 2
        out = write(self.root, "bad2.json", json.dumps(manifest))
        with self.assertRaises(m.ManifestError):
            m.load_manifest(out)

    def test_load_rejects_unsafe_paths(self):
        manifest = self.build_two_months()
        manifest["files"][0]["path"] = "../escape.csv"
        out = write(self.root, "bad.json", json.dumps(manifest))
        with self.assertRaises(m.ManifestError):
            m.load_manifest(out)

    def test_everything_works_offline(self):
        manifest = self.build_two_months()
        out = self.root / "manifest.json"
        with mock.patch.object(
            socket, "socket", side_effect=AssertionError("network used")
        ), mock.patch.object(
            socket, "create_connection", side_effect=AssertionError("network used")
        ):
            m.write_manifest(manifest, out)
            loaded = m.load_manifest(out)
            self.assertTrue(m.verify_manifest(self.root, loaded).ok)
            self.assertTrue(m.compare_manifests(loaded, loaded).ok)


class TestGuard(ManifestCase):
    def old_manifest(self):
        write(self.root, "monthly/2026-10_governorates.csv", CSV_OCT)
        return m.build_manifest(self.root)

    def test_growth_passes(self):
        old = self.old_manifest()
        write(self.root, "monthly/2026-11_governorates.csv", CSV_NOV)
        new = m.build_manifest(self.root)
        report = m.compare_manifests(old, new)
        self.assertTrue(report.ok, report.errors)
        self.assertEqual(report.warnings, [])

    def test_date_regression_blocked(self):
        old = self.build_two_months()  # latest 2026-11
        (self.root / "monthly/2026-11_governorates.csv").unlink()
        new = m.build_manifest(self.root)  # latest falls back to 2026-10
        report = m.compare_manifests(old, new)
        self.assertFalse(report.ok)
        self.assertTrue(any("date regression" in e for e in report.errors))
        with self.assertRaises(m.ManifestGuardError):
            report.raise_if_failed()

    def test_period_disappearance_blocked_even_without_regression(self):
        old = self.build_two_months()
        (self.root / "monthly/2026-10_governorates.csv").unlink()
        new = m.build_manifest(self.root)  # latest still 2026-11
        report = m.compare_manifests(old, new)
        self.assertFalse(report.ok)
        self.assertTrue(any("periods disappeared" in e for e in report.errors))

    def test_shrinkage_blocked(self):
        old = self.build_two_months()
        # Truncate November to a header only: records and bytes collapse.
        write(self.root, "monthly/2026-11_governorates.csv",
              "governorate,sum_radiance\n")
        new = m.build_manifest(self.root)
        report = m.compare_manifests(old, new)
        self.assertFalse(report.ok)
        joined = "\n".join(report.errors)
        self.assertIn("record count shrank", joined)
        self.assertIn("total records shrank", joined)

    def test_file_disappearance_blocked(self):
        write(self.root, "monthly/2026-11_governorates.csv", CSV_NOV)
        write(self.root, "monthly/2026-11_quality.csv", CSV_OCT)
        old = m.build_manifest(self.root)
        (self.root / "monthly/2026-11_quality.csv").unlink()
        new = m.build_manifest(self.root)
        report = m.compare_manifests(old, new)
        self.assertFalse(report.ok)
        self.assertTrue(any("files disappeared" in e for e in report.errors))

    def test_small_byte_shrink_within_tolerance_passes(self):
        write(self.root, "2026-11_a.csv", "h\n" + "x" * 1000 + "\n")
        old = m.build_manifest(self.root)
        write(self.root, "2026-11_a.csv", "h\n" + "x" * 990 + "\n")  # ~1% smaller
        new = m.build_manifest(self.root)
        report = m.compare_manifests(old, new)
        self.assertTrue(report.ok, report.errors)
        # ...but the content change is still surfaced as a warning.
        self.assertTrue(any("content changed" in w for w in report.warnings))

    def test_override_requires_reason_and_is_recorded(self):
        old = self.build_two_months()
        write(self.root, "monthly/2026-11_governorates.csv",
              "governorate,sum_radiance\n")
        new = m.build_manifest(self.root)
        report = m.compare_manifests(old, new, allow_shrink=True)
        self.assertFalse(report.ok)  # no reason -> still blocked
        report = m.compare_manifests(
            old, new, allow_shrink=True,
            override_reason="November reprocessed; rows merged upstream",
        )
        self.assertTrue(report.ok, report.errors)
        self.assertTrue(any("allow_shrink" in o for o in report.overrides))
        self.assertTrue(any("overridden" in w for w in report.warnings))

    def test_shrink_override_does_not_excuse_date_regression(self):
        old = self.build_two_months()
        (self.root / "monthly/2026-11_governorates.csv").unlink()
        new = m.build_manifest(self.root)
        report = m.compare_manifests(
            old, new, allow_shrink=True, override_reason="cleanup"
        )
        self.assertFalse(report.ok)
        self.assertTrue(any("date regression" in e for e in report.errors))

    def test_gap_and_no_new_period_are_warnings(self):
        old = self.old_manifest()  # latest 2026-10
        write(self.root, "monthly/2026-12_governorates.csv", CSV_NOV)
        new = m.build_manifest(self.root)
        report = m.compare_manifests(old, new)
        self.assertTrue(report.ok, report.errors)
        self.assertTrue(any("period gap" in w and "2026-11" in w
                            for w in report.warnings))

        same = m.compare_manifests(old, old)
        self.assertTrue(same.ok)
        self.assertTrue(any("no new period" in w for w in same.warnings))


class TestCli(ManifestCase):
    def test_build_verify_guard_fingerprint_exit_codes(self):
        write(self.root, "monthly/2026-11_governorates.csv", CSV_NOV)
        out = self.root / "manifest.json"
        self.assertEqual(
            m.main(["build", "--root", str(self.root), "--out", str(out)]), 0
        )
        # Manifest inside the root must not list itself.
        self.assertNotIn("manifest.json",
                         [e["path"] for e in m.load_manifest(out)["files"]])
        self.assertEqual(
            m.main(["verify", "--root", str(self.root),
                    "--manifest", str(out), "--check-extra"]), 0
        )
        self.assertEqual(
            m.main(["guard", "--old", str(out), "--new", str(out)]), 0
        )
        self.assertEqual(
            m.main(["fingerprint",
                    str(self.root / "monthly/2026-11_governorates.csv")]), 0
        )

    def test_cli_guard_failure_exit_1_and_bad_input_exit_2(self):
        old = self.build_two_months()
        old_path = self.root / "old.json"
        m.write_manifest(old, old_path)
        (self.root / "monthly/2026-11_governorates.csv").unlink()
        new = m.build_manifest(self.root, exclude=["old.json"])
        new_path = self.root / "new.json"
        m.write_manifest(new, new_path)
        self.assertEqual(
            m.main(["guard", "--old", str(old_path), "--new", str(new_path)]), 1
        )
        self.assertEqual(
            m.main(["verify", "--root", str(self.root),
                    "--manifest", str(self.root / "nope.json")]), 2
        )


if __name__ == "__main__":
    unittest.main()
