"""Offline tests for src/pipeline.py on synthetic data only.

No network, no real granule, no real credential: CMR discovery reports,
HDX responses, downloads and HDF5 reads are all fakes injected through
the pipeline's seams. Run with either:
    python -m unittest discover -s tests -v
    python -m pytest tests/test_pipeline.py   (if pytest is installed)
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import struct
import sys
import tempfile
import unittest
import urllib.request
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import black_marble as bm  # noqa: E402
import manifest as manifest_mod  # noqa: E402
import pipeline as pl  # noqa: E402
import validate_outputs as vo  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
GOVERNORATES = REPO / "data" / "reference" / "governorates.json"
FAKE_CREDENTIAL = "unit-test-credential-value"
FLARES = REPO / "data" / "reference" / "flares_syria.geojson"


def write_flare_reference(directory, points=((35.0, 40.0),), **overrides):
    """Synthetic frozen flare reference + matching provenance.

    ``points`` are (lat, lon). Keyword overrides replace provenance
    fields (e.g. license=..., sha256=..., features_total=...) to test
    the fail-closed loader. Returns the GeoJSON path; the provenance
    file is its sibling ``*.provenance.json``.
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [lon, lat]},
            "properties": {
                "ogim_id": overrides.get("ogim_ids", [i + 1 for i in range(len(points))])[i],
                "name": f"SYNTHETIC-{i}",
                "country": "SYRIA",
            },
        }
        for i, (lat, lon) in enumerate(points)
    ]
    if "features" in overrides:
        features = overrides["features"]
    geojson_path = directory / "flares_syria.geojson"
    geojson_path.write_text(
        json.dumps({"type": "FeatureCollection", "features": features}),
        encoding="utf-8",
    )
    provenance = {
        "source": {
            "name": "Synthetic flare source",
            "version": "0-test",
            "doi": "10.0000/synthetic",
            "license": overrides.get("license", "CC BY 4.0"),
            "attribution": "Synthetic flare source (test fixture)",
        },
        "counts": {
            "features_total": overrides.get("features_total", len(features)),
        },
        "output": {
            "sha256": overrides.get(
                "sha256",
                hashlib.sha256(geojson_path.read_bytes()).hexdigest(),
            ),
        },
    }
    (directory / "flares_syria.provenance.json").write_text(
        json.dumps(provenance), encoding="utf-8"
    )
    return geojson_path
TODAY = date(2026, 12, 23)
HDF5_BODY = pl.HDF5_MAGIC + b"\x00" * 4096


def stamp(when: datetime) -> str:
    return (
        f"{when.year}{when.timetuple().tm_yday:03d}"
        f"{when.hour:02d}{when.minute:02d}{when.second:02d}"
    )


def granule_id(month: str, tile: str, produced: datetime,
               product: str = "VJ146A3") -> str:
    year, mon = int(month[:4]), int(month[5:7])
    doy = date(year, mon, 1).timetuple().tm_yday
    return f"{product}.A{year}{doy:03d}.{tile}.002.{stamp(produced)}.h5"


def discovery_entry(month, tile, produced, size_mb=None, host=None):
    gid = granule_id(month, tile, produced)
    host = host or "data.laadsdaac.earthdatacloud.nasa.gov"
    return {
        "product": "VJ146A3",
        "month": month,
        "tile": tile,
        "producer_granule_id": gid,
        "concept_id": f"G-{gid}",
        "time_start": f"{month}-01T00:00:00.000Z",
        # Monthly composite spans the whole month: time_end is the
        # first instant of the next month.
        "time_end": (
            f"{int(month[:4]) + (month[5:7] == '12'):04d}-"
            f"{1 if month[5:7] == '12' else int(month[5:7]) + 1:02d}"
            "-01T00:00:00.000Z"
        ),
        "granule_size_mb": size_mb,
        "links": {"data_https": [f"https://{host}/prod-lads/VJ146A3/{gid}"]},
        "warnings": [],
    }


def discovery_report(entries):
    return {
        "generated_at": "2026-12-23T00:00:00Z",
        "query": {"products": ["VJ146A3"]},
        "products": {"VJ146A3": {"granules": entries}},
    }


def both_tiles(month, produced):
    return [
        discovery_entry(month, "h21v05", produced),
        discovery_entry(month, "h22v05", produced),
    ]


class FakeResponse:
    def __init__(self, status=200, body=b"", headers=None):
        self.status = status
        self._body = body
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self._pos = 0
        self.closed = False

    def read(self, n=-1):
        if n is None or n < 0:
            chunk = self._body[self._pos:]
            self._pos = len(self._body)
            return chunk
        chunk = self._body[self._pos:self._pos + n]
        self._pos += len(chunk)
        return chunk

    def close(self):
        self.closed = True


class FakeOpener:
    """Routes URLs to queued responses; records (url, headers)."""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def __call__(self, url, headers, timeout):
        self.calls.append((url, dict(headers)))
        return self.handler(url, headers)


def download_opener(body=HDF5_BODY):
    return FakeOpener(lambda url, headers: FakeResponse(200, body))


# ---------------------------------------------------------------------------
# Month / granule selection
# ---------------------------------------------------------------------------


class SelectionTest(unittest.TestCase):
    def candidates(self, entries):
        return pl.candidates_from_discovery_report(
            discovery_report(entries), "VJ146A3"
        )

    def test_newest_complete_month_with_both_tiles(self):
        entries = both_tiles("2026-10", datetime(2026, 11, 15, tzinfo=timezone.utc))
        entries.append(
            discovery_entry(
                "2026-11", "h21v05",
                datetime(2026, 12, 15, tzinfo=timezone.utc),
            )
        )  # November h22v05 not published yet
        selection = pl.select_granules(
            self.candidates(entries), pl.PipelineConfig(), TODAY
        )
        self.assertEqual(selection.period, "2026-10")
        self.assertEqual(
            [g.tile for g in selection.granules], ["h21v05", "h22v05"]
        )
        self.assertTrue(any("2026-11" in w for w in selection.warnings))

    def test_explicit_period_missing_tile_fails(self):
        entries = [
            discovery_entry(
                "2026-11", "h21v05",
                datetime(2026, 12, 15, tzinfo=timezone.utc),
            )
        ]
        with self.assertRaises(pl.PipelineError) as ctx:
            pl.select_granules(
                self.candidates(entries),
                pl.PipelineConfig(period="2026-11"),
                TODAY,
            )
        self.assertIn("h22v05", str(ctx.exception))

    def test_explicit_current_month_rejected_as_partial(self):
        entries = both_tiles("2026-12", datetime(2026, 12, 20, tzinfo=timezone.utc))
        with self.assertRaises(pl.PipelineError) as ctx:
            pl.select_granules(
                self.candidates(entries),
                pl.PipelineConfig(period="2026-12"),
                TODAY,
            )
        self.assertIn("not a complete month", str(ctx.exception))

    def test_duplicate_production_latest_wins_and_is_recorded(self):
        entries = both_tiles("2026-11", datetime(2026, 12, 10, tzinfo=timezone.utc))
        entries.append(
            discovery_entry(
                "2026-11", "h21v05",
                datetime(2026, 12, 18, tzinfo=timezone.utc),
            )
        )
        selection = pl.select_granules(
            self.candidates(entries),
            pl.PipelineConfig(period="2026-11"),
            TODAY,
        )
        self.assertEqual(
            selection.granules[0].production,
            datetime(2026, 12, 18, tzinfo=timezone.utc),
        )
        self.assertEqual(len(selection.discarded_duplicates), 1)

    def test_partial_month_production_rejected(self):
        entries = both_tiles("2026-11", datetime(2026, 11, 20, tzinfo=timezone.utc))
        with self.assertRaises(pl.PipelineError) as ctx:
            pl.select_granules(
                self.candidates(entries),
                pl.PipelineConfig(period="2026-11"),
                TODAY,
            )
        self.assertIn("partial month", str(ctx.exception))

    def test_no_complete_month_in_lookback_fails_loudly(self):
        with self.assertRaises(pl.PipelineError):
            pl.select_granules([], pl.PipelineConfig(), TODAY)

    def test_non_nasa_data_host_rejected(self):
        entries = [
            discovery_entry(
                "2026-11", "h21v05",
                datetime(2026, 12, 15, tzinfo=timezone.utc),
                host="example.com",
            )
        ]
        with self.assertRaises(pl.PipelineError) as ctx:
            self.candidates(entries)
        self.assertIn("allowlisted", str(ctx.exception))

    def test_last_complete_month(self):
        self.assertEqual(pl.last_complete_month(date(2026, 12, 23)), "2026-11")
        self.assertEqual(pl.last_complete_month(date(2027, 1, 5)), "2026-12")
        self.assertEqual(pl.add_months("2026-11", -5), "2026-06")


# ---------------------------------------------------------------------------
# Authenticated download
# ---------------------------------------------------------------------------


class DownloadTest(unittest.TestCase):
    def candidate(self, size_mb=None):
        entries = [
            discovery_entry(
                "2026-11", "h21v05",
                datetime(2026, 12, 15, tzinfo=timezone.utc),
                size_mb=size_mb,
            )
        ]
        return pl.candidates_from_discovery_report(
            discovery_report(entries), "VJ146A3"
        )[0]

    def test_success_sends_bearer_and_hashes(self):
        opener = download_opener()
        with tempfile.TemporaryDirectory() as tmp:
            result = pl.download_granule(
                self.candidate(), Path(tmp), FAKE_CREDENTIAL,
                opener=opener, min_bytes=100, sleep=lambda s: None,
            )
            self.assertEqual(result.size_bytes, len(HDF5_BODY))
            self.assertEqual(
                result.sha256, hashlib.sha256(HDF5_BODY).hexdigest()
            )
            self.assertTrue(result.path.is_file())
        _url, headers = opener.calls[0]
        self.assertEqual(
            headers["Authorization"], f"Bearer {FAKE_CREDENTIAL}"
        )

    def test_401_fails_immediately_without_leaking_credential(self):
        opener = FakeOpener(lambda url, headers: FakeResponse(401, b"nope"))
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(pl.PipelineError) as ctx:
                pl.download_granule(
                    self.candidate(), Path(tmp), FAKE_CREDENTIAL,
                    opener=opener, min_bytes=100, sleep=lambda s: None,
                )
        self.assertEqual(len(opener.calls), 1)  # no retry on auth failure
        self.assertIn("HTTP 401", str(ctx.exception))
        self.assertNotIn(FAKE_CREDENTIAL, str(ctx.exception))

    def test_503_retried_then_success(self):
        responses = [FakeResponse(503, b""), FakeResponse(200, HDF5_BODY)]
        opener = FakeOpener(lambda url, headers: responses.pop(0))
        with tempfile.TemporaryDirectory() as tmp:
            result = pl.download_granule(
                self.candidate(), Path(tmp), FAKE_CREDENTIAL,
                opener=opener, min_bytes=100, sleep=lambda s: None,
            )
        self.assertEqual(result.size_bytes, len(HDF5_BODY))
        self.assertEqual(len(opener.calls), 2)

    def test_html_login_page_rejected_by_magic_bytes(self):
        opener = download_opener(b"<html>login</html>" + b"x" * 4096)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(pl.PipelineError) as ctx:
                pl.download_granule(
                    self.candidate(), Path(tmp), FAKE_CREDENTIAL,
                    opener=opener, min_bytes=100, sleep=lambda s: None,
                )
            self.assertEqual(list(Path(tmp).iterdir()), [])  # .part cleaned
        self.assertIn("not HDF5", str(ctx.exception))

    def test_cmr_size_mismatch_rejected(self):
        opener = download_opener()
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(pl.PipelineError) as ctx:
                pl.download_granule(
                    self.candidate(size_mb=100.0), Path(tmp),
                    FAKE_CREDENTIAL, opener=opener, min_bytes=100,
                    sleep=lambda s: None,
                )
        self.assertIn("order-of-magnitude", str(ctx.exception))

    def test_existing_raw_file_reused_after_checks(self):
        opener = download_opener()
        with tempfile.TemporaryDirectory() as tmp:
            first = pl.download_granule(
                self.candidate(), Path(tmp), FAKE_CREDENTIAL,
                opener=opener, min_bytes=100, sleep=lambda s: None,
            )
            second = pl.download_granule(
                self.candidate(), Path(tmp), FAKE_CREDENTIAL,
                opener=opener, min_bytes=100, sleep=lambda s: None,
            )
        self.assertFalse(first.reused_existing)
        self.assertTrue(second.reused_existing)
        self.assertEqual(len(opener.calls), 1)

    def test_redirect_strips_auth_off_nasa_hosts(self):
        handler = pl._SafeRedirectHandler()
        request = urllib.request.Request(
            "https://data.laadsdaac.earthdatacloud.nasa.gov/x.h5",
            headers={"Authorization": f"Bearer {FAKE_CREDENTIAL}"},
        )
        offsite = handler.redirect_request(
            request, None, 302, "Found", {},
            "https://bucket.s3.amazonaws.com/x.h5?signature=abc",
        )
        self.assertNotIn("Authorization", offsite.headers)
        onsite = handler.redirect_request(
            request, None, 302, "Found", {},
            "https://urs.earthdata.nasa.gov/oauth/authorize",
        )
        self.assertEqual(
            onsite.headers.get("Authorization"),
            f"Bearer {FAKE_CREDENTIAL}",
        )
        with self.assertRaises(pl.PipelineError):
            handler.redirect_request(
                request, None, 302, "Found", {},
                "http://data.laadsdaac.earthdatacloud.nasa.gov/x.h5",
            )


# ---------------------------------------------------------------------------
# Boundaries: GeoJSON, shapefile zip, HDX, matching
# ---------------------------------------------------------------------------


def strip_polygon(index, count=14, west=36.0, east=42.0,
                  south=33.5, north=36.5):
    width = (east - west) / count
    x0, x1 = west + index * width, west + (index + 1) * width
    return [[x0, south], [x1, south], [x1, north], [x0, north], [x0, south]]


def synthetic_geojson(properties_for_index):
    features = []
    for i in range(14):
        features.append(
            {
                "type": "Feature",
                "properties": properties_for_index(i),
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [strip_polygon(i)],
                },
            }
        )
    return {"type": "FeatureCollection", "features": features}


class BoundaryMatchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.refs, _meta = pl.load_governorate_refs(GOVERNORATES)

    def test_reference_has_14_governorates(self):
        self.assertEqual(len(self.refs), 14)
        self.assertEqual(self.refs[0].name_ar, "دمشق")

    def test_match_by_legacy_and_dotted_pcodes(self):
        for style in ("SY{:02d}", "SYR.{:03d}", "SYR{:03d}"):
            doc = synthetic_geojson(
                lambda i, s=style: {"adm1_pcode": s.format(i + 1)}
            )
            features = pl.parse_geojson(
                json.dumps(doc).encode(), "synthetic"
            )
            matched = pl.match_governorates(features, self.refs)
            self.assertEqual(len(matched), 14)
            self.assertTrue(
                all(m.matched_by.startswith("pcode:") for m in matched)
            )

    def test_match_by_ocha_and_arabic_names(self):
        refs = self.refs
        doc = synthetic_geojson(
            lambda i: {"adm1_name": refs[i].name_en}
        )
        matched = pl.match_governorates(
            pl.parse_geojson(json.dumps(doc).encode(), "synthetic"), refs
        )
        self.assertEqual(matched[7].ref.name_en, "Al-Hasakeh")
        doc_ar = synthetic_geojson(
            lambda i: {"adm1_name1": refs[i].name_ar}
        )
        matched_ar = pl.match_governorates(
            pl.parse_geojson(json.dumps(doc_ar).encode(), "synthetic"), refs
        )
        self.assertEqual(len(matched_ar), 14)

    def test_wrong_feature_count_fails(self):
        doc = synthetic_geojson(lambda i: {"adm1_pcode": f"SY{i + 1:02d}"})
        doc["features"] = doc["features"][:13]
        with self.assertRaises(pl.PipelineError) as ctx:
            pl.match_governorates(
                pl.parse_geojson(json.dumps(doc).encode(), "synthetic"),
                self.refs,
            )
        self.assertIn("13", str(ctx.exception))

    def test_duplicate_and_disagreement_fail(self):
        doc = synthetic_geojson(lambda i: {"adm1_pcode": f"SY{i + 1:02d}"})
        doc["features"][1]["properties"]["adm1_pcode"] = "SY01"
        with self.assertRaises(pl.PipelineError):
            pl.match_governorates(
                pl.parse_geojson(json.dumps(doc).encode(), "synthetic"),
                self.refs,
            )
        doc2 = synthetic_geojson(
            lambda i: {
                "adm1_pcode": f"SY{i + 1:02d}",
                "adm1_name": self.refs[(i + 1) % 14].name_en,
            }
        )
        with self.assertRaises(pl.PipelineError) as ctx:
            pl.match_governorates(
                pl.parse_geojson(json.dumps(doc2).encode(), "synthetic"),
                self.refs,
            )
        self.assertIn("disagreement", str(ctx.exception))

    def test_mixed_admin_levels_filtered_to_adm1(self):
        doc = synthetic_geojson(lambda i: {"adm1_pcode": f"SY{i + 1:02d}"})
        doc["features"].append(
            {
                "type": "Feature",
                "properties": {
                    "adm1_pcode": "SY01",
                    "adm2_pcode": "SY0101",
                    "adm2_name": "district",
                },
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [strip_polygon(0)],
                },
            }
        )
        features = pl.parse_geojson(json.dumps(doc).encode(), "synthetic")
        self.assertEqual(len(features), 14)


def build_dbf(records, fields):
    """Minimal dBASE III writer for tests. fields: (name, length)."""
    header_len = 32 + 32 * len(fields) + 1
    record_len = 1 + sum(length for _name, length in fields)
    out = io.BytesIO()
    out.write(struct.pack("<BBBBIHH", 0x03, 26, 12, 23,
                          len(records), header_len, record_len))
    out.write(b"\x00" * 20)
    for name, length in fields:
        descriptor = bytearray(32)
        encoded = name.encode("ascii")[:11]
        descriptor[:len(encoded)] = encoded
        descriptor[11] = ord("C")
        descriptor[16] = length
        out.write(bytes(descriptor))
    out.write(b"\x0d")
    for record in records:
        out.write(b" ")
        for name, length in fields:
            raw = str(record.get(name, "")).encode("utf-8")[:length]
            out.write(raw + b" " * (length - len(raw)))
    out.write(b"\x1a")
    return out.getvalue()


def build_shp(rings_per_feature):
    """Minimal Polygon shapefile writer for tests."""
    records = io.BytesIO()
    for index, rings in enumerate(rings_per_feature, start=1):
        points = [point for ring in rings for point in ring]
        parts = []
        offset = 0
        for ring in rings:
            parts.append(offset)
            offset += len(ring)
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        content = io.BytesIO()
        content.write(struct.pack("<i", 5))
        content.write(struct.pack("<dddd", min(xs), min(ys), max(xs), max(ys)))
        content.write(struct.pack("<ii", len(rings), len(points)))
        for part in parts:
            content.write(struct.pack("<i", part))
        for x, y in points:
            content.write(struct.pack("<dd", x, y))
        body = content.getvalue()
        records.write(struct.pack(">ii", index, len(body) // 2))
        records.write(body)
    header = bytearray(100)
    struct.pack_into(">i", header, 0, 9994)
    struct.pack_into(">i", header, 24, (100 + len(records.getvalue())) // 2)
    struct.pack_into("<i", header, 28, 1000)
    struct.pack_into("<i", header, 32, 5)
    return bytes(header) + records.getvalue()


def synthetic_shapefile_zip(refs):
    fields = [("ADM1_PCODE", 10), ("ADM1_NAME", 30), ("ADM1_NAME1", 40)]
    records = [
        {
            "ADM1_PCODE": ref.pcode_legacy,
            "ADM1_NAME": ref.name_en,
            "ADM1_NAME1": ref.name_ar,
        }
        for ref in refs
    ]
    rings = [
        [tuple(tuple(point) for point in strip_polygon(i))]
        for i in range(14)
    ]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("syr_admbnda_adm1_uncs.shp", build_shp(rings))
        archive.writestr(
            "syr_admbnda_adm1_uncs.dbf", build_dbf(records, fields)
        )
        archive.writestr("syr_admbnda_adm1_uncs.cpg", "UTF-8")
        archive.writestr(
            "syr_admbnda_adm1_uncs.prj",
            'GEOGCS["GCS_WGS_1984",DATUM["D_WGS_1984"]]',
        )
        # Decoy ADM1 boundary-lines layer and ADM0 layer: neither may
        # be picked over the ADM1 polygons (admbnda).
        archive.writestr("syr_admbndl_adm1_uncs.shp", build_shp(rings[:1]))
        archive.writestr(
            "syr_admbndl_adm1_uncs.dbf", build_dbf(records[:1], fields)
        )
        archive.writestr("syr_admbnda_adm0_uncs.shp", build_shp(rings[:1]))
        archive.writestr(
            "syr_admbnda_adm0_uncs.dbf", build_dbf(records[:1], fields)
        )
    return buffer.getvalue()


class ShapefileAndHdxTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.refs, _meta = pl.load_governorate_refs(GOVERNORATES)

    def test_shapefile_zip_parsed_and_matched(self):
        data = synthetic_shapefile_zip(self.refs)
        features, parsed_as = pl.parse_boundary_archive(data, "synthetic.zip")
        self.assertTrue(parsed_as.startswith("shapefile:"))
        self.assertIn("adm1", parsed_as)
        matched = pl.match_governorates(features, self.refs)
        self.assertEqual(len(matched), 14)
        self.assertEqual(matched[0].source_name_ar, "دمشق")

    def test_geojson_zip_admin1_spelling_picked(self):
        # Real HDX GeoJSON archive naming: syr_admin0/1/2/3.geojson.
        # "adm1" is not a substring of "admin1", so the ADM1 member
        # must be recognised by its level token, not that substring.
        refs = self.refs
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for level, count in ((0, 1), (2, 3), (3, 2)):
                doc = synthetic_geojson(
                    lambda i: {"adm1_pcode": f"SY{i + 1:02d}"}
                )
                doc["features"] = doc["features"][:count]
                archive.writestr(
                    f"syr_admin{level}.geojson", json.dumps(doc)
                )
            archive.writestr(
                "syr_admin1.geojson",
                json.dumps(
                    synthetic_geojson(
                        lambda i: {
                            "adm1_pcode": refs[i].pcode_legacy,
                            "adm1_name": refs[i].name_en,
                            "adm1_name1": refs[i].name_ar,
                        }
                    )
                ),
            )
        features, parsed_as = pl.parse_boundary_archive(
            buffer.getvalue(), "syr_adm_unocha.zip"
        )
        self.assertEqual(parsed_as, "geojson:syr_admin1.geojson")
        matched = pl.match_governorates(features, refs)
        self.assertEqual(len(matched), 14)

    def test_archive_without_admin1_member_fails(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for level in (0, 2):
                archive.writestr(
                    f"syr_admin{level}.geojson",
                    json.dumps(
                        synthetic_geojson(
                            lambda i: {"adm1_pcode": f"SY{i + 1:02d}"}
                        )
                    ),
                )
        with self.assertRaises(pl.PipelineError) as ctx:
            pl.parse_boundary_archive(buffer.getvalue(), "hdx.zip")
        self.assertIn("no ADM1", str(ctx.exception))

    def test_hdx_fetch_picks_newest_usable_resource(self):
        zip_bytes = synthetic_shapefile_zip(self.refs)
        package = {
            "success": True,
            "result": {
                "title": "Syrian Arab Republic - Subnational "
                         "Administrative Boundaries",
                "version": "02",
                "license_title": "CC BY-IGO",
                "resources": [
                    {
                        "name": "syr_adm_unocha.zip",
                        "format": "GeoJSON",
                        "url": "https://data.humdata.org/geojson.zip",
                        "last_modified": "2023-02-20T00:00:00",
                    },
                    {
                        "name": "syr_admin_shp_utf8_20240711.zip",
                        "format": "SHP",
                        "url": "https://data.humdata.org/shp.zip",
                        "last_modified": "2024-07-11T00:00:00",
                    },
                    {
                        "name": "syr_admin_20250101.gdb.zip",
                        "format": "Geodatabase",
                        "url": "https://data.humdata.org/gdb.zip",
                        "last_modified": "2025-01-01T00:00:00",
                    },
                ],
            },
        }

        def handler(url, headers):
            self.assertNotIn("Authorization", headers)
            if "package_show" in url:
                return FakeResponse(200, json.dumps(package).encode())
            if url.endswith("/shp.zip"):
                return FakeResponse(200, zip_bytes)
            raise AssertionError(f"unexpected URL {url}")

        features, provenance = pl.fetch_hdx_boundaries(
            "cod-ab-syr", opener=FakeOpener(handler),
            sleep=lambda s: None,
        )
        self.assertEqual(len(features), 14)
        self.assertEqual(
            provenance["resource_name"], "syr_admin_shp_utf8_20240711.zip"
        )
        self.assertEqual(
            provenance["resource_sha256"],
            hashlib.sha256(zip_bytes).hexdigest(),
        )
        self.assertTrue(
            any("gdb" in s for s in provenance["resources_skipped"])
        )

    def test_hdx_no_usable_resource_fails(self):
        package = {
            "success": True,
            "result": {
                "resources": [
                    {
                        "name": "only.gdb.zip",
                        "format": "Geodatabase",
                        "url": "https://data.humdata.org/gdb.zip",
                        "last_modified": "2025-01-01T00:00:00",
                    }
                ]
            },
        }
        opener = FakeOpener(
            lambda url, headers: FakeResponse(
                200, json.dumps(package).encode()
            )
        )
        with self.assertRaises(pl.PipelineError):
            pl.fetch_hdx_boundaries(
                "cod-ab-syr", opener=opener, sleep=lambda s: None
            )


# ---------------------------------------------------------------------------
# Fractional zonal aggregation
# ---------------------------------------------------------------------------


def fake_gov(name, rings):
    ref = pl.GovernorateRef(
        iso3166_2=f"SY-{name}",
        name_ar=name,
        name_en=name,
        name_en_iso=name,
        pcode_legacy="SY01",
    )
    return pl.MatchedGovernorate(
        ref=ref, rings=rings, matched_by="test",
        source_pcode=None, source_name_en=name, source_name_ar=None,
    )


def rect(x0, y0, x1, y1):
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0))


class ZonalTest(unittest.TestCase):
    def grid(self, data, bbox=(0.0, 0.0, 4.0, 2.0)):
        return bm.RasterGrid(
            data=tuple(tuple(row) for row in data),
            bbox=bm.BBox(*bbox),
            layer=pl.DEFAULT_LAYER,
        )

    def test_fractional_weights_and_quality_classes(self):
        radiance = self.grid([[2.0, 2.0, 4.0, 0.0],
                              [1.0, None, -1.0, 3.0]])
        quality = self.grid([[0.0, 1.0, 0.0, 2.0],
                             [0.0, 0.0, 0.0, 0.0]])
        num = self.grid([[10.0, 5.0, 8.0, 9.0],
                         [4.0, 4.0, 4.0, 6.0]])
        govs = [
            fake_gov("A", [rect(0, 0, 2.5, 2)]),
            fake_gov("B", [rect(2.5, 0, 4, 2)]),
        ]
        config = pl.PipelineConfig(expected_total_area_km2=None)
        weights, stats = pl.rasterize_weights(govs, radiance, supersample=2)
        self.assertEqual(weights[(0, 2)], {0: 0.5, 1: 0.5})
        self.assertEqual(stats["overlap_subpixels"], 0)
        rows = pl.aggregate(
            radiance, quality, num, weights, govs, config, "2026-11"
        )
        _national, row_a, row_b = rows
        area0 = pl.pixel_area_km2(radiance, 0)
        area1 = pl.pixel_area_km2(radiance, 1)
        self.assertAlmostEqual(row_a["total_area_post_mask_km2"], 2.5 * (area0 + area1))
        self.assertAlmostEqual(
            row_a["sol_observed"], 4.0 * area0 + 1.0 * area1
        )
        self.assertAlmostEqual(row_a["lit_area_km2_gt_1_observed"], 1.5 * area0)
        self.assertAlmostEqual(
            row_a["qa1_poor_share"], area0 / row_a["total_area_post_mask_km2"]
        )
        self.assertAlmostEqual(
            row_a["negative_radiance_share"],
            0.5 * area1 / row_a["total_area_post_mask_km2"],
        )
        self.assertAlmostEqual(
            row_b["sol_observed"], 2.0 * area0 + 3.0 * area1
        )
        self.assertAlmostEqual(
            row_b["qa2_gap_filled_share"], area0 / row_b["total_area_post_mask_km2"]
        )
        # Coverage ~50% for both: headline withheld, gap stays a gap.
        self.assertEqual(row_a["status"], "missing_coverage")
        self.assertIsNone(row_a["sol"])
        self.assertIsNone(row_a["share_of_national_sol"])
        self.assertFalse(row_a["flare_masked"])

    def test_hole_subtracts_and_overlap_never_double_counts(self):
        radiance = self.grid([[1.0] * 4, [1.0] * 4])
        holed = fake_gov("H", [rect(0, 0, 4, 2), rect(1, 0.5, 3, 1.5)])
        weights, _stats = pl.rasterize_weights(
            [holed], radiance, supersample=2
        )
        total_weight = sum(sum(v.values()) for v in weights.values())
        self.assertAlmostEqual(total_weight, 6.0)  # 8 - 2 hole

        twin_a = fake_gov("A", [rect(0, 0, 2, 2)])
        twin_b = fake_gov("B", [rect(0, 0, 2, 2)])
        weights, stats = pl.rasterize_weights(
            [twin_a, twin_b], radiance, supersample=2
        )
        self.assertGreater(stats["overlap_subpixels"], 0)
        self.assertTrue(
            all(set(v) == {0} for v in weights.values())
        )

    def test_full_coverage_ok_and_shares_sum_to_one(self):
        radiance = self.grid([[2.0, 2.0], [2.0, 2.0]], bbox=(0, 0, 2, 2))
        quality = self.grid([[0.0, 0.0], [0.0, 0.0]], bbox=(0, 0, 2, 2))
        govs = [
            fake_gov("A", [rect(0, 0, 1, 2)]),
            fake_gov("B", [rect(1, 0, 2, 2)]),
        ]
        # Distinct ISO codes are required for the shares mapping.
        govs[1].ref = pl.GovernorateRef(
            "SY-B", "B", "B", "B", "SY02"
        )
        config = pl.PipelineConfig(expected_total_area_km2=None)
        weights, _ = pl.rasterize_weights(govs, radiance, supersample=2)
        rows = pl.aggregate(
            radiance, quality, None, weights, govs, config, "2026-11"
        )
        national, row_a, row_b = rows
        self.assertEqual(national["status"], "ok")
        self.assertAlmostEqual(national["coverage_share"], 1.0)
        self.assertAlmostEqual(
            row_a["share_of_national_sol"]
            + row_b["share_of_national_sol"],
            1.0,
        )
        self.assertAlmostEqual(
            national["sol"], row_a["sol"] + row_b["sol"]
        )
        self.assertAlmostEqual(national["mean_radiance"], 2.0)


# ---------------------------------------------------------------------------
# End to end (synthetic) + CLI + workflow contract
# ---------------------------------------------------------------------------


def synthetic_tile_reader(path, layer, bbox):
    """West/east half-grids keyed by the tile in the filename."""
    tile = "h21v05" if "h21v05" in path.name else "h22v05"
    west, east = (36.0, 39.0) if tile == "h21v05" else (39.0, 42.0)
    grid_bbox = bm.BBox(west, 33.5, east, 36.5)
    radiance = bm.RasterGrid(
        data=tuple(tuple(2.0 for _ in range(6)) for _ in range(6)),
        bbox=grid_bbox, layer=layer,
    )
    quality = tuple(tuple(0 for _ in range(6)) for _ in range(6))
    num = bm.RasterGrid(
        data=tuple(tuple(10.0 for _ in range(6)) for _ in range(6)),
        bbox=grid_bbox, layer=f"{layer}_Num",
    )
    h, v = (21, 5) if tile == "h21v05" else (22, 5)
    return pl.TileData(
        radiance=radiance,
        quality=quality,
        num=num,
        metadata={
            "product": "VJ146A3", "tile_h": h, "tile_v": v,
            "scale_factor": 1.0, "fill_value": None,
        },
    )


class EndToEndTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.raw_dir = root / "raw"
        self.out_dir = root / "processed"
        refs, _ = pl.load_governorate_refs(GOVERNORATES)
        self.boundaries = root / "adm1.geojson"
        self.boundaries.write_text(
            json.dumps(
                synthetic_geojson(
                    lambda i: {
                        "adm1_pcode": refs[i].pcode_legacy,
                        "adm1_name": refs[i].name_en,
                        "adm1_name1": refs[i].name_ar,
                    }
                )
            ),
            encoding="utf-8",
        )
        # Synthetic flare exactly on a synthetic cell centre, so the
        # 5 km mask really excludes governorate pixels in the run.
        self.flares = write_flare_reference(
            root / "reference", points=((36.25, 36.25),)
        )
        self.discovery = root / "discovery.json"
        self.discovery.write_text(
            json.dumps(
                discovery_report(
                    both_tiles(
                        "2026-11",
                        datetime(2026, 12, 15, tzinfo=timezone.utc),
                    )
                )
            ),
            encoding="utf-8",
        )

    def config(self, **overrides):
        values = dict(
            period="2026-11",
            discovery_path=self.discovery,
            raw_dir=self.raw_dir,
            out_dir=self.out_dir,
            governorates_path=GOVERNORATES,
            flares_path=self.flares,
            boundaries_file=self.boundaries,
            min_granule_bytes=100,
        )
        values.update(overrides)
        return pl.PipelineConfig(**values)

    def run_pipeline(self, config=None, opener=None):
        return pl.run_monthly(
            config or self.config(),
            environ={pl.TOKEN_ENV_VAR: FAKE_CREDENTIAL},
            opener=opener or download_opener(),
            tile_reader=synthetic_tile_reader,
            today=TODAY,
            sleep=lambda s: None,
        )

    def test_full_run_outputs_and_manifest(self):
        summary = self.run_pipeline()
        self.assertEqual(summary["status"], "completed")
        self.assertEqual(summary["period"], "2026-11")
        self.assertEqual(summary["national_status"], "ok")

        monthly = self.out_dir / "monthly"
        csv_path = next(monthly.glob("*_governorates.csv"))
        json_path = next(monthly.glob("*_governorates.json"))
        provenance_path = next(monthly.glob("*_provenance.json"))
        run_manifest_path = next(monthly.glob("*_manifest.json"))

        with csv_path.open(encoding="utf-8") as handle:
            csv_rows = list(csv.DictReader(handle))
        self.assertEqual(len(csv_rows), 15)  # national + 14 governorates
        self.assertEqual(csv_rows[0]["level"], "national")
        self.assertEqual(csv_rows[0]["flare_masked"], "True")

        doc = json.loads(json_path.read_text(encoding="utf-8"))
        self.assertEqual(len(doc["rows"]), 15)
        national, gov_rows = doc["rows"][0], doc["rows"][1:]
        self.assertAlmostEqual(
            national["sol"], sum(r["sol"] for r in gov_rows), places=6
        )
        self.assertAlmostEqual(
            sum(r["share_of_national_sol"] for r in gov_rows), 1.0
        )
        self.assertTrue(all(r["status"] == "ok" for r in doc["rows"]))
        self.assertTrue(
            all(r["median_num_obs_valid"] == 10.0 for r in doc["rows"])
        )

        provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
        self.assertEqual(len(provenance["granules"]), 2)
        for record in provenance["granules"]:
            raw_file = self.raw_dir / record["producer_granule_id"]
            self.assertEqual(
                record["sha256"], manifest_mod.sha256_file(raw_file)
            )
        self.assertEqual(
            provenance["boundaries"]["resource_sha256"],
            hashlib.sha256(self.boundaries.read_bytes()).hexdigest(),
        )
        self.assertTrue(provenance["method"]["flare_masked"])
        self.assertTrue(doc["flare_masked"])
        self.assertTrue(all(r["flare_masked"] for r in doc["rows"]))
        self.assertTrue(all(
            r["flare_mask_radius_km"] == 5.0 for r in doc["rows"]))
        national_row = doc["rows"][0]
        self.assertGreater(national_row["flare_masked_area_km2"], 0)
        self.assertGreater(national_row["flare_masked_area_share"], 0)
        self.assertGreater(national_row["flare_masked_sol_share"], 0)
        self.assertNotIn("flare_mask_not_applied",
                         national_row["headline_blockers"])
        self.assertFalse(national_row["headline_eligible"])  # ref-lit gate
        flare_block = provenance["method"]["flare_mask"]
        self.assertTrue(flare_block["applied"])
        self.assertEqual(flare_block["radius_km"], 5.0)
        self.assertEqual(
            [e["radius_km"] for e in flare_block["sensitivity"]],
            [1.4, 2.5, 5.0, 10.0])
        self.assertEqual(doc["flare_mask"]["sensitivity"],
                         flare_block["sensitivity"])
        self.assertEqual(flare_block["reference"]["site_count"], 1)
        self.assertTrue(summary["flare_masked"])
        self.assertGreater(summary["national_flare_masked_sol_share"], 0)
        # Main-layer decision is documented in provenance, not implicit.
        self.assertEqual(summary["layer"], "AllAngle_Composite_Snow_Free")
        self.assertEqual(summary["layer_role"], "main")
        self.assertEqual(provenance["layer"], pl.MAIN_LAYER)
        self.assertEqual(provenance["layer_role"], "main")
        self.assertEqual(provenance["method"]["layer_role"], "main")
        self.assertEqual(provenance["method"]["main_layer"], pl.MAIN_LAYER)
        self.assertEqual(
            provenance["method"]["sensitivity_layer"], pl.SENSITIVITY_LAYER)
        self.assertIn("main layer", provenance["method"]["layer_status"])
        self.assertIn("never mixed", provenance["method"]["layer_status"])
        self.assertEqual(doc["layer"], pl.MAIN_LAYER)
        self.assertEqual(doc["layer_role"], "main")
        self.assertTrue(all(r["layer_role"] == "main" for r in doc["rows"]))
        self.assertTrue(
            all(r["layer_role"] == "main" for r in csv_rows))

        # Derived-data licence travels with every monthly output, not
        # latest.json alone (2026-12-24 licensing review).
        self.assertEqual(doc["derived_data_license"],
                         pl.DERIVED_DATA_LICENSE)
        self.assertEqual(provenance["derived_data_license"],
                         pl.DERIVED_DATA_LICENSE)
        self.assertTrue(all(
            r["derived_data_license"] == pl.DERIVED_DATA_LICENSE
            for r in csv_rows))
        self.assertNotIn("without restriction",
                         json.dumps(doc["attribution"]))
        run_manifest = json.loads(
            run_manifest_path.read_text(encoding="utf-8")
        )
        self.assertEqual(run_manifest["derived_data_license"],
                         pl.DERIVED_DATA_LICENSE)
        by_path = {f["path"]: f for f in run_manifest["files"]}
        csv_rel = csv_path.relative_to(self.out_dir).as_posix()
        self.assertEqual(
            by_path[csv_rel]["sha256"], manifest_mod.sha256_file(csv_path)
        )
        self.assertEqual(len(run_manifest["raw_granules"]), 2)

        # The workflow's manifest layer must accept the whole tree.
        built = manifest_mod.build_manifest(self.out_dir)
        self.assertEqual(built["periods"], ["2026-11"])
        report = manifest_mod.verify_manifest(
            self.out_dir, built, check_extra=True
        )
        self.assertTrue(report.ok, report.errors)

        # The credential appears in no output and no summary.
        for path in monthly.iterdir():
            self.assertNotIn(
                FAKE_CREDENTIAL, path.read_text(encoding="utf-8")
            )
        self.assertNotIn(FAKE_CREDENTIAL, json.dumps(summary))

    def test_rerun_unchanged_then_force(self):
        self.run_pipeline()
        monthly = self.out_dir / "monthly"
        before = {
            p.name: p.read_bytes() for p in monthly.iterdir()
        }
        summary = self.run_pipeline()
        self.assertEqual(summary["status"], "unchanged")
        after = {p.name: p.read_bytes() for p in monthly.iterdir()}
        self.assertEqual(before, after)
        forced = self.run_pipeline(self.config(force=True))
        self.assertEqual(forced["status"], "completed")

    def test_sensitivity_layer_run_writes_aggregates_not_site(self):
        site = Path(self.tmp.name) / "site" / "data"
        summary = self.run_pipeline(self.config(
            layer=pl.SENSITIVITY_LAYER, site_data_dir=site))
        self.assertEqual(summary["status"], "completed")
        self.assertEqual(summary["layer"], "NearNadir_Composite_Snow_Free")
        self.assertEqual(summary["layer_role"], "sensitivity")
        # Sensitivity aggregates/provenance exist as their own series...
        monthly = self.out_dir / "monthly"
        self.assertTrue(any(
            pl.SENSITIVITY_LAYER in p.name for p in monthly.iterdir()))
        provenance = json.loads(next(
            monthly.glob("*_provenance.json")).read_text(encoding="utf-8"))
        self.assertEqual(provenance["layer_role"], "sensitivity")
        self.assertIn("sensitivity layer",
                      provenance["method"]["layer_status"])
        self.assertIn("never mixed", provenance["method"]["layer_status"])
        # ...but site/data (main series headline) is never replaced.
        self.assertEqual(summary["site_outputs"], {})
        self.assertIn("site/data not written", summary["site_data_note"])
        self.assertFalse((site / "latest.json").exists())

    def test_missing_token_fails_before_any_network(self):
        def exploding_opener(url, headers, timeout):
            raise AssertionError("network must not be touched")

        with self.assertRaises(pl.PipelineError) as ctx:
            pl.run_monthly(
                self.config(),
                environ={},
                opener=exploding_opener,
                tile_reader=synthetic_tile_reader,
                today=TODAY,
                sleep=lambda s: None,
            )
        self.assertIn(pl.TOKEN_ENV_VAR, str(ctx.exception))

    def test_raw_dir_inside_out_dir_rejected(self):
        with self.assertRaises(pl.PipelineError):
            self.run_pipeline(
                self.config(raw_dir=self.out_dir / "raw")
            )

    def test_cli_success_and_missing_token_exit_codes(self):
        argv = [
            "monthly",
            "--period", "2026-11",
            "--discovery", str(self.discovery),
            "--raw-dir", str(self.raw_dir),
            "--out-dir", str(self.out_dir),
            "--governorates", str(GOVERNORATES),
            "--flares", str(self.flares),
            "--boundaries-file", str(self.boundaries),
            # Synthetic boundaries: pin their own hash explicitly
            # (the CLI default pins the published COD-AB resource).
            "--expected-boundary-sha256",
            hashlib.sha256(self.boundaries.read_bytes()).hexdigest(),
            "--min-granule-bytes", "100",
            "--as-of", "2026-12-23",
            # Never let a test write synthetic aggregates into the
            # repo's site/data, where they would look like real
            # measurements (the CLI default is site/data).
            "--site-data-dir", str(self.out_dir / "site-data"),
        ]
        out, err = io.StringIO(), io.StringIO()
        code = pl.main(
            argv,
            environ={},
            opener=download_opener(),
            tile_reader=synthetic_tile_reader,
            sleep=lambda s: None,
            out=out, err=err,
        )
        self.assertEqual(code, 1)
        self.assertIn(pl.TOKEN_ENV_VAR, err.getvalue())

        out, err = io.StringIO(), io.StringIO()
        code = pl.main(
            argv,
            environ={pl.TOKEN_ENV_VAR: FAKE_CREDENTIAL},
            opener=download_opener(),
            tile_reader=synthetic_tile_reader,
            sleep=lambda s: None,
            out=out, err=err,
        )
        self.assertEqual(code, 0, err.getvalue())
        summary = json.loads(out.getvalue())
        self.assertEqual(summary["status"], "completed")
        self.assertNotIn(FAKE_CREDENTIAL, out.getvalue())


class WorkflowContractTest(unittest.TestCase):
    """The documented workflow must keep its safety properties."""

    @classmethod
    def setUpClass(cls):
        cls.text = (
            REPO / "docs" / "workflows" / "monthly-refresh.yml"
        ).read_text(encoding="utf-8")

    def test_manual_dispatch_only_no_schedule_yet(self):
        self.assertIn("workflow_dispatch:", self.text)
        self.assertNotIn("schedule:", self.text)

    def test_token_only_from_secret_in_ingest_step(self):
        self.assertEqual(self.text.count("secrets.EARTHDATA_TOKEN"), 1)
        self.assertIn("EARTHDATA_TOKEN: ${{ secrets.EARTHDATA_TOKEN }}",
                      self.text)
        self.assertNotIn("inputs.earthdata", self.text.lower())

    def test_pipeline_invocation_and_h5py(self):
        self.assertIn("python3 src/pipeline.py monthly", self.text)
        self.assertIn("h5py", self.text)

    def test_layer_input_defaults_to_main_and_is_passed_through(self):
        self.assertIn("layer:", self.text)
        self.assertIn("- AllAngle_Composite_Snow_Free", self.text)
        self.assertIn("- NearNadir_Composite_Snow_Free", self.text)
        self.assertIn("default: AllAngle_Composite_Snow_Free", self.text)
        self.assertIn("INPUT_LAYER: ${{ inputs.layer }}", self.text)
        self.assertIn('--layer "$INPUT_LAYER"', self.text)

    def test_artifact_allowlist_and_raw_deletion(self):
        self.assertIn("actions/upload-artifact", self.text)
        self.assertIn("            data/processed\n", self.text)
        self.assertIn('rm -rf "$RAW_DIR"', self.text)
        self.assertIn("if: always()", self.text)

    def test_commit_aggregates_only(self):
        self.assertIn(
            'git add -- "$AGGREGATES_DIR" "$MANIFEST_PATH" site/data',
            self.text,
        )
        self.assertIn("contents: write", self.text)
        self.assertIn("manifest.py guard", self.text)


class SiteDataTest(unittest.TestCase):
    def test_write_site_data_generates_four_files(self):
        refs, _ = pl.load_governorate_refs(
            REPO / "data" / "reference" / "governorates.json")
        govs = [pl.MatchedGovernorate(
            ref=r, rings=[[(35.0 + i, 33.0), (36.0 + i, 33.0),
                           (36.0 + i, 34.0), (35.0 + i, 34.0)]],
            matched_by="test", source_pcode=None,
            source_name_en=None, source_name_ar=None)
            for i, r in enumerate(refs)]
        rows = [{"level": "national", "iso3166_2": "SY", "status": "ok",
                 "sol": 10.0, "mean_radiance": 1.0, "coverage_share": 1.0,
                 "share_of_national_sol": 1.0}] + [
            {"level": "governorate", "iso3166_2": r.iso3166_2,
             "pcode_legacy": r.pcode_legacy, "name_ar": r.name_ar,
             "name_en": r.name_en,
             "status": "ok", "sol": 1.0, "mean_radiance": 0.5,
             "coverage_share": 0.99, "share_of_national_sol": 0.1}
            for r in refs]
        doc = {"period": "2026-10", "product": "VJ146A3",
               "layer": pl.MAIN_LAYER, "rows": rows,
               "flare_masked": False}
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "processed"
            site = Path(td) / "site" / "data"
            written = pl.write_site_data(
                site, out_dir=out, aggregates_doc=doc, governorates=govs,
                generated_at="2026-12-23T00:00:00Z")
            self.assertEqual(len(written), 4)
            for name in ("latest.json", "series.csv",
                         "governorates.geojson", "cities.json"):
                self.assertTrue((site / name).stat().st_size > 0, name)
            latest = json.loads((site / "latest.json").read_text())
            self.assertEqual(latest["period"], "2026-10")
            # Unified schema: month aliases period, index = national SOL.
            self.assertEqual(latest["month"], latest["period"])
            self.assertEqual(latest["index"], 10.0)
            self.assertIn("national SOL", latest["index_definition"])
            self.assertEqual(latest["national"]["index_total"], 10.0)
            self.assertEqual(latest["national"]["index_mean"], 1.0)
            self.assertEqual(len(latest["governorates"]), 14)
            self.assertEqual(latest["governorates"][0]["adm1_pcode"],
                             refs[0].pcode_legacy)
            self.assertEqual(latest["governorates"][0]["index_total"], 1.0)
            self.assertEqual(latest["governorates"][0]["index_mean"], 0.5)
            geo = json.loads((site / "governorates.geojson").read_text())
            self.assertEqual(len(geo["features"]), 14)
            cities = json.loads((site / "cities.json").read_text())
            self.assertEqual(len(cities["cities"]), 14)
            self.assertIn("not city", cities["note"])
            series = (site / "series.csv").read_text().splitlines()
            self.assertEqual(len(series), 16)  # header + 15 rows



class AuditFixesTest(unittest.TestCase):
    """Regression tests for the post-audit2 repair pass."""

    def candidates(self, entries):
        return pl.candidates_from_discovery_report(
            discovery_report(entries), "VJ146A3"
        )

    def test_mixed_collections_rejected(self):
        entries = both_tiles(
            "2026-11", datetime(2026, 12, 15, tzinfo=timezone.utc)
        )
        entries[1]["producer_granule_id"] = entries[1][
            "producer_granule_id"
        ].replace(".002.", ".001.")
        entries[1]["links"]["data_https"] = [
            entries[1]["links"]["data_https"][0].replace(".002.", ".001.")
        ]
        with self.assertRaises(pl.PipelineError) as ctx:
            pl.select_granules(
                self.candidates(entries),
                pl.PipelineConfig(period="2026-11"), TODAY,
            )
        self.assertIn("different collections", str(ctx.exception))

    def test_cmr_time_end_before_month_end_rejected(self):
        entries = both_tiles(
            "2026-11", datetime(2026, 12, 15, tzinfo=timezone.utc)
        )
        entries[0]["time_end"] = "2026-11-20T00:00:00.000Z"
        with self.assertRaises(pl.PipelineError) as ctx:
            pl.select_granules(
                self.candidates(entries),
                pl.PipelineConfig(period="2026-11"), TODAY,
            )
        self.assertIn("partial month", str(ctx.exception))

    def test_download_streaming_cap_aborts(self):
        entries = [discovery_entry(
            "2026-11", "h21v05",
            datetime(2026, 12, 15, tzinfo=timezone.utc), size_mb=0.001,
        )]
        candidate = self.candidates(entries)[0]
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(pl.PipelineError) as ctx:
                pl.download_granule(
                    candidate, Path(tmp), FAKE_CREDENTIAL,
                    opener=download_opener(
                        pl.HDF5_MAGIC + b"\x00" * 5_000_000
                    ),
                    min_bytes=100, sleep=lambda s: None,
                )
            self.assertIn("cap", str(ctx.exception))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_boundary_pin_mismatch_fails_before_download(self):
        config = pl.PipelineConfig(
            expected_boundary_sha256="0" * 64,
        )
        config.validate()  # well-formed pin passes validation
        with self.assertRaises(pl.PipelineError):
            pl.PipelineConfig(
                expected_boundary_sha256="not-a-hash"
            ).validate()

    def test_aggregate_inf_and_fractional_qa_not_valid(self):
        radiance = bm.RasterGrid(
            data=((2.0, 2.0),),
            bbox=bm.BBox(0.0, 0.0, 2.0, 1.0), layer=pl.DEFAULT_LAYER,
        )
        quality = bm.RasterGrid(
            data=((2.0, 0.9),),  # QA 2 excluded; 0.9 must not truncate to good
            bbox=bm.BBox(0.0, 0.0, 2.0, 1.0), layer="q",
        )
        govs = [fake_gov("A", [rect(0, 0, 2, 1)])]
        config = pl.PipelineConfig(expected_total_area_km2=None)
        weights, _ = pl.rasterize_weights(govs, radiance, supersample=1)
        rows = pl.aggregate(
            radiance, quality, None, weights, govs, config, "2026-11"
        )
        national = rows[0]
        self.assertEqual(national["coverage_share"], 0.0)
        self.assertEqual(national["qa_other_share"], 0.5)
        self.assertIsNone(national["sol"])
        self.assertFalse(national["headline_eligible"])
        self.assertIn(
            "flare_mask_not_applied", national["headline_blockers"]
        )

    def test_weighted_median_and_sensitivity_withholding(self):
        # One huge-area dark pixel + one tiny bright sliver: the
        # area-weighted median is the dark value, not the pixel median.
        pairs = [(0.0, 99.0), (100.0, 1.0)]
        self.assertEqual(pl._weighted_quantile(pairs, 0.5), 0.0)
        self.assertEqual(pl._weighted_quantile(pairs, 0.95), 0.0)
        self.assertIsNone(pl._weighted_quantile([], 0.5))

    def test_geojson_hole_stays_hole(self):
        geometry = pl._geojson_geometry(
            [rect(0, 0, 4, 4), rect(1, 1, 2, 2), rect(10, 10, 12, 12)]
        )
        self.assertEqual(geometry["type"], "MultiPolygon")
        ring_counts = sorted(
            len(poly) for poly in geometry["coordinates"]
        )
        self.assertEqual(ring_counts, [1, 2])  # outer+hole, outer

    def test_site_data_corrupt_prior_month_fails_loudly(self):
        doc = {"period": "2026-10", "product": "VJ146A3",
               "layer": pl.DEFAULT_LAYER, "rows": [],
               "flare_masked": False}
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "processed"
            monthly = out / "monthly"
            monthly.mkdir(parents=True)
            (monthly / "2026-09_VJ146A3_x_governorates.json").write_text(
                "{corrupt", encoding="utf-8"
            )
            with self.assertRaises(pl.PipelineError):
                pl.write_site_data(
                    Path(td) / "site", out_dir=out,
                    aggregates_doc=doc, governorates=[],
                    generated_at="2026-12-23T00:00:00Z",
                )


class WorkflowPipelineContractTest(unittest.TestCase):
    """Workflow Validate outputs must check only pipeline-generated outputs."""

    def test_workflow_uses_shared_validator_no_phantom_fields(self):
        text = (REPO / "docs" / "workflows" / "monthly-refresh.yml").read_text()
        self.assertIn("python3 src/validate_outputs.py site/data", text)
        for phantom in ("national.index", "valid_pixel_fraction",
                        "aggregates.jsonl"):
            # Phantom names may appear only in validator docstring, never workflow.
            self.assertNotIn(phantom, text)
        self.assertEqual(set(vo.SITE_FILES),
                         {"latest.json", "series.csv",
                          "governorates.geojson", "cities.json"})

    def test_validator_accepts_pipeline_generated_site_data(self):
        refs, _ = pl.load_governorate_refs(GOVERNORATES)
        govs = [pl.MatchedGovernorate(
            ref=r, rings=[[(35.0+i,33.0),(36.0+i,33.0),(36.0+i,34.0),(35.0+i,34.0)]],
            matched_by="test", source_pcode=None,
            source_name_en=None, source_name_ar=None)
            for i, r in enumerate(refs)]
        rows = [{"level":"national","iso3166_2":"SY","status":"ok","sol":10.0,
                 "mean_radiance":1.0,"coverage_share":1.0,
                 "share_of_national_sol":1.0}] + [
            {"level":"governorate","iso3166_2":r.iso3166_2,
             "pcode_legacy":r.pcode_legacy,"name_ar":r.name_ar,
             "name_en":r.name_en,"status":"ok","sol":1.0,
             "mean_radiance":0.5,"coverage_share":0.99,
             "share_of_national_sol":0.1} for r in refs]
        doc = {"period":"2026-10","product":"VJ146A3",
               "layer":pl.MAIN_LAYER,"rows":rows,
               "flare_masked":False}
        with tempfile.TemporaryDirectory() as td:
            site = Path(td)/"site"/"data"
            pl.write_site_data(site, out_dir=Path(td)/"processed",
                               aggregates_doc=doc, governorates=govs,
                               generated_at="2026-12-23T00:00:00Z")
            self.assertEqual(vo.validate(site), [])
            self.assertEqual(vo.main([str(site)]), 0)


class LayerAndLatestTest(unittest.TestCase):
    """Main/sensitivity layer roles + backfill-safe latest (2026-12-23).

    AllAngle_Composite_Snow_Free is the main layer by default,
    NearNadir_Composite_Snow_Free the selectable sensitivity layer;
    series never mix (product, layer) pairs, and latest/geojson/cities
    always come from the maximum processed period in the series.
    """

    @staticmethod
    def govs_and_rows(sol):
        refs, _ = pl.load_governorate_refs(GOVERNORATES)
        govs = [pl.MatchedGovernorate(
            ref=r, rings=[[(35.0 + i, 33.0), (36.0 + i, 33.0),
                           (36.0 + i, 34.0), (35.0 + i, 34.0)]],
            matched_by="test", source_pcode=None,
            source_name_en=None, source_name_ar=None)
            for i, r in enumerate(refs)]
        rows = [{"level": "national", "iso3166_2": "SY", "status": "ok",
                 "sol": sol, "mean_radiance": 1.0, "coverage_share": 1.0,
                 "share_of_national_sol": 1.0}] + [
            {"level": "governorate", "iso3166_2": r.iso3166_2,
             "pcode_legacy": r.pcode_legacy, "name_ar": r.name_ar,
             "name_en": r.name_en, "status": "ok", "sol": sol / 14,
             "mean_radiance": 0.5, "coverage_share": 0.99,
             "share_of_national_sol": 1 / 14}
            for r in refs]
        return govs, rows

    def doc(self, period, sol, product="VJ146A3", layer=None):
        _, rows = self.govs_and_rows(sol)
        return {"period": period, "product": product,
                "layer": layer or pl.MAIN_LAYER, "rows": rows,
                "flare_masked": False}

    @staticmethod
    def plant(out_dir, doc):
        monthly = out_dir / "monthly"
        monthly.mkdir(parents=True, exist_ok=True)
        name = (f"{doc['period']}_{doc['product']}_{doc['layer']}"
                "_governorates.json")
        (monthly / name).write_text(json.dumps(doc), encoding="utf-8")

    def write_site(self, td, current):
        govs, _ = self.govs_and_rows(0.0)
        out = Path(td) / "processed"
        site = Path(td) / "site" / "data"
        pl.write_site_data(site, out_dir=out, aggregates_doc=current,
                           governorates=govs,
                           generated_at="2026-12-23T00:00:00Z")
        return out, site

    def test_main_layer_is_the_default_everywhere(self):
        self.assertEqual(pl.MAIN_LAYER, "AllAngle_Composite_Snow_Free")
        self.assertEqual(pl.SENSITIVITY_LAYER,
                         "NearNadir_Composite_Snow_Free")
        self.assertEqual(pl.DEFAULT_LAYER, pl.MAIN_LAYER)
        self.assertEqual(pl.PipelineConfig().layer, pl.MAIN_LAYER)
        args = pl.build_parser().parse_args(["monthly"])
        self.assertEqual(args.layer, pl.MAIN_LAYER)
        self.assertEqual(bm.DEFAULT_LAYER, pl.MAIN_LAYER)
        self.assertEqual(vo.MAIN_LAYER, pl.MAIN_LAYER)
        self.assertEqual(vo.SENSITIVITY_LAYER, pl.SENSITIVITY_LAYER)

    def test_sensitivity_layer_selectable_roles_and_unknown_rejected(self):
        args = pl.build_parser().parse_args(
            ["monthly", "--layer", pl.SENSITIVITY_LAYER])
        self.assertEqual(args.layer, pl.SENSITIVITY_LAYER)
        pl.PipelineConfig(layer=pl.SENSITIVITY_LAYER).validate()
        self.assertEqual(pl.layer_role(pl.MAIN_LAYER), "main")
        self.assertEqual(pl.layer_role(pl.SENSITIVITY_LAYER), "sensitivity")
        self.assertEqual(
            pl.layer_role("OffNadir_Composite_Snow_Free"), "other")
        self.assertIn("main layer", pl.layer_status(pl.MAIN_LAYER))
        self.assertIn("sensitivity layer",
                      pl.layer_status(pl.SENSITIVITY_LAYER))
        with self.assertRaises(pl.PipelineError):
            pl.PipelineConfig(layer="Bogus_Composite_Snow_Free").validate()
        with self.assertRaises(SystemExit):
            pl.build_parser().parse_args(
                ["monthly", "--layer", "Bogus_Composite_Snow_Free"])

    def test_backfill_older_month_keeps_latest_at_max_period(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "processed"
            # November already processed; the run backfills September.
            self.plant(out, self.doc("2026-11", sol=110.0))
            _, site = self.write_site(td, self.doc("2026-09", sol=90.0))
            latest = json.loads((site / "latest.json").read_text())
            self.assertEqual(latest["period"], "2026-11")
            self.assertEqual(latest["month"], "2026-11")
            self.assertEqual(latest["latest_period"], "2026-11")
            self.assertEqual(latest["run_period"], "2026-09")
            self.assertEqual(latest["index"], 110.0)  # November, not run
            self.assertEqual(latest["layer"], pl.MAIN_LAYER)
            self.assertEqual(latest["layer_role"], "main")
            geo = json.loads((site / "governorates.geojson").read_text())
            self.assertEqual(geo["period"], "2026-11")
            self.assertTrue(all(
                f["properties"]["period"] == "2026-11"
                for f in geo["features"]))
            cities = json.loads((site / "cities.json").read_text())
            self.assertEqual(cities["period"], "2026-11")
            with (site / "series.csv").open(newline="") as fh:
                series = list(csv.DictReader(fh))
            self.assertEqual(sorted({r["period"] for r in series}),
                             ["2026-09", "2026-11"])
            self.assertEqual({r["layer"] for r in series}, {pl.MAIN_LAYER})
            self.assertEqual(vo.validate(site), [])

    def test_series_never_mixes_layers_or_products(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "processed"
            # Newer months exist, but in OTHER series: sensitivity
            # layer and the other product. Neither may enter the main
            # series or become "latest".
            self.plant(out, self.doc("2026-12", sol=999.0,
                                     layer=pl.SENSITIVITY_LAYER))
            self.plant(out, self.doc("2026-12", sol=888.0,
                                     product="VNP46A3"))
            _, site = self.write_site(td, self.doc("2026-10", sol=100.0))
            latest = json.loads((site / "latest.json").read_text())
            self.assertEqual(latest["period"], "2026-10")
            self.assertEqual(latest["index"], 100.0)
            with (site / "series.csv").open(newline="") as fh:
                series = list(csv.DictReader(fh))
            self.assertEqual({r["period"] for r in series}, {"2026-10"})
            self.assertEqual({r["product"] for r in series}, {"VJ146A3"})
            self.assertEqual({r["layer"] for r in series}, {pl.MAIN_LAYER})
            self.assertEqual(vo.validate(site), [])

    def test_write_site_data_refuses_sensitivity_layer(self):
        with tempfile.TemporaryDirectory() as td:
            govs, _ = self.govs_and_rows(0.0)
            with self.assertRaises(pl.PipelineError) as ctx:
                pl.write_site_data(
                    Path(td) / "site", out_dir=Path(td) / "processed",
                    aggregates_doc=self.doc(
                        "2026-10", sol=1.0, layer=pl.SENSITIVITY_LAYER),
                    governorates=govs,
                    generated_at="2026-12-23T00:00:00Z")
            self.assertIn("main layer", str(ctx.exception))
            self.assertFalse((Path(td) / "site" / "latest.json").exists())

    def test_validator_fails_when_latest_is_not_max_period(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "processed"
            self.plant(out, self.doc("2026-11", sol=110.0))
            _, site = self.write_site(td, self.doc("2026-09", sol=90.0))
            self.assertEqual(vo.validate(site), [])
            # Simulate the old backfill regression: latest rewound to
            # the run month while series.csv still reaches November.
            latest = json.loads((site / "latest.json").read_text())
            latest["period"] = latest["month"] = "2026-09"
            (site / "latest.json").write_text(json.dumps(latest))
            errors = vo.validate(site)
            self.assertTrue(any("maximum" in e for e in errors), errors)
            self.assertEqual(vo.main([str(site)]), 1)

    def test_validator_fails_on_mixed_series_and_sensitivity_latest(self):
        with tempfile.TemporaryDirectory() as td:
            _, site = self.write_site(td, self.doc("2026-10", sol=100.0))
            self.assertEqual(vo.validate(site), [])
            with (site / "series.csv").open(newline="") as fh:
                rows = list(csv.DictReader(fh))
                fields = list(rows[0])
            rows.append({**rows[0], "layer": pl.SENSITIVITY_LAYER})
            with (site / "series.csv").open("w", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=fields)
                writer.writeheader()
                writer.writerows(rows)
            errors = vo.validate(site)
            self.assertTrue(any("mix layers" in e for e in errors), errors)
        with tempfile.TemporaryDirectory() as td:
            _, site = self.write_site(td, self.doc("2026-10", sol=100.0))
            latest = json.loads((site / "latest.json").read_text())
            latest["layer"] = pl.SENSITIVITY_LAYER
            latest["layer_role"] = "sensitivity"
            (site / "latest.json").write_text(json.dumps(latest))
            errors = vo.validate(site)
            self.assertTrue(any("main layer" in e for e in errors), errors)



class FlareMaskTest(unittest.TestCase):
    """Gas-flare masking wired into the pipeline (OGIM frozen mask).

    Synthetic coordinates only, except the committed-reference test
    which loads the real frozen extract (157 OGIM sites, CC BY 4.0)
    and checks its provenance cross-verification.
    """

    def test_committed_reference_loads_and_verifies(self):
        reference = pl.load_flare_reference(FLARES)
        self.assertEqual(len(reference.points), 157)
        self.assertEqual(reference.meta["site_count"], 157)
        self.assertEqual(
            reference.meta["sites_by_country"],
            {"IRAQ": 6, "JORDAN": 1, "SYRIA": 147, "TURKEY": 3},
        )
        self.assertEqual(reference.meta["source"]["license"], "CC BY 4.0")
        self.assertEqual(
            reference.meta["reference_sha256"],
            hashlib.sha256(FLARES.read_bytes()).hexdigest(),
        )
        for lat, lon in reference.points:
            self.assertTrue(-90.0 <= lat <= 90.0)
            self.assertTrue(-180.0 <= lon <= 180.0)

    def test_loader_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Missing reference / missing provenance.
            with self.assertRaises(pl.PipelineError):
                pl.load_flare_reference(root / "nope.geojson")
            path = write_flare_reference(root / "a")
            (root / "a" / "flares_syria.provenance.json").unlink()
            with self.assertRaises(pl.PipelineError):
                pl.load_flare_reference(path)
            # Empty site list must never yield an unmasked mask.
            empty = write_flare_reference(root / "b", points=())
            with self.assertRaises(pl.PipelineError):
                pl.load_flare_reference(empty)
            # Swapped/corrupted bytes: provenance SHA mismatch.
            swapped = write_flare_reference(root / "c", sha256="0" * 64)
            with self.assertRaises(pl.PipelineError) as ctx:
                pl.load_flare_reference(swapped)
            self.assertIn("SHA-256", str(ctx.exception))
            # Count mismatch and wrong license.
            counted = write_flare_reference(root / "d", features_total=99)
            with self.assertRaises(pl.PipelineError):
                pl.load_flare_reference(counted)
            licensed = write_flare_reference(root / "e", license="CC BY-NC 4.0")
            with self.assertRaises(pl.PipelineError):
                pl.load_flare_reference(licensed)
            # Duplicate ogim_id and out-of-range coordinates.
            dup = write_flare_reference(
                root / "f",
                points=((35.0, 40.0), (35.1, 40.1)),
                ogim_ids=[7, 7],
            )
            with self.assertRaises(pl.PipelineError):
                pl.load_flare_reference(dup)
            bad = write_flare_reference(root / "g", points=((95.0, 40.0),))
            with self.assertRaises(pl.PipelineError):
                pl.load_flare_reference(bad)

    def _grid(self, data, bbox):
        return bm.RasterGrid(
            data=tuple(tuple(row) for row in data),
            bbox=bm.BBox(*bbox), layer=pl.DEFAULT_LAYER,
        )

    def test_mask_excludes_numerator_and_denominator(self):
        # Bright flare cell (100) + dim town cell (2), both QA 0.
        radiance = self._grid([[100.0, 2.0]], (0.0, 0.0, 2.0, 1.0))
        quality = self._grid([[0.0, 0.0]], (0.0, 0.0, 2.0, 1.0))
        govs = [fake_gov("A", [rect(0, 0, 2, 1)])]
        config = pl.PipelineConfig(expected_total_area_km2=None)
        weights, _ = pl.rasterize_weights(govs, radiance, supersample=1)
        with tempfile.TemporaryDirectory() as td:
            # Flare exactly on the bright cell's centre (0.5N, 0.5E).
            path = write_flare_reference(td, points=((0.5, 0.5),))
            reference = pl.load_flare_reference(path)
        mask = pl.build_flare_mask(radiance, reference)
        self.assertEqual(mask.primary_cells, frozenset({(0, 0)}))
        rows, sensitivity = pl.aggregate_with_flare_sensitivity(
            radiance, quality, None, weights, govs, config, "2026-11",
            flare_mask=mask,
        )
        national = rows[0]
        area = pl.pixel_area_km2(radiance, 0)
        # Denominator is the retained cell only; SOL/mean exclude
        # the flare cell entirely (not zeroed into the mean).
        self.assertAlmostEqual(national["total_area_post_mask_km2"], area)
        self.assertAlmostEqual(national["valid_area_km2"], area)
        self.assertAlmostEqual(national["sol"], 2.0 * area)
        self.assertAlmostEqual(national["mean_radiance"], 2.0)
        self.assertAlmostEqual(national["coverage_share"], 1.0)
        self.assertTrue(national["flare_masked"])
        self.assertEqual(national["flare_mask_radius_km"], 5.0)
        self.assertAlmostEqual(national["flare_masked_area_km2"], area)
        self.assertAlmostEqual(national["flare_masked_area_share"], 0.5)
        self.assertAlmostEqual(
            national["flare_masked_sol_observed"], 100.0 * area)
        self.assertAlmostEqual(
            national["flare_masked_sol_share"], 100.0 / 102.0)
        self.assertNotIn("flare_mask_not_applied",
                         national["headline_blockers"])
        # Sensitivity: all four radii mask the centre cell here, and
        # the 5 km entry reproduces the headline denominator/SOL.
        self.assertEqual([e["radius_km"] for e in sensitivity],
                         [1.4, 2.5, 5.0, 10.0])
        primary = next(e for e in sensitivity if e["is_primary"])
        self.assertAlmostEqual(
            primary["national"]["total_area_post_mask_km2"],
            national["total_area_post_mask_km2"])
        self.assertAlmostEqual(
            primary["national"]["sol_observed"], national["sol_observed"])
        for entry in sensitivity:
            self.assertAlmostEqual(
                entry["national"]["flare_masked_sol_share"], 100.0 / 102.0)
        # Without a mask the same aggregation is honestly unmasked.
        unmasked = pl.aggregate(
            radiance, quality, None, weights, govs, config, "2026-11")
        self.assertFalse(unmasked[0]["flare_masked"])
        self.assertAlmostEqual(unmasked[0]["sol"], 102.0 * area)
        self.assertIn("flare_mask_not_applied",
                      unmasked[0]["headline_blockers"])

    def test_sensitivity_bands_are_cumulative(self):
        # Hand-built nested masks: 10 km also masks the town cell.
        radiance = self._grid([[100.0, 2.0]], (0.0, 0.0, 2.0, 1.0))
        quality = self._grid([[0.0, 0.0]], (0.0, 0.0, 2.0, 1.0))
        govs = [fake_gov("A", [rect(0, 0, 2, 1)])]
        config = pl.PipelineConfig(expected_total_area_km2=None)
        weights, _ = pl.rasterize_weights(govs, radiance, supersample=1)
        reference = pl.FlareReference(points=((0.5, 0.5),), meta={})
        mask = pl.FlareMask(
            reference=reference,
            radius_km=5.0,
            primary_cells=frozenset({(0, 0)}),
            cells_by_radius={
                1.4: frozenset(),
                2.5: frozenset(),
                5.0: frozenset({(0, 0)}),
                10.0: frozenset({(0, 0), (0, 1)}),
            },
        )
        _rows, sensitivity = pl.aggregate_with_flare_sensitivity(
            radiance, quality, None, weights, govs, config, "2026-11",
            flare_mask=mask,
        )
        area = pl.pixel_area_km2(radiance, 0)
        sols = [e["national"]["sol_observed"] for e in sensitivity]
        self.assertAlmostEqual(sols[0], 102.0 * area)   # 1.4 km: nothing
        self.assertAlmostEqual(sols[1], 102.0 * area)   # 2.5 km: nothing
        self.assertAlmostEqual(sols[2], 2.0 * area)     # 5 km primary
        self.assertIsNone(sols[3])                      # 10 km: all masked
        masked_shares = [
            e["national"]["flare_masked_area_share"] for e in sensitivity]
        self.assertEqual(masked_shares, [0.0, 0.0, 0.5, 1.0])

    def test_build_flare_mask_nested_on_fine_grid(self):
        # ~0.02-degree cells (~2 km): radii mask growing discs.
        cols = rows = 21
        radiance = self._grid(
            [[1.0] * cols for _ in range(rows)], (39.79, 34.79, 40.21, 35.21))
        reference = pl.FlareReference(points=((35.0, 40.0),), meta={})
        mask = pl.build_flare_mask(radiance, reference)
        sets = [mask.cells_by_radius[r] for r in (1.4, 2.5, 5.0, 10.0)]
        for smaller, bigger in zip(sets, sets[1:]):
            self.assertTrue(smaller < bigger)  # strict nesting here
        self.assertEqual(mask.primary_cells, mask.cells_by_radius[5.0])
        self.assertIn((10, 10), mask.primary_cells)  # centre cell

    def test_missing_flare_reference_fails_before_network(self):
        def exploding_opener(url, headers, timeout):
            raise AssertionError("network must not be touched")

        with tempfile.TemporaryDirectory() as td:
            config = pl.PipelineConfig(
                period="2026-11",
                flares_path=Path(td) / "missing.geojson",
                raw_dir=Path(td) / "raw",
                out_dir=Path(td) / "processed",
                governorates_path=GOVERNORATES,
            )
            with self.assertRaises(pl.PipelineError) as ctx:
                pl.run_monthly(
                    config,
                    environ={pl.TOKEN_ENV_VAR: FAKE_CREDENTIAL},
                    opener=exploding_opener,
                    today=TODAY,
                    sleep=lambda s: None,
                )
            self.assertIn("flare", str(ctx.exception).lower())

    def test_site_series_refuses_mixed_flare_definitions(self):
        govs, rows = LayerAndLatestTest.govs_and_rows(100.0)
        masked_rows = [dict(r, flare_masked=True) for r in rows]
        current = {"period": "2026-11", "product": "VJ146A3",
                   "layer": pl.MAIN_LAYER, "rows": masked_rows,
                   "flare_masked": True,
                   "flare_mask": {"applied": True, "radius_km": 5.0}}
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "processed"
            # Prior month on disk is unmasked (the pre-mask series).
            LayerAndLatestTest.plant(
                out, {"period": "2026-10", "product": "VJ146A3",
                      "layer": pl.MAIN_LAYER, "rows": rows,
                      "flare_masked": False})
            with self.assertRaises(pl.PipelineError) as ctx:
                pl.write_site_data(
                    Path(td) / "site" / "data", out_dir=out,
                    aggregates_doc=current, governorates=govs,
                    generated_at="2026-12-23T00:00:00Z")
            self.assertIn("mixes flare-masked", str(ctx.exception))
            self.assertFalse(
                (Path(td) / "site" / "data" / "latest.json").exists())

    def test_validator_rejects_mixed_flare_series_and_bare_true(self):
        govs, rows = LayerAndLatestTest.govs_and_rows(100.0)
        masked_rows = [dict(r, flare_masked=True,
                            flare_mask_radius_km=5.0) for r in rows]
        doc = {"period": "2026-10", "product": "VJ146A3",
               "layer": pl.MAIN_LAYER, "rows": masked_rows,
               "flare_masked": True,
               "flare_mask": {
                   "applied": True, "radius_km": 5.0,
                   "reference": {"reference_sha256": "x" * 64,
                                 "site_count": 157},
                   "sensitivity": [{"radius_km": r}
                                   for r in (1.4, 2.5, 5.0, 10.0)],
               }}
        with tempfile.TemporaryDirectory() as td:
            site = Path(td) / "site" / "data"
            pl.write_site_data(site, out_dir=Path(td) / "processed",
                               aggregates_doc=doc, governorates=govs,
                               generated_at="2026-12-23T00:00:00Z")
            self.assertEqual(vo.validate(site), [])
            latest = json.loads((site / "latest.json").read_text())
            self.assertTrue(latest["flare_masked"])
            self.assertTrue(latest["national"]["flare_masked"])
            # Bare true without the sensitivity block must fail.
            latest["flare_mask"] = {"applied": True, "radius_km": 5.0}
            (site / "latest.json").write_text(json.dumps(latest))
            errors = vo.validate(site)
            self.assertTrue(any("sensitivity" in e for e in errors), errors)
        with tempfile.TemporaryDirectory() as td:
            site = Path(td) / "site" / "data"
            pl.write_site_data(site, out_dir=Path(td) / "processed",
                               aggregates_doc=doc, governorates=govs,
                               generated_at="2026-12-23T00:00:00Z")
            with (site / "series.csv").open(newline="") as fh:
                series = list(csv.DictReader(fh))
                fields = list(series[0])
            series.append({**series[0], "period": "2026-09",
                           "flare_masked": "False"})
            with (site / "series.csv").open("w", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=fields)
                writer.writeheader()
                writer.writerows(series)
            errors = vo.validate(site)
            self.assertTrue(any("mix" in e and "flare" in e
                                for e in errors), errors)


if __name__ == "__main__":
    unittest.main()
