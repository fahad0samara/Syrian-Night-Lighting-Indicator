"""Unit tests for src/black_marble.py using only small synthetic matrices.

No real granule, no network, no credentials.  Run with either:
    python -m unittest discover -s tests -v
    python -m pytest tests/test_black_marble.py   (if pytest is installed)
"""

from __future__ import annotations

import math
import sys
import types
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import black_marble as bm  # noqa: E402


def grid(data, west, south, east, north, layer=bm.DEFAULT_LAYER):
    return bm.RasterGrid(
        data=tuple(tuple(row) for row in data),
        bbox=bm.BBox(west, south, east, north),
        layer=layer,
    )


class FilenameAndTilesTest(unittest.TestCase):
    def test_parse_granule_filename(self):
        parsed = bm.parse_granule_filename(
            "VNP46A3.A2024001.h21v05.002.2024031123456.h5"
        )
        self.assertEqual(parsed.product, "VNP46A3")
        self.assertEqual(parsed.acquisition_date, date(2024, 1, 1))
        self.assertEqual((parsed.tile_h, parsed.tile_v), (21, 5))
        self.assertEqual(parsed.collection, "002")

    def test_parse_noaa20_and_leap_day(self):
        parsed = bm.parse_granule_filename(
            "VJ146A3.A2024060.h22v05.002.2024031123456.h5"
        )
        self.assertEqual(parsed.acquisition_date, date(2024, 2, 29))

    def test_reject_bad_names(self):
        for bad in (
            "VNP46A2.A2024001.h21v05.002.2024031123456.h5",  # daily product
            "VNP46A3.A2023366.h21v05.002.2024031123456.h5",  # not a leap year
            "random.h5",
        ):
            with self.assertRaises(ValueError):
                bm.parse_granule_filename(bad)

    def test_syria_needs_two_tiles(self):
        self.assertEqual(bm.tiles_for_bbox(bm.SYRIA_BBOX), [(21, 5), (22, 5)])
        self.assertEqual(bm.tile_bbox(21, 5), bm.BBox(30.0, 30.0, 40.0, 40.0))
        self.assertEqual(bm.tile_bbox(22, 5), bm.BBox(40.0, 30.0, 50.0, 40.0))

    def test_expected_layers_are_the_28_documented(self):
        self.assertEqual(len(bm.EXPECTED_LAYERS), 28)
        self.assertEqual(len(set(bm.EXPECTED_LAYERS)), 28)
        self.assertIn(bm.DEFAULT_LAYER, bm.EXPECTED_LAYERS)
        # Main layer unified everywhere (methodology 2.3 gate).
        self.assertEqual(bm.DEFAULT_LAYER,
                         "AllAngle_Composite_Snow_Free")
        self.assertEqual(
            bm.companion_layers("AllAngle_Composite_Snow_Free"),
            {
                "num": "AllAngle_Composite_Snow_Free_Num",
                "quality": "AllAngle_Composite_Snow_Free_Quality",
                "std": "AllAngle_Composite_Snow_Free_Std",
            },
        )
        with self.assertRaises(ValueError):
            bm.companion_layers("Land_Water_Mask")


class MetadataTest(unittest.TestCase):
    def test_metadata_from_attrs_bytes_and_filename(self):
        attrs = {
            "ShortName": b"VNP46A3",
            "HorizontalTileNumber": b"21",
            "VerticalTileNumber": b"05",
            "WestBoundingCoord": 30.0,
            "EastBoundingCoord": 40.0,
            "SouthBoundingCoord": 30.0,
            "NorthBoundingCoord": 40.0,
            "RangeBeginningDate": "2024-01-01",
            "VersionID": b"002",
        }
        meta = bm.metadata_from_attrs(
            attrs, filename="VNP46A3.A2024001.h21v05.002.2024031123456.h5"
        )
        self.assertEqual(meta.product, "VNP46A3")
        self.assertEqual((meta.tile_h, meta.tile_v), (21, 5))
        self.assertEqual(meta.bbox, bm.BBox(30.0, 30.0, 40.0, 40.0))
        self.assertEqual(meta.acquisition_date, date(2024, 1, 1))
        # Missing expected attributes are warnings, not failures.
        self.assertTrue(any("missing expected" in w for w in meta.warnings))

    def test_metadata_falls_back_to_tile_bbox_and_warns_on_mismatch(self):
        meta = bm.metadata_from_attrs(
            {"ShortName": "VNP46A3", "HorizontalTileNumber": "22",
             "VerticalTileNumber": "05"},
            filename="VNP46A3.A2024001.h21v05.002.2024031123456.h5",
        )
        self.assertEqual(meta.bbox, bm.BBox(40.0, 30.0, 50.0, 40.0))
        self.assertTrue(any("disagree" in w for w in meta.warnings))

    def test_normalize_attr_value(self):
        self.assertEqual(bm.normalize_attr_value(b"VIIRS\x00"), "VIIRS")
        self.assertEqual(bm.normalize_attr_value([b"a", 1]), ["a", 1])


class ConversionAndQaTest(unittest.TestCase):
    def test_convert_radiance_scale_fill_nan(self):
        raw = [[100, 65535, 0], [25, float("nan"), None]]
        out = bm.convert_radiance(raw, scale_factor=0.1, fill_values=(65535,))
        self.assertEqual(out[0], (10.0, None, 0.0))
        self.assertEqual(out[1][0], 2.5)
        self.assertIsNone(out[1][1])
        self.assertIsNone(out[1][2])

    def test_convert_radiance_offset_valid_range_and_negative(self):
        raw = [[-5, 10, 999]]
        out = bm.convert_radiance(
            raw, scale_factor=1.0, offset=0.5, valid_range=(-10, 100)
        )
        self.assertEqual(out, ((-4.5, 10.5, None),))
        clipped = bm.convert_radiance(raw, clip_negative=True)
        self.assertEqual(clipped[0][0], 0.0)

    def test_quality_mask_default_keeps_good_only(self):
        data = ((1.0, 2.0, 3.0, 4.0),)
        quality = [[0, 1, 2, 255]]
        self.assertEqual(bm.apply_quality_mask(data, quality), ((1.0, None, None, None),))
        self.assertEqual(
            bm.apply_quality_mask(data, quality, keep=(0, 2)),
            ((1.0, None, 3.0, None),),
        )
        # Fill QA is masked even if explicitly kept.
        self.assertEqual(
            bm.apply_quality_mask(data, quality, keep=(0, 1, 2, 255))[0][3], None
        )
        with self.assertRaises(ValueError):
            bm.apply_quality_mask(data, [[0, 0]])

    def test_quality_counts(self):
        counts = bm.quality_counts([[0, 0, 1], [2, 255, 7]])
        self.assertEqual(counts["total_pixels"], 6)
        self.assertEqual(counts["by_value"]["0"]["count"], 2)
        self.assertIn("gap-filled", counts["by_value"]["2"]["meaning"])
        self.assertIn("unknown", counts["by_value"]["7"]["meaning"])


class MosaicClipStatsTest(unittest.TestCase):
    def test_mosaic_two_adjacent_tiles(self):
        west = grid([[1.0, 2.0], [3.0, None]], 38.0, 35.0, 40.0, 37.0)
        east = grid([[5.0, 6.0], [7.0, 8.0]], 40.0, 35.0, 42.0, 37.0)
        merged = bm.mosaic_tiles([west, east])
        self.assertEqual(merged.bbox, bm.BBox(38.0, 35.0, 42.0, 37.0))
        self.assertEqual(
            merged.data,
            ((1.0, 2.0, 5.0, 6.0), (3.0, None, 7.0, 8.0)),
        )

    def test_mosaic_overlap_policies_and_alignment(self):
        a = grid([[2.0]], 0.0, 0.0, 1.0, 1.0)
        b = grid([[4.0]], 0.0, 0.0, 1.0, 1.0)
        self.assertEqual(bm.mosaic_tiles([a, b]).data, ((2.0,),))
        self.assertEqual(bm.mosaic_tiles([a, b], overlap="mean").data, ((3.0,),))
        with self.assertRaises(ValueError):
            bm.mosaic_tiles([a, b], overlap="error")
        misaligned = grid([[1.0]], 0.5, 0.0, 1.5, 1.0)
        with self.assertRaises(ValueError):
            bm.mosaic_tiles([a, misaligned])
        different_res = grid([[1.0, 2.0]], 1.0, 0.0, 2.0, 1.0)
        with self.assertRaises(ValueError):
            bm.mosaic_tiles([a, different_res])

    def test_clip_snaps_outward_to_pixel_edges(self):
        g = grid(
            [[1.0, 2.0, 3.0], [4.0, 5.0, 6.0], [7.0, 8.0, 9.0]],
            35.0, 32.0, 38.0, 35.0,
        )
        clipped = bm.clip_to_bbox(g, bm.BBox(35.4, 32.4, 37.6, 34.6))
        self.assertEqual(clipped.data, ((1.0, 2.0, 3.0), (4.0, 5.0, 6.0), (7.0, 8.0, 9.0)))
        self.assertEqual(clipped.bbox, bm.BBox(35.0, 32.0, 38.0, 35.0))
        inner = bm.clip_to_bbox(g, bm.BBox(36.1, 33.1, 36.9, 33.9))
        self.assertEqual(inner.data, ((5.0,),))
        self.assertEqual(inner.bbox, bm.BBox(36.0, 33.0, 37.0, 34.0))
        with self.assertRaises(ValueError):
            bm.clip_to_bbox(g, bm.BBox(0.0, 0.0, 1.0, 1.0))

    def test_basic_stats(self):
        g = grid([[0.0, 10.0], [20.0, None]], 36.0, 33.0, 38.0, 35.0)
        stats = bm.basic_stats(g, lit_threshold=5.0)
        self.assertEqual(stats.total_pixels, 4)
        self.assertEqual(stats.valid_pixels, 3)
        self.assertAlmostEqual(stats.coverage_share, 0.75)
        self.assertEqual(stats.mean, 10.0)
        self.assertEqual(stats.median, 10.0)
        self.assertEqual(stats.total_radiance_sum, 30.0)
        self.assertEqual(stats.lit_pixels, 2)
        self.assertAlmostEqual(stats.lit_share_of_valid, 2 / 3)
        self.assertIsNotNone(stats.latitude_weighted_mean)
        # No threshold supplied -> no invented lit share.
        self.assertIsNone(bm.basic_stats(g).lit_share_of_valid)

    def test_basic_stats_all_nodata(self):
        stats = bm.basic_stats(grid([[None, None]], 36.0, 33.0, 38.0, 35.0))
        self.assertEqual(stats.valid_pixels, 0)
        self.assertIsNone(stats.mean)

    def test_process_grids_pipeline(self):
        west = grid([[1.0, 2.0]], 39.0, 36.0, 40.0, 37.0)
        east = grid([[3.0, 4.0]], 40.0, 36.0, 41.0, 37.0)
        clipped, stats = bm.process_grids(
            [west, east], bbox=bm.BBox(39.6, 36.1, 40.4, 36.9)
        )
        self.assertEqual(clipped.data, ((2.0, 3.0),))
        self.assertEqual(stats.mean, 2.5)


# --- Fake optional backends: exercise reader logic without the packages ---


class _FakeArray:
    def __init__(self, rows):
        self._rows = rows

    def tolist(self):
        return [list(r) for r in self._rows]


class _FakeDataset:
    def __init__(self, rows, attrs, dtype="uint16"):
        self._rows = rows
        self.attrs = attrs
        self.dtype = dtype
        self.shape = (len(rows), len(rows[0]))

    def __getitem__(self, key):
        row_slice, col_slice = key
        return _FakeArray([row[col_slice] for row in self._rows[row_slice]])


class _FakeH5File:
    datasets = {}
    attrs = {}

    def __init__(self, path, mode):
        self.path, self.mode = path, mode

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def visititems(self, fn):
        for name, ds in self.datasets.items():
            fn(name, ds)

    def __getitem__(self, name):
        return self.datasets[name]


def _fake_h5py(datasets, attrs):
    module = types.ModuleType("h5py")
    file_cls = type("FakeFile", (_FakeH5File,), {"datasets": datasets, "attrs": attrs})
    module.File = file_cls
    return module


class Hdf5ReaderTest(unittest.TestCase):
    ATTRS = {
        "ShortName": b"VNP46A3",
        "HorizontalTileNumber": b"21",
        "VerticalTileNumber": b"05",
        "WestBoundingCoord": 30.0,
        "EastBoundingCoord": 40.0,
        "SouthBoundingCoord": 30.0,
        "NorthBoundingCoord": 40.0,
        "RangeBeginningDate": "2024-01-01",
    }
    NAME = "VNP46A3.A2024001.h21v05.002.2024031123456.h5"
    PREFIX = "HDFEOS/GRIDS/VNP_Grid_DNB/Data Fields/"

    def _datasets(self):
        return {
            self.PREFIX + "AllAngle_Composite_Snow_Free": _FakeDataset(
                [[100, 65535], [50, 10]],
                {"scale_factor": 0.1, "offset": 0.0, "_FillValue": 65535,
                 "units": b"nWatts/(cm^2 sr)"},
            ),
            self.PREFIX + "AllAngle_Composite_Snow_Free_Quality": _FakeDataset(
                [[0, 0], [1, 2]], {"_FillValue": 255}, dtype="uint8"
            ),
        }

    def test_read_tile_converts_and_masks(self):
        fake = _fake_h5py(self._datasets(), self.ATTRS)
        with mock.patch.dict(sys.modules, {"h5py": fake}):
            result = bm.read_hdf5_tile(self.NAME)
            meta, layer_meta = bm.read_hdf5_metadata(self.NAME)
        # 100*0.1 kept (QA0); fill -> None; QA1 and QA2 masked by default.
        self.assertEqual(result.grid.data, ((10.0, None), (None, None)))
        self.assertEqual(result.quality, ((0, 0), (1, 2)))
        self.assertEqual(result.grid.bbox, bm.BBox(30.0, 30.0, 40.0, 40.0))
        self.assertEqual(meta.product, "VNP46A3")
        self.assertEqual(layer_meta.scale_factor, 0.1)
        self.assertEqual(layer_meta.fill_value, 65535.0)
        self.assertEqual(layer_meta.warnings, ())

    def test_read_tile_bbox_window_and_keep_gapfilled(self):
        fake = _fake_h5py(self._datasets(), self.ATTRS)
        with mock.patch.dict(sys.modules, {"h5py": fake}):
            result = bm.read_hdf5_tile(
                self.NAME,
                bbox=bm.BBox(35.0, 30.0, 40.0, 35.0),  # SE quadrant
                keep_quality=(0, 2),
            )
        self.assertEqual(result.grid.data, ((1.0,),))
        self.assertEqual(result.grid.bbox, bm.BBox(35.0, 30.0, 40.0, 35.0))

    def test_missing_layer_lists_available(self):
        fake = _fake_h5py(self._datasets(), self.ATTRS)
        with mock.patch.dict(sys.modules, {"h5py": fake}):
            with self.assertRaises(KeyError):
                bm.read_hdf5_tile(self.NAME, layer="NearNadir_Composite_Snow_Free")

    def test_float_dtype_fallback_scale_and_fill(self):
        # First real Collection-2 granule: no scale_factor attribute.
        # Documented default (User Guide C2.0 App. C): float radiance
        # scale 1, offset 0, fill -999.9 -- applied with explicit
        # warning, never silently, and -999.9 must become missing.
        datasets = {
            self.PREFIX + "AllAngle_Composite_Snow_Free": _FakeDataset(
                [[1.5, -999.9, float("nan")]], {}, dtype="float32"
            ),
            self.PREFIX + "AllAngle_Composite_Snow_Free_Quality": _FakeDataset(
                [[0, 0, 0]], {}, dtype="uint8"
            ),
        }
        fake = _fake_h5py(datasets, self.ATTRS)
        with mock.patch.dict(sys.modules, {"h5py": fake}):
            result = bm.read_hdf5_tile(self.NAME)
        self.assertEqual(result.grid.data[0][0], 1.5)
        self.assertIsNone(result.grid.data[0][1])  # documented fill -999.9
        self.assertIsNone(result.grid.data[0][2])  # NaN still missing
        self.assertEqual(result.layer_metadata.scale_factor, 1.0)
        self.assertEqual(result.layer_metadata.fill_value, -999.9)
        warnings = " ".join(result.layer_metadata.warnings)
        self.assertIn("documented default", warnings)
        self.assertIn("Collection 2.0", warnings)
        self.assertNotIn("assuming", warnings)

    @unittest.skipIf(bm.available_backends()["h5py"], "h5py installed")
    def test_missing_h5py_error_is_clear(self):
        with self.assertRaises(ImportError):
            bm.read_hdf5_metadata(self.NAME)


class DocumentedDefaultsTest(unittest.TestCase):
    """Missing attributes resolve only via official-guide defaults."""

    def test_collection1_integer_radiance(self):
        meta = bm._layer_metadata(bm.DEFAULT_LAYER, {}, dtype="uint16")
        self.assertEqual((meta.scale_factor, meta.fill_value), (0.1, 65535.0))
        signed = bm._layer_metadata(bm.DEFAULT_LAYER, {}, dtype="int16")
        self.assertEqual((signed.scale_factor, signed.fill_value), (0.1, -1.0))

    def test_num_and_quality_defaults(self):
        num = bm._layer_metadata(bm.DEFAULT_LAYER + "_Num", {}, dtype="uint16")
        self.assertEqual((num.scale_factor, num.fill_value), (1.0, 65535.0))
        qa = bm._layer_metadata(bm.DEFAULT_LAYER + "_Quality", {}, dtype="uint8")
        self.assertEqual((qa.scale_factor, qa.fill_value), (1.0, 255.0))

    def test_undocumented_combination_still_assuming(self):
        meta = bm._layer_metadata("lat", {}, dtype="float32")
        self.assertTrue(any("assuming" in w for w in meta.warnings))
        no_dtype = bm._layer_metadata(bm.DEFAULT_LAYER, {}, dtype=None)
        self.assertTrue(any("assuming" in w for w in no_dtype.warnings))

    def test_file_attributes_win_over_documented(self):
        meta = bm._layer_metadata(
            bm.DEFAULT_LAYER,
            {"scale_factor": 0.5, "offset": 1.0, "_FillValue": -1.0},
            dtype="float32",
        )
        self.assertEqual(
            (meta.scale_factor, meta.offset, meta.fill_value), (0.5, 1.0, -1.0)
        )
        self.assertEqual(meta.warnings, ())


class RasterioReaderTest(unittest.TestCase):
    def test_read_with_fake_rasterio(self):
        window_cls = type(
            "Window", (), {"__init__": lambda s, c, r, w, h: setattr(s, "args", (c, r, w, h))}
        )
        transform = types.SimpleNamespace(a=5.0, b=0.0, c=30.0, d=0.0, e=-5.0, f=40.0)

        class FakeDataset:
            bounds = types.SimpleNamespace(left=30.0, bottom=30.0, right=40.0, top=40.0)
            height = width = 2
            scales = (0.1,)
            offsets = (0.0,)
            nodatavals = (65535,)
            dtypes = ("uint16",)
            units = ("nWatts/(cm^2 sr)",)
            descriptions = ("radiance",)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def window_transform(self, window):
                return transform

            def read(self, band, window=None):
                return _FakeArray([[100, 65535], [50, 10]])

            def tags(self):
                return {"ShortName": "VNP46A3"}

        rasterio = types.ModuleType("rasterio")
        rasterio.open = lambda path: FakeDataset()
        windows = types.ModuleType("rasterio.windows")
        windows.Window = window_cls
        rasterio.windows = windows
        with mock.patch.dict(
            sys.modules, {"rasterio": rasterio, "rasterio.windows": windows}
        ):
            result = bm.read_rasterio_tile("tile.tif")
        self.assertEqual(result.grid.data, ((10.0, None), (5.0, 1.0)))
        self.assertIsNone(result.quality)
        self.assertEqual(result.layer_metadata.fill_value, 65535.0)

    @unittest.skipIf(bm.available_backends()["rasterio"], "rasterio installed")
    def test_missing_rasterio_error_is_clear(self):
        with self.assertRaises(ImportError):
            bm.read_rasterio_tile("tile.tif")


class QualityEdgeTest(unittest.TestCase):
    """Corrupt QA / radiance inputs must fail closed, never fabricate good."""

    def test_nonintegral_quality_is_masked_not_truncated_to_good(self):
        data = ((1.0, 2.0, 3.0, 4.0, 5.0),)
        # 0.9 and -0.5 previously truncated to 0 ("good"); strings/bools too.
        quality = [[0.9, -0.5, "0", True, 0]]
        self.assertEqual(
            bm.apply_quality_mask(data, quality),
            ((None, None, None, None, 5.0),),
        )
        counts = bm.quality_counts([[0.9, 0, 255]])
        self.assertEqual(counts["missing"], 1)
        self.assertEqual(counts["by_value"]["0"]["count"], 1)

    def test_keep_values_must_be_ints(self):
        with self.assertRaises(ValueError):
            bm.apply_quality_mask(((1.0,),), [[0]], keep=(0.0,))
        with self.assertRaises(ValueError):
            bm.apply_quality_mask(((1.0,),), [[0]], keep=(False,))

    def test_convert_radiance_rejects_corrupt_params_and_strings(self):
        for kwargs in (
            {"scale_factor": math.nan},
            {"scale_factor": math.inf},
            {"offset": math.nan},
            {"valid_range": (10, 1)},
            {"valid_range": (0, math.inf)},
        ):
            with self.assertRaises(ValueError, msg=repr(kwargs)):
                bm.convert_radiance([[1.0]], **kwargs)
        with self.assertRaises(TypeError):
            bm.convert_radiance([["1.5"]])

    def test_grid_rejects_nan_inf_bool_string(self):
        for bad in (math.nan, math.inf, True, "3"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                grid([[bad]], 36.0, 33.0, 37.0, 34.0)
        # Negative retrieval noise remains representable.
        g = grid([[-0.2, 0.0]], 36.0, 33.0, 38.0, 34.0)
        self.assertEqual(bm.basic_stats(g).minimum, -0.2)

    def test_lit_threshold_strict_and_validated(self):
        g = grid([[5.0, 5.001]], 36.0, 33.0, 38.0, 34.0)
        # Strict > convention (methodology 3.2), matching
        # indicators.lit_area and pipeline lit_area_km2_gt_*.
        self.assertEqual(bm.basic_stats(g, lit_threshold=5.0).lit_pixels, 1)
        for bad in (math.nan, math.inf, -1.0, True):
            with self.assertRaises(ValueError, msg=repr(bad)):
                bm.basic_stats(g, lit_threshold=bad)



class TestAuditFixes(unittest.TestCase):
    def test_convert_radiance_overflow_becomes_missing(self):
        out = bm.convert_radiance([[1e308]], scale_factor=10.0)
        self.assertEqual(out, ((None,),))

    def test_unparsable_fill_attribute_warns(self):
        meta = bm._layer_metadata(
            bm.DEFAULT_LAYER, {"scale_factor": 0.1, "_FillValue": "oops"},
            dtype="uint16")
        self.assertIsNone(meta.fill_value)
        self.assertTrue(any("not a number" in w for w in meta.warnings))


if __name__ == "__main__":
    unittest.main()
