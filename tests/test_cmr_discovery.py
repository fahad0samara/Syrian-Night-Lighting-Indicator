"""Offline tests for src/cmr_discovery.py (no network, no credentials).

Run:  python3 -m unittest discover -s tests -v
(also pytest-compatible)
"""

import io
import json
import os
import sys
import unittest
import urllib.error
from datetime import date

sys.path.insert(
    0, os.path.join(os.path.dirname(__file__), "..", "src"))

import cmr_discovery as cmr  # noqa: E402


# ---------------------------------------------------------------------------
# Fixtures modelled on the live CMR response shape (verified 2026-12-23):
# inherited collection links, overlap month, polygons, CMR-Hits header.
# ---------------------------------------------------------------------------

def make_entry(product="VNP46A3", ymd_doy="2025001", tile="h21v05",
               production="2026064124543", time_start="2025-01-01T00:00:00.000Z",
               time_end="2025-02-01T00:00:00.000Z"):
    name = f"{product}.A{ymd_doy}.{tile}.002.{production}.h5"
    return {
        "id": f"G123-{product}",
        "collection_concept_id": "C3860061042-LAADS",
        "producer_granule_id": name,
        "title": name,
        "time_start": time_start,
        "time_end": time_end,
        "granule_size": "12.5",
        "online_access_flag": True,
        "links": [
            {"rel": "http://esipfed.org/ns/fedsearch/1.1/data#",
             "type": "application/x-hdf5",
             "href": f"https://data.laadsdaac.earthdatacloud.nasa.gov/"
                     f"prod-lads/{product}/{name}"},
            {"rel": "http://esipfed.org/ns/fedsearch/1.1/s3#",
             "href": f"s3://prod-lads/{product}/{name}"},
            {"rel": "http://esipfed.org/ns/fedsearch/1.1/service#",
             "title": "OPeNDAP",
             "href": f"https://ladsweb.modaps.eosdis.nasa.gov/opendap/{name}.html"},
            {"rel": "http://esipfed.org/ns/fedsearch/1.1/documentation#",
             "href": f"http://doi.org/10.5067/VIIRS/{product}.002"},
            # inherited collection-level directory link: must be excluded
            {"inherited": True,
             "rel": "http://esipfed.org/ns/fedsearch/1.1/data#",
             "href": f"https://ladsweb.modaps.eosdis.nasa.gov/archive/allData/5200/{product}/"},
        ],
    }


def page(entries, hits=None, cursor=None):
    headers = {}
    if hits is not None:
        headers["cmr-hits"] = str(hits)
    if cursor:
        headers["cmr-search-after"] = cursor
    body = json.dumps({"feed": {"entry": entries}}).encode()
    return 200, headers, body


class FakeTransport:
    """Queue of responses (or exceptions); records every call."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, headers, timeout):
        self.calls.append((url, dict(headers)))
        if not self.responses:
            raise AssertionError(f"unexpected extra CMR call: {url}")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def make_client(transport, **kw):
    kw.setdefault("sleep", lambda s: None)
    kw.setdefault("jitter", lambda: 0.0)
    return cmr.CMRClient(transport=transport, **kw)


JAN_FEB = [
    make_entry(tile="h21v05"),
    make_entry(tile="h22v05", production="2026064124858"),
    make_entry(ymd_doy="2025032", tile="h21v05",
               time_start="2025-02-01T00:00:00.000Z",
               time_end="2025-03-01T00:00:00.000Z"),
    make_entry(ymd_doy="2025032", tile="h22v05",
               time_start="2025-02-01T00:00:00.000Z",
               time_end="2025-03-01T00:00:00.000Z"),
]


class TestTilesAndMonths(unittest.TestCase):
    def test_syria_is_two_tiles(self):
        self.assertEqual(cmr.tiles_for_bbox(cmr.SYRIA_BBOX), cmr.SYRIA_TILES)
        self.assertEqual(cmr.SYRIA_TILES, ("h21v05", "h22v05"))

    def test_tile_bounds(self):
        self.assertEqual(cmr.tile_bounds("h21v05"), (30.0, 30.0, 40.0, 40.0))
        self.assertEqual(cmr.tile_bounds("h22v05"), (40.0, 30.0, 50.0, 40.0))
        with self.assertRaises(ValueError):
            cmr.tile_bounds("h99v05")
        with self.assertRaises(ValueError):
            cmr.tile_bounds("damascus")

    def test_tile_for_cities(self):
        self.assertEqual(cmr.tile_for_lonlat(36.29, 33.51), "h21v05")  # Damascus
        self.assertEqual(cmr.tile_for_lonlat(41.0, 37.0), "h22v05")    # NE Syria

    def test_boundary_edge_does_not_add_tile(self):
        self.assertEqual(cmr.tiles_for_bbox((30.0, 30.0, 40.0, 40.0)),
                         ("h21v05",))

    def test_month_range_and_validation(self):
        self.assertEqual(cmr.month_range("2024-11", "2025-02"),
                         ["2024-11", "2024-12", "2025-01", "2025-02"])
        with self.assertRaises(ValueError):
            cmr.month_range("2025-03", "2025-01")
        with self.assertRaises(ValueError):
            cmr.parse_month("2025-13")
        with self.assertRaises(ValueError):
            cmr.parse_month("Jan 2025")


class TestParsing(unittest.TestCase):
    def test_filename_parse(self):
        p = cmr.parse_producer_granule_id(
            "VJ146A3.A2024336.h22v05.002.2025119203143.h5")
        self.assertEqual(p["product"], "VJ146A3")
        self.assertEqual(p["tile"], "h22v05")
        self.assertEqual(p["month"], "2024-12")  # day 336 of leap 2024
        self.assertIsNone(cmr.parse_producer_granule_id("random.h5"))
        self.assertIsNone(cmr.parse_producer_granule_id(
            "VNP46A3.A2025366.h21v05.002.2026001000000.h5"))  # no day 366 in 2025

    def test_entry_parse_and_link_classification(self):
        g = cmr.parse_entry(make_entry())
        self.assertEqual((g.product, g.month, g.tile),
                         ("VNP46A3", "2025-01", "h21v05"))
        self.assertEqual(len(g.data_https), 1)
        self.assertTrue(g.data_https[0].endswith(".h5"))
        self.assertEqual(len(g.data_s3), 1)
        self.assertEqual(len(g.opendap), 1)
        self.assertEqual(len(g.documentation), 1)
        # inherited directory link never surfaces as data
        self.assertFalse(any(h.endswith("/") for h in g.data_https))
        self.assertEqual(g.granule_size_mb, 12.5)
        self.assertEqual(g.warnings, ())

    def test_unparseable_entry(self):
        self.assertIsNone(cmr.parse_entry({"producer_granule_id": "x"}))
        self.assertIsNone(cmr.parse_entry("not-a-dict"))


class TestSearch(unittest.TestCase):
    def test_search_filters_overlap_month_and_wrong_tile(self):
        dec = make_entry(ymd_doy="2024336", tile="h21v05",
                         time_start="2024-12-01T00:00:00.000Z",
                         time_end="2025-01-01T00:00:00.000Z")
        neighbour = make_entry(tile="h20v05")  # west of Syria
        transport = FakeTransport(
            [page([dec, neighbour] + JAN_FEB, hits=6, cursor="cur1")])
        client = make_client(transport)
        result = client.search_granules("VNP46A3", "2025-01", "2025-02")
        self.assertEqual(len(result.granules), 4)
        self.assertEqual(result.cmr_hits, 6)
        self.assertEqual(result.filtered_out,
                         {"month_outside_range": 1, "tile_outside_syria": 1})
        # cursor present but all hits collected -> exactly one request
        self.assertEqual(len(transport.calls), 1)
        url, headers = transport.calls[0]
        self.assertIn("short_name=VNP46A3", url)
        self.assertIn("version=2", url)
        self.assertIn("bounding_box=35.7%2C32.0%2C42.4%2C37.3", url)
        # no credentials ever
        self.assertNotIn("Authorization", headers)
        self.assertNotIn("token", url.lower())

    def test_pagination_uses_search_after_cursor(self):
        transport = FakeTransport([
            page(JAN_FEB[:2], hits=4, cursor="cursor-abc"),
            page(JAN_FEB[2:], hits=4, cursor="cursor-def"),
        ])
        result = make_client(transport).search_granules(
            "VNP46A3", "2025-01", "2025-02", page_size=2)
        self.assertEqual(len(result.granules), 4)
        self.assertEqual(result.pages, 2)
        self.assertEqual(transport.calls[1][1].get("CMR-Search-After"),
                         "cursor-abc")

    def test_duplicate_granule_ids_deduped(self):
        transport = FakeTransport([page(JAN_FEB + JAN_FEB[:1], hits=5)])
        result = make_client(transport).search_granules(
            "VNP46A3", "2025-01", "2025-02")
        self.assertEqual(len(result.granules), 4)
        self.assertEqual(result.filtered_out, {"duplicate_granule_id": 1})

    def test_unknown_product_rejected_before_network(self):
        transport = FakeTransport([])
        with self.assertRaises(ValueError):
            make_client(transport).search_granules(
                "MOD09GA", "2025-01", "2025-02")
        self.assertEqual(transport.calls, [])


class TestRetries(unittest.TestCase):
    def test_retries_on_503_then_succeeds_with_backoff(self):
        sleeps = []
        transport = FakeTransport([
            (503, {}, b"busy"), (503, {}, b"busy"),
            page(JAN_FEB, hits=4)])
        client = make_client(transport, sleep=sleeps.append,
                             backoff_base=1.0)
        result = client.search_granules("VNP46A3", "2025-01", "2025-02")
        self.assertEqual(len(result.granules), 4)
        self.assertEqual(sleeps, [1.0, 2.0])  # exponential, jitter=0

    def test_retry_after_header_honoured_and_capped(self):
        sleeps = []
        transport = FakeTransport([
            (429, {"retry-after": "7"}, b"slow down"),
            page(JAN_FEB, hits=4)])
        make_client(transport, sleep=sleeps.append).search_granules(
            "VNP46A3", "2025-01", "2025-02")
        self.assertEqual(sleeps, [7.0])

    def test_no_retry_on_400(self):
        transport = FakeTransport([(400, {}, b"bad param")])
        with self.assertRaises(cmr.CMRError) as ctx:
            make_client(transport).search_granules(
                "VNP46A3", "2025-01", "2025-02")
        self.assertEqual(ctx.exception.status, 400)
        self.assertEqual(len(transport.calls), 1)

    def test_network_error_retried_then_raises(self):
        transport = FakeTransport(
            [urllib.error.URLError("dns")] * 3)
        with self.assertRaises(cmr.CMRError):
            make_client(transport, max_retries=2).search_granules(
                "VNP46A3", "2025-01", "2025-02")
        self.assertEqual(len(transport.calls), 3)


class TestCoverageAndGaps(unittest.TestCase):
    def _granules(self, entries):
        return [cmr.parse_entry(e) for e in entries]

    def test_missing_cell_is_gap_not_zero(self):
        granules = self._granules(JAN_FEB[:3])  # Feb h22v05 missing
        cov = cmr.coverage_report("VNP46A3", granules, "2025-01", "2025-02",
                                  today=date(2025, 6, 1))
        self.assertEqual(cov["expected_cells"], 4)
        self.assertEqual(cov["present_cells"], 3)
        self.assertEqual(cov["gaps"], [{
            "product": "VNP46A3", "month": "2025-02", "tile": "h22v05",
            "status": "missing", "reason": "no_granule_in_cmr"}])
        # a gap carries no numeric radiance-like value at all
        self.assertFalse(any(isinstance(v, (int, float))
                             for gap in cov["gaps"] for v in gap.values()))

    def test_pre_record_months_not_applicable_not_gaps(self):
        cov = cmr.coverage_report("VJ146A3", [], "2017-12", "2018-01",
                                  today=date(2025, 6, 1))
        self.assertEqual(cov["not_applicable_cells"], 2)   # Dec 2017 x2 tiles
        self.assertEqual(cov["missing_cells"], 2)          # Jan 2018 x2 tiles
        self.assertEqual(cov["expected_cells"], 2)

    def test_current_month_gap_flagged_incomplete(self):
        cov = cmr.coverage_report("VJ146A3", [], "2025-06", "2025-06",
                                  today=date(2025, 6, 15))
        self.assertTrue(all(g["reason"] == "month_not_complete_yet"
                            for g in cov["gaps"]))

    def test_current_month_granule_not_plain_present(self):
        # A granule for the still-incomplete month may be a partial
        # production; it must not inflate present/coverage counts.
        entries = [make_entry(ymd_doy="2025152",
                              time_start="2025-06-01T00:00:00.000Z",
                              time_end="2025-07-01T00:00:00.000Z")]
        cov = cmr.coverage_report("VNP46A3", self._granules(entries),
                                  "2025-06", "2025-06",
                                  today=date(2025, 6, 15))
        statuses = {(c["tile"], c["status"]) for c in cov["cells"]}
        self.assertIn(("h21v05", "present_month_not_complete"), statuses)
        self.assertEqual(cov["present_cells"], 0)
        self.assertEqual(cov["expected_cells"], 0)
        self.assertIsNone(cov["coverage_fraction"])
        self.assertEqual(cov["missing_cells"], 0)
        self.assertEqual(cov["incomplete_month_cells"], 2)

    def test_duplicate_productions_flagged(self):
        entries = [make_entry(), make_entry(production="2026070100000")]
        cov = cmr.coverage_report("VNP46A3", self._granules(entries),
                                  "2025-01", "2025-01", today=date(2025, 6, 1))
        self.assertEqual(len(cov["duplicates"]), 1)
        self.assertEqual(cov["present_cells"], 1)


class TestDiscoverAndCLI(unittest.TestCase):
    def test_discover_both_products(self):
        vj = [make_entry(product="VJ146A3", tile=t)
              for t in ("h21v05", "h22v05")]
        transport = FakeTransport([page(vj, hits=2), page(JAN_FEB[:2], hits=2)])
        report = cmr.discover(make_client(transport), "2025-01", "2025-01",
                              today=date(2025, 6, 1))
        self.assertEqual(report["summary"]["total_granules"], 4)
        self.assertEqual(report["summary"]["total_missing_cells"], 0)
        self.assertEqual(list(report["products"]), ["VJ146A3", "VNP46A3"])
        json.dumps(report)  # fully JSON-serialisable

    def test_cli_prints_json(self):
        transport = FakeTransport([page(JAN_FEB, hits=4)])
        out, err = io.StringIO(), io.StringIO()
        code = cmr.main(
            ["--start", "2025-01", "--end", "2025-02",
             "--product", "VNP46A3"],
            client=make_client(transport), out=out, err=err)
        self.assertEqual(code, 0)
        report = json.loads(out.getvalue())
        self.assertEqual(report["summary"]["total_granules"], 4)
        self.assertEqual(report["query"]["tiles"], ["h21v05", "h22v05"])

    def test_cli_error_is_json_on_stderr_exit_2(self):
        transport = FakeTransport([(400, {}, b"nope")])
        out, err = io.StringIO(), io.StringIO()
        code = cmr.main(
            ["--start", "2025-01", "--end", "2025-02",
             "--product", "VNP46A3"],
            client=make_client(transport), out=out, err=err)
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(err.getvalue())["status"], 400)
        self.assertEqual(out.getvalue(), "")

    def test_cli_bad_month_rejected_without_network(self):
        transport = FakeTransport([])
        out, err = io.StringIO(), io.StringIO()
        code = cmr.main(["--start", "2025-13", "--end", "2025-02"],
                        client=make_client(transport), out=out, err=err)
        self.assertEqual(code, 2)
        self.assertEqual(transport.calls, [])


if __name__ == "__main__":
    unittest.main()
