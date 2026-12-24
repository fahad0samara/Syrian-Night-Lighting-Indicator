"""Testable processing layer for NASA Black Marble monthly composites.

Scope
-----
This module deliberately contains *no* download, credential, or Earthdata
logic.  It turns already-downloaded VNP46A3 / VJ146A3 granules (or small
in-memory matrices in tests) into:

* parsed granule / layer metadata,
* radiance matrices in nW cm^-2 sr^-1 with fill and QA handling,
* a mosaic of adjacent tiles (Syria needs h21v05 + h22v05),
* a clip to a bounding box, and
* basic descriptive statistics.

Only the Python standard library is required.  ``h5py`` and ``rasterio``
are optional backends, imported lazily inside the reader functions, so the
core maths stays testable on tiny matrices without either package.

Important data caveats
----------------------
* Layer names, QA values, and scale/fill values below come from the
  Black Marble User Guides (Collection 1 v1.2, Sep 2022, Appendix C;
  Collection 2.0, Oct 2024, Appendix C) and the LAADS DAAC product
  pages.  Collection 2 changed DNB radiance storage from unsigned
  integers (scale 0.1, fill 65535) to float32 (scale 1, offset 0,
  fill -999.9).  The first real granule carries no ``scale_factor``
  attribute, so this module prefers file attributes and otherwise
  applies the *documented* default for the layer kind + dtype,
  recording an explicit warning naming the guide -- never a silent
  assumption.  Unknown layer/dtype combinations still warn as
  "assuming" and stay blocked by the pipeline first-file gate.
* ``SYRIA_BBOX`` is a rounded operational bounding box for clipping, not
  a country boundary.  Statistics over the bbox include non-Syrian pixels
  until a polygon mask is applied by a later stage.
* No Syrian radiance values are hard-coded anywhere in this module.
"""

from __future__ import annotations

import importlib.util
import math
import re
import statistics
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

__all__ = [
    "SYRIA_BBOX",
    "DEFAULT_LAYER",
    "EXPECTED_LAYERS",
    "EXPECTED_GLOBAL_ATTRS",
    "QA_MEANINGS",
    "BBox",
    "RasterGrid",
    "GranuleMetadata",
    "LayerMetadata",
    "TileReadResult",
    "BasicStats",
    "parse_granule_filename",
    "tile_bbox",
    "tiles_for_bbox",
    "companion_layers",
    "normalize_attr_value",
    "metadata_from_attrs",
    "convert_radiance",
    "apply_quality_mask",
    "quality_counts",
    "mosaic_tiles",
    "clip_to_bbox",
    "basic_stats",
    "available_backends",
    "read_hdf5_metadata",
    "read_hdf5_tile",
    "read_rasterio_tile",
    "process_grids",
]

# ---------------------------------------------------------------------------
# Constants: geography, products, expected layers
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BBox:
    """Geographic bounding box in degrees (west, south, east, north)."""

    west: float
    south: float
    east: float
    north: float

    def __post_init__(self) -> None:
        if not (-180.0 <= self.west < self.east <= 180.0):
            raise ValueError(f"invalid longitude range: {self.west}..{self.east}")
        if not (-90.0 <= self.south < self.north <= 90.0):
            raise ValueError(f"invalid latitude range: {self.south}..{self.north}")

    @property
    def width(self) -> float:
        return self.east - self.west

    @property
    def height(self) -> float:
        return self.north - self.south

    def intersects(self, other: "BBox") -> bool:
        return not (
            other.east <= self.west
            or other.west >= self.east
            or other.north <= self.south
            or other.south >= self.north
        )


#: Rounded operational bbox around Syria for clipping only.  Verify against
#: an authoritative boundary before production use; this is NOT a mask.
SYRIA_BBOX = BBox(west=35.7, south=32.3, east=42.4, north=37.3)

PRODUCTS = ("VNP46A3", "VJ146A3")

#: Main monthly layer (docs/methodology.md 2.3 decision gate, applied
#: 2026-12-23): AllAngle_Composite_Snow_Free.  The NearNadir QA-0
#: coverage gate failed structurally (45.18% national coverage in
#: 2026-10 while 99.675% of the area was observed at QA 0+1), so
#: NearNadir_Composite_Snow_Free is the sensitivity layer -- a separate
#: series, never mixed into the main one.  This reader-level default
#: matches pipeline.MAIN_LAYER / pipeline.DEFAULT_LAYER and
#: validate_outputs.MAIN_LAYER; keep all three in sync.
DEFAULT_LAYER = "AllAngle_Composite_Snow_Free"

_ANGLE_GROUPS = ("AllAngle", "NearNadir", "OffNadir")
_SNOW_STATES = ("Snow_Covered", "Snow_Free")
_LAYER_SUFFIXES = ("", "_Num", "_Quality", "_Std")

#: The 28 science data sets expected in a VNP46A3/VJ146A3 granule:
#: 3 angle groups x 2 snow states x (radiance, Num, Quality, Std) = 24,
#: plus DNB_Platform, Land_Water_Mask, lat, lon.  Names must be verified
#: against the first real file (case of lat/lon included).
EXPECTED_LAYERS: tuple[str, ...] = tuple(
    f"{angle}_Composite_{snow}{suffix}"
    for angle in _ANGLE_GROUPS
    for snow in _SNOW_STATES
    for suffix in _LAYER_SUFFIXES
) + ("DNB_Platform", "Land_Water_Mask", "lat", "lon")

RADIANCE_LAYERS = frozenset(
    f"{a}_Composite_{s}" for a in _ANGLE_GROUPS for s in _SNOW_STATES
)

#: Global attributes expected on a granule (User Guide Appendix C).
#: Presence/spelling must be verified on the first real file.
EXPECTED_GLOBAL_ATTRS: tuple[str, ...] = (
    "ShortName",
    "LongName",
    "LocalGranuleID",
    "HorizontalTileNumber",
    "VerticalTileNumber",
    "WestBoundingCoord",
    "EastBoundingCoord",
    "NorthBoundingCoord",
    "SouthBoundingCoord",
    "RangeBeginningDate",
    "RangeEndingDate",
    "PlatformShortName",
    "SensorShortname",
    "VersionID",
    "identifier_product_doi",
)

#: Monthly/annual composite QA values (User Guide Table 10).
QA_MEANINGS = {
    0: "good quality (composite uses > 3 observations)",
    1: "poor quality (composite uses <= 3 observations)",
    2: "gap-filled from historical data",
    255: "fill value",
}

#: 15 arc-second grid spacing in degrees (nominal ~500 m).
NOMINAL_PIXEL_DEGREES = 15.0 / 3600.0

_FILENAME_RE = re.compile(
    r"^(?P<product>VNP46A3|VJ146A3)"
    r"\.A(?P<year>\d{4})(?P<doy>\d{3})"
    r"\.h(?P<h>\d{2})v(?P<v>\d{2})"
    r"\.(?P<collection>\d{3})"
    r"\.(?P<production>\d{13})"
    r"\.h5$"
)

Matrix = tuple[tuple[Optional[float], ...], ...]
QualityMatrix = tuple[tuple[Optional[int], ...], ...]


def companion_layers(radiance_layer: str) -> dict[str, str]:
    """Return the Num/Quality/Std companion layer names for a radiance layer."""
    if radiance_layer not in RADIANCE_LAYERS:
        raise ValueError(
            f"{radiance_layer!r} is not a known monthly radiance layer; "
            f"expected one of {sorted(RADIANCE_LAYERS)}"
        )
    return {
        "num": f"{radiance_layer}_Num",
        "quality": f"{radiance_layer}_Quality",
        "std": f"{radiance_layer}_Std",
    }


# ---------------------------------------------------------------------------
# Granule filename / tile geometry
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GranuleName:
    product: str
    acquisition_date: date
    tile_h: int
    tile_v: int
    collection: str
    production_stamp: str
    filename: str


def parse_granule_filename(name: str | Path) -> GranuleName:
    """Parse e.g. ``VNP46A3.A2024001.h21v05.002.2024031123456.h5``.

    Raises ValueError for anything that is not a monthly Black Marble
    granule name, including impossible day-of-year values.
    """
    filename = Path(name).name
    match = _FILENAME_RE.match(filename)
    if not match:
        raise ValueError(f"not a VNP46A3/VJ146A3 granule filename: {filename!r}")
    year, doy = int(match["year"]), int(match["doy"])
    acquired = date(year, 1, 1) + timedelta(days=doy - 1)
    if acquired.year != year:  # e.g. day 366 in a non-leap year
        raise ValueError(f"invalid day-of-year {doy} for year {year}")
    return GranuleName(
        product=match["product"],
        acquisition_date=acquired,
        tile_h=int(match["h"]),
        tile_v=int(match["v"]),
        collection=match["collection"],
        production_stamp=match["production"],
        filename=filename,
    )


def tile_bbox(tile_h: int, tile_v: int) -> BBox:
    """BBox of a 10x10 degree VIIRS sinusoidal-style lat/lon tile.

    h runs 0..35 west-to-east from -180, v runs 0..17 north-to-south
    from +90.  Syria intersects h21v05 (30-40E) and h22v05 (40-50E),
    both 30-40N.
    """
    if not 0 <= tile_h <= 35:
        raise ValueError(f"tile_h out of range 0..35: {tile_h}")
    if not 0 <= tile_v <= 17:
        raise ValueError(f"tile_v out of range 0..17: {tile_v}")
    west = -180.0 + 10.0 * tile_h
    north = 90.0 - 10.0 * tile_v
    return BBox(west=west, south=north - 10.0, east=west + 10.0, north=north)


def tiles_for_bbox(bbox: BBox) -> list[tuple[int, int]]:
    """All (h, v) tiles intersecting ``bbox``, west-to-east, north-to-south."""
    tiles: list[tuple[int, int]] = []
    for v in range(18):
        for h in range(36):
            if tile_bbox(h, v).intersects(bbox):
                tiles.append((h, v))
    return tiles


# ---------------------------------------------------------------------------
# Raster grid container
# ---------------------------------------------------------------------------


def _validate_matrix(
    rows: Sequence[Sequence[Any]], *, what: str = "matrix"
) -> tuple[int, int]:
    if not rows:
        raise ValueError(f"{what} must have at least one row")
    width = len(rows[0])
    if width == 0:
        raise ValueError(f"{what} must have at least one column")
    for row in rows:
        if len(row) != width:
            raise ValueError(f"{what} is not rectangular")
    return len(rows), width


@dataclass(frozen=True)
class RasterGrid:
    """A north-up lat/lon matrix; ``None`` marks nodata/fill/QA-masked.

    Row 0 is the northernmost row.  Pixel size is derived from the bbox,
    so a clipped grid keeps its snapped-to-pixel-edge bbox.
    """

    data: Matrix
    bbox: BBox
    layer: str = DEFAULT_LAYER

    def __post_init__(self) -> None:
        _validate_matrix(self.data, what="grid data")
        for row in self.data:
            for value in row:
                if value is None:
                    continue
                # Negative radiance is kept (retrieval noise, see
                # convert_radiance), but NaN/inf/bool/string must never
                # enter a grid: they poison every downstream statistic
                # silently instead of surfacing as nodata.
                if (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(float(value))
                ):
                    raise ValueError(
                        f"grid values must be finite numbers or None, got {value!r}"
                    )

    @property
    def rows(self) -> int:
        return len(self.data)

    @property
    def cols(self) -> int:
        return len(self.data[0])

    @property
    def dx(self) -> float:
        """Pixel width in degrees longitude."""
        return self.bbox.width / self.cols

    @property
    def dy(self) -> float:
        """Pixel height in degrees latitude."""
        return self.bbox.height / self.rows

    def valid_values(self) -> list[float]:
        return [v for row in self.data for v in row if v is not None]


# ---------------------------------------------------------------------------
# Metadata
# ---------------------------------------------------------------------------


def normalize_attr_value(value: Any) -> Any:
    """Convert HDF5 attribute values to plain Python types.

    Handles bytes, numpy-like scalars/arrays (via ``item``/``tolist``)
    without importing numpy, and nested sequences.
    """
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", errors="replace").strip("\x00").strip()
    if hasattr(value, "tolist") and not isinstance(value, (str, Mapping)):
        return normalize_attr_value(value.tolist())
    if hasattr(value, "item") and not isinstance(value, (str, int, float, bool)):
        try:
            return normalize_attr_value(value.item())
        except (ValueError, TypeError):
            pass
    if isinstance(value, (list, tuple)):
        return [normalize_attr_value(v) for v in value]
    return value


def _normalize_attrs(attrs: Mapping[str, Any]) -> dict[str, Any]:
    return {str(k): normalize_attr_value(v) for k, v in attrs.items()}


def _as_int(value: Any) -> Optional[int]:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _as_float(value: Any) -> Optional[float]:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class GranuleMetadata:
    product: Optional[str]
    tile_h: Optional[int]
    tile_v: Optional[int]
    bbox: Optional[BBox]
    acquisition_date: Optional[date]
    collection: Optional[str]
    filename: Optional[str]
    attrs: Mapping[str, Any] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class LayerMetadata:
    name: str
    path: Optional[str]
    dtype: Optional[str]
    shape: Optional[tuple[int, ...]]
    scale_factor: float
    offset: float
    fill_value: Optional[float]
    units: Optional[str]
    long_name: Optional[str]
    attrs: Mapping[str, Any] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()


def metadata_from_attrs(
    attrs: Mapping[str, Any], filename: Optional[str | Path] = None
) -> GranuleMetadata:
    """Build granule metadata from global attributes (+ filename fallback).

    Attribute values win over filename values; disagreements and missing
    expected attributes are recorded as warnings instead of failing, so a
    first real file can be inspected rather than rejected blind.
    """
    clean = _normalize_attrs(attrs)
    warnings: list[str] = []

    parsed: Optional[GranuleName] = None
    if filename is not None:
        try:
            parsed = parse_granule_filename(filename)
        except ValueError:
            warnings.append(f"unrecognised granule filename: {Path(filename).name!r}")

    product = clean.get("ShortName") or (parsed.product if parsed else None)
    if product is not None and product not in PRODUCTS:
        warnings.append(f"unexpected ShortName {product!r}; expected {PRODUCTS}")

    tile_h = _as_int(clean.get("HorizontalTileNumber"))
    tile_v = _as_int(clean.get("VerticalTileNumber"))
    if tile_h is None and parsed:
        tile_h = parsed.tile_h
    if tile_v is None and parsed:
        tile_v = parsed.tile_v
    if parsed and (tile_h, tile_v) != (parsed.tile_h, parsed.tile_v):
        warnings.append(
            f"tile attrs h{tile_h}v{tile_v} disagree with filename "
            f"h{parsed.tile_h:02d}v{parsed.tile_v:02d}"
        )

    bbox: Optional[BBox] = None
    west = _as_float(clean.get("WestBoundingCoord"))
    east = _as_float(clean.get("EastBoundingCoord"))
    south = _as_float(clean.get("SouthBoundingCoord"))
    north = _as_float(clean.get("NorthBoundingCoord"))
    if None not in (west, east, south, north):
        try:
            bbox = BBox(west=west, south=south, east=east, north=north)  # type: ignore[arg-type]
        except ValueError:
            warnings.append("bounding-coordinate attributes are inconsistent")
    if bbox is None and tile_h is not None and tile_v is not None:
        try:
            bbox = tile_bbox(tile_h, tile_v)
        except ValueError:
            warnings.append(f"tile numbers out of range: h{tile_h}v{tile_v}")

    acquired: Optional[date] = None
    raw_begin = clean.get("RangeBeginningDate")
    if isinstance(raw_begin, str) and len(raw_begin) >= 10:
        try:
            acquired = date.fromisoformat(raw_begin[:10])
        except ValueError:
            warnings.append(f"unparsable RangeBeginningDate: {raw_begin!r}")
    if acquired is None and parsed:
        acquired = parsed.acquisition_date

    collection = clean.get("VersionID") or (parsed.collection if parsed else None)
    missing = [a for a in EXPECTED_GLOBAL_ATTRS if a not in clean]
    if missing:
        warnings.append(f"missing expected global attributes: {', '.join(missing)}")

    return GranuleMetadata(
        product=str(product) if product is not None else None,
        tile_h=tile_h,
        tile_v=tile_v,
        bbox=bbox,
        acquisition_date=acquired,
        collection=str(collection) if collection is not None else None,
        filename=Path(filename).name if filename is not None else None,
        attrs=clean,
        warnings=tuple(warnings),
    )


def _documented_defaults(
    name: str, dtype: Optional[str]
) -> Optional[tuple[float, float, float, str]]:
    """Documented (scale, offset, fill, citation) for a layer + dtype.

    Sources: Black Marble User Guide Collection 2.0 (Oct 2024)
    Appendix C -- radiance/Std float32, _FillValue=-999.9, scale=1,
    offset=0; _Num ushort fill 65535 scale 1; _Quality/DNB_Platform/
    Land_Water_Mask ubyte fill 255 scale 1.  Collection 1 (v1.2,
    Sep 2022, Appendix C) -- radiance/Std/Num stored as short with
    _FillValue=-1 (the signed view of 65535) and radiance scale 0.1;
    Quality/Platform/Mask byte fill 255.  Returns None when the
    layer/dtype pair is not documented, so callers must not guess.
    """
    if not dtype:
        return None
    d = dtype.lower()
    is_float = "float" in d or d.startswith("f")
    is_signed = d.startswith("int") or d in ("short", "byte", "long")
    is_unsigned = d.startswith("uint") or d in ("ushort", "ubyte")
    c2 = "Black Marble User Guide Collection 2.0 (Oct 2024), Appendix C"
    c1 = "Black Marble User Guide v1.2 (Sep 2022), Appendix C"
    if name in RADIANCE_LAYERS or name.endswith("_Std"):
        if is_float:
            return (1.0, 0.0, -999.9, c2)
        if is_unsigned:
            return (0.1, 0.0, 65535.0, c1)
        if is_signed:
            return (0.1, 0.0, -1.0, c1)
        return None
    if name.endswith("_Num"):
        if is_unsigned:
            return (1.0, 0.0, 65535.0, c2)
        if is_signed:
            return (1.0, 0.0, -1.0, c1)
        return None
    if name.endswith("_Quality") or name in ("DNB_Platform", "Land_Water_Mask"):
        if is_unsigned:
            return (1.0, 0.0, 255.0, c2)
        if is_signed:
            return (1.0, 0.0, -1.0, c1)
        return None
    return None


def _layer_metadata(
    name: str,
    attrs: Mapping[str, Any],
    *,
    path: Optional[str] = None,
    dtype: Optional[str] = None,
    shape: Optional[tuple[int, ...]] = None,
) -> LayerMetadata:
    """Layer metadata: file attributes first, documented defaults second.

    A missing attribute is never filled silently: when the layer kind
    and dtype match the official guide, the documented default is
    applied with a warning citing it (the first real Collection-2
    granule has no ``scale_factor`` attribute; its float radiance is
    documented scale 1 / offset 0 / fill -999.9).  Undocumented
    combinations warn as "assuming" so the pipeline gate blocks them.
    """
    clean = _normalize_attrs(attrs)
    warnings: list[str] = []
    documented = _documented_defaults(name, dtype)

    scale = _as_float(clean.get("scale_factor"))
    if scale is None:
        if documented is not None:
            scale = documented[0]
            warnings.append(
                f"{name}: no scale_factor attribute in file; using "
                f"documented default {scale} for dtype {dtype} "
                f"({documented[3]})"
            )
        else:
            is_float_dtype = bool(dtype) and ("float" in dtype or dtype.startswith("f"))
            is_radiance_like = name in RADIANCE_LAYERS or name.endswith("_Std")
            scale = 1.0 if (is_float_dtype or not is_radiance_like) else 0.1
            warnings.append(
                f"{name}: no scale_factor attribute; assuming {scale} "
                "(undocumented layer/dtype; verify against real file)"
            )

    offset = _as_float(clean.get("offset", clean.get("add_offset")))
    if offset is None:
        offset = documented[1] if documented is not None else 0.0
        if documented is not None:
            warnings.append(
                f"{name}: no offset/add_offset attribute in file; using "
                f"documented default {offset} ({documented[3]})"
            )
        else:
            warnings.append(f"{name}: no offset/add_offset attribute; assuming 0.0")

    fill_raw = clean.get("_FillValue", clean.get("FillValue"))
    fill = _as_float(fill_raw)
    if fill_raw is not None and fill is None:
        warnings.append(
            f"{name}: _FillValue attribute {fill_raw!r} is not a number; "
            "treating fill as unknown (verify against first real file)"
        )
    if fill_raw is None:
        if documented is not None:
            fill = documented[2]
            warnings.append(
                f"{name}: no _FillValue attribute in file; using "
                f"documented default {fill} for dtype {dtype} "
                f"({documented[3]})"
            )
        else:
            is_float_dtype = bool(dtype) and ("float" in dtype or dtype.startswith("f"))
            if is_float_dtype:
                fill = float("nan")
            elif name.endswith(("_Quality",)) or name in ("DNB_Platform", "Land_Water_Mask"):
                fill = 255.0
            else:
                fill = 65535.0
            warnings.append(
                f"{name}: no _FillValue attribute; assuming {fill} "
                "(undocumented layer/dtype; verify against real file)"
            )

    units = clean.get("units")
    long_name = clean.get("long_name")
    return LayerMetadata(
        name=name,
        path=path,
        dtype=dtype,
        shape=shape,
        scale_factor=scale,
        offset=offset,
        fill_value=fill,
        units=str(units) if units is not None else None,
        long_name=str(long_name) if long_name is not None else None,
        attrs=clean,
        warnings=tuple(warnings),
    )


# ---------------------------------------------------------------------------
# Radiance conversion + QA
# ---------------------------------------------------------------------------


def convert_radiance(
    raw: Sequence[Sequence[Any]],
    *,
    scale_factor: float = 1.0,
    offset: float = 0.0,
    fill_values: Iterable[Optional[float]] = (),
    valid_range: Optional[tuple[float, float]] = None,
    clip_negative: bool = False,
) -> Matrix:
    """Convert raw stored values to radiance ``raw * scale + offset``.

    Fill values (checked on the *raw* value, before scaling), ``None``,
    NaN and infinities become ``None``.  ``valid_range`` is also checked
    on raw values when given -- note Collection-1 attributes may encode
    the uint16 upper bound as a signed -2, so do not pass attribute
    valid_range blindly.  Negative results are kept by default (they can
    be real retrieval noise); set ``clip_negative`` to floor them at 0.
    """
    _validate_matrix(raw, what="raw matrix")
    for name, param in (("scale_factor", scale_factor), ("offset", offset)):
        if (
            isinstance(param, bool)
            or not isinstance(param, (int, float))
            or not math.isfinite(float(param))
        ):
            raise ValueError(f"{name} must be finite, got {param!r}")
    if valid_range is not None:
        lo, hi = valid_range
        if not (math.isfinite(float(lo)) and math.isfinite(float(hi))) or lo > hi:
            raise ValueError(f"valid_range must be finite and ordered, got {valid_range!r}")
    fills = [f for f in fill_values if f is not None]
    out: list[tuple[Optional[float], ...]] = []
    for row in raw:
        converted: list[Optional[float]] = []
        for value in row:
            if value is None or isinstance(value, bool):
                converted.append(None)
                continue
            if not isinstance(value, (int, float)):
                # A string like "1.5" in a raster matrix is a caller bug;
                # float() would silently accept it.
                raise TypeError(
                    f"raw radiance values must be numbers or None, got {type(value).__name__}"
                )
            number = float(value)
            if not math.isfinite(number):
                converted.append(None)
                continue
            if any(number == f for f in fills):
                converted.append(None)
                continue
            if valid_range is not None and not (valid_range[0] <= number <= valid_range[1]):
                converted.append(None)
                continue
            radiance = number * scale_factor + offset
            if not math.isfinite(radiance):
                # Finite raw x finite scale can still overflow to inf;
                # an infinite radiance must never reach an aggregate.
                converted.append(None)
                continue
            if clip_negative and radiance < 0.0:
                radiance = 0.0
            converted.append(radiance)
        out.append(tuple(converted))
    return tuple(out)


def _validate_quality(quality: Sequence[Sequence[Any]]) -> QualityMatrix:
    _validate_matrix(quality, what="quality matrix")
    out: list[tuple[Optional[int], ...]] = []
    for row in quality:
        clean_row: list[Optional[int]] = []
        for value in row:
            if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
                clean_row.append(None)
                continue
            number = float(value)
            # Only integral QA values are recognised.  Truncating 0.9 -> 0
            # would fabricate "good quality"; -0.5 -> 0 likewise.  A
            # non-integral flag is unknown/missing and must be masked.
            clean_row.append(
                int(number) if math.isfinite(number) and number == int(number) else None
            )
        out.append(tuple(clean_row))
    return tuple(out)


def apply_quality_mask(
    data: Matrix,
    quality: Sequence[Sequence[Any]],
    *,
    keep: Iterable[int] = (0,),
) -> Matrix:
    """Mask pixels whose QA value is not in ``keep`` (default: good only).

    QA 255 (fill) and missing QA are always masked, even if listed in
    ``keep``.  The headline series keeps ``(0,)`` only.  ``keep=(0, 1)``
    is the declared poor-quality sensitivity.  Gap-filled pixels (2) are
    historical fill, not an observation of the month: methodology 2.4
    excludes them from every published indicator, so ``keep`` containing
    2 is for internal diagnostics only and must never feed a published
    series.
    """
    rows, cols = _validate_matrix(data, what="data matrix")
    clean_q = _validate_quality(quality)
    if (len(clean_q), len(clean_q[0])) != (rows, cols):
        raise ValueError("quality matrix shape does not match data matrix")
    keep_set = set()
    for k in keep:
        if isinstance(k, bool) or not isinstance(k, int):
            raise ValueError(f"keep values must be ints, got {k!r}")
        keep_set.add(k)
    keep_set.discard(255)
    return tuple(
        tuple(
            value if (q is not None and q in keep_set) else None
            for value, q in zip(data_row, q_row)
        )
        for data_row, q_row in zip(data, clean_q)
    )


def quality_counts(quality: Sequence[Sequence[Any]]) -> dict[str, Any]:
    """Count QA values, with known meanings and an explicit unknown bucket."""
    clean_q = _validate_quality(quality)
    counts: dict[int, int] = {}
    missing = 0
    for row in clean_q:
        for value in row:
            if value is None:
                missing += 1
            else:
                counts[value] = counts.get(value, 0) + 1
    total = sum(counts.values()) + missing
    return {
        "total_pixels": total,
        "missing": missing,
        "by_value": {
            str(v): {
                "count": c,
                "share": (c / total if total else 0.0),
                "meaning": QA_MEANINGS.get(v, "unknown QA value -- verify"),
            }
            for v, c in sorted(counts.items())
        },
    }


# ---------------------------------------------------------------------------
# Mosaic + clip
# ---------------------------------------------------------------------------


def mosaic_tiles(
    grids: Sequence[RasterGrid], *, overlap: str = "first"
) -> RasterGrid:
    """Mosaic same-resolution, grid-aligned tiles into their union bbox.

    Adjacent Black Marble tiles do not overlap, so ``overlap`` only
    matters for safety: ``"first"`` keeps the first non-nodata value,
    ``"mean"`` averages overlapping valid values, ``"error"`` raises if
    two valid values land on one pixel.  All grids must share pixel size
    and align to a common grid; misaligned input raises instead of being
    silently resampled.
    """
    if not grids:
        raise ValueError("mosaic_tiles needs at least one grid")
    if overlap not in ("first", "mean", "error"):
        raise ValueError(f"unknown overlap policy: {overlap!r}")
    layer = grids[0].layer
    if any(g.layer != layer for g in grids):
        raise ValueError("cannot mosaic grids of different layers")

    dx, dy = grids[0].dx, grids[0].dy
    for grid in grids[1:]:
        if not (math.isclose(grid.dx, dx, rel_tol=1e-9)
                and math.isclose(grid.dy, dy, rel_tol=1e-9)):
            raise ValueError("grids have different pixel sizes; resampling is not supported")

    west = min(g.bbox.west for g in grids)
    east = max(g.bbox.east for g in grids)
    south = min(g.bbox.south for g in grids)
    north = max(g.bbox.north for g in grids)
    cols = round((east - west) / dx)
    rows = round((north - south) / dy)
    if cols <= 0 or rows <= 0:
        raise ValueError("degenerate mosaic extent")

    sums: list[list[float]] = [[0.0] * cols for _ in range(rows)]
    counts: list[list[int]] = [[0] * cols for _ in range(rows)]
    for grid in grids:
        col0 = round((grid.bbox.west - west) / dx)
        row0 = round((north - grid.bbox.north) / dy)
        if not (
            math.isclose(west + col0 * dx, grid.bbox.west, abs_tol=1e-9)
            and math.isclose(north - row0 * dy, grid.bbox.north, abs_tol=1e-9)
        ):
            raise ValueError("grid is not aligned to the mosaic grid")
        for r, row in enumerate(grid.data):
            for c, value in enumerate(row):
                if value is None:
                    continue
                tr, tc = row0 + r, col0 + c
                if counts[tr][tc] and overlap == "error":
                    raise ValueError(f"overlapping valid pixels at row {tr}, col {tc}")
                if counts[tr][tc] and overlap == "first":
                    continue
                sums[tr][tc] += value
                counts[tr][tc] += 1

    data: Matrix = tuple(
        tuple(
            (sums[r][c] / counts[r][c]) if counts[r][c] else None
            for c in range(cols)
        )
        for r in range(rows)
    )
    return RasterGrid(data=data, bbox=BBox(west, south, east, north), layer=layer)


def clip_to_bbox(grid: RasterGrid, bbox: BBox = SYRIA_BBOX) -> RasterGrid:
    """Clip to pixels intersecting ``bbox``.

    The result bbox is snapped *outward* to pixel edges (documented in the
    returned grid), because partial pixels are kept whole.  Raises if the
    bbox does not intersect the grid at all.
    """
    if not grid.bbox.intersects(bbox):
        raise ValueError(f"bbox {bbox} does not intersect grid {grid.bbox}")
    col0 = max(0, math.floor((bbox.west - grid.bbox.west) / grid.dx))
    col1 = min(grid.cols, math.ceil((bbox.east - grid.bbox.west) / grid.dx))
    row0 = max(0, math.floor((grid.bbox.north - bbox.north) / grid.dy))
    row1 = min(grid.rows, math.ceil((grid.bbox.north - bbox.south) / grid.dy))
    if col1 <= col0 or row1 <= row0:
        raise ValueError("clip window is empty")
    snapped = BBox(
        west=grid.bbox.west + col0 * grid.dx,
        south=grid.bbox.north - row1 * grid.dy,
        east=grid.bbox.west + col1 * grid.dx,
        north=grid.bbox.north - row0 * grid.dy,
    )
    data = tuple(tuple(row[col0:col1]) for row in grid.data[row0:row1])
    return RasterGrid(data=data, bbox=snapped, layer=grid.layer)


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BasicStats:
    total_pixels: int
    valid_pixels: int
    nodata_pixels: int
    coverage_share: float
    minimum: Optional[float]
    maximum: Optional[float]
    mean: Optional[float]
    median: Optional[float]
    stdev: Optional[float]  # population stdev of valid pixels
    total_radiance_sum: Optional[float]  # sum of pixel radiances, NOT area-weighted
    p90: Optional[float]
    p95: Optional[float]
    p99: Optional[float]
    latitude_weighted_mean: Optional[float]  # cos(lat) pixel-area proxy
    lit_pixels: Optional[int] = None
    lit_share_of_valid: Optional[float] = None
    lit_threshold: Optional[float] = None

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def _percentile(sorted_values: Sequence[float], q: float) -> float:
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = q * (len(sorted_values) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return sorted_values[int(rank)]
    frac = rank - low
    return sorted_values[low] * (1 - frac) + sorted_values[high] * frac


def basic_stats(
    grid: RasterGrid, *, lit_threshold: Optional[float] = None
) -> BasicStats:
    """Descriptive statistics over valid (non-nodata) pixels.

    ``total_radiance_sum`` is a plain sum of pixel radiances; it is not
    an area-integrated light output.  ``latitude_weighted_mean`` weights
    rows by cos(pixel-centre latitude) as a first-order pixel-area
    correction for the lat/lon grid.  A lit-pixel share is only computed
    when the caller supplies ``lit_threshold`` -- no threshold is assumed.
    A pixel counts as lit at ``radiance > lit_threshold`` (strict),
    matching ``indicators.lit_area``, the pipeline's
    ``lit_area_km2_gt_*`` fields and docs/methodology.md 3.2 -- one
    convention project-wide.
    """
    if lit_threshold is not None and (
        isinstance(lit_threshold, bool)
        or not isinstance(lit_threshold, (int, float))
        or not math.isfinite(float(lit_threshold))
        or float(lit_threshold) < 0
    ):
        raise ValueError(
            f"lit_threshold must be finite and >= 0 or None, got {lit_threshold!r}"
        )
    values = grid.valid_values()
    total = grid.rows * grid.cols
    if not values:
        return BasicStats(
            total_pixels=total,
            valid_pixels=0,
            nodata_pixels=total,
            coverage_share=0.0,
            minimum=None,
            maximum=None,
            mean=None,
            median=None,
            stdev=None,
            total_radiance_sum=None,
            p90=None,
            p95=None,
            p99=None,
            latitude_weighted_mean=None,
            lit_pixels=0 if lit_threshold is not None else None,
            lit_share_of_valid=None,
            lit_threshold=lit_threshold,
        )

    ordered = sorted(values)
    weighted_sum = 0.0
    weight_total = 0.0
    for r, row in enumerate(grid.data):
        centre_lat = grid.bbox.north - (r + 0.5) * grid.dy
        weight = math.cos(math.radians(centre_lat))
        for value in row:
            if value is not None:
                weighted_sum += value * weight
                weight_total += weight

    lit = (
        sum(1 for v in values if v > lit_threshold)
        if lit_threshold is not None
        else None
    )
    return BasicStats(
        total_pixels=total,
        valid_pixels=len(values),
        nodata_pixels=total - len(values),
        coverage_share=len(values) / total,
        minimum=ordered[0],
        maximum=ordered[-1],
        mean=statistics.fmean(values),
        median=statistics.median(values),
        stdev=statistics.pstdev(values) if len(values) > 1 else 0.0,
        total_radiance_sum=math.fsum(values),
        p90=_percentile(ordered, 0.90),
        p95=_percentile(ordered, 0.95),
        p99=_percentile(ordered, 0.99),
        latitude_weighted_mean=(
            weighted_sum / weight_total if weight_total else None
        ),
        lit_pixels=lit,
        lit_share_of_valid=(lit / len(values) if lit is not None else None),
        lit_threshold=lit_threshold,
    )


def process_grids(
    grids: Sequence[RasterGrid],
    *,
    bbox: BBox = SYRIA_BBOX,
    overlap: str = "first",
    lit_threshold: Optional[float] = None,
) -> tuple[RasterGrid, BasicStats]:
    """Mosaic -> clip -> stats, the standard monthly pipeline step."""
    clipped = clip_to_bbox(mosaic_tiles(grids, overlap=overlap), bbox)
    return clipped, basic_stats(clipped, lit_threshold=lit_threshold)


# ---------------------------------------------------------------------------
# Optional backends: h5py (native HDF-EOS5) and rasterio (GeoTIFF etc.)
# ---------------------------------------------------------------------------


def available_backends() -> dict[str, bool]:
    return {
        "h5py": importlib.util.find_spec("h5py") is not None,
        "rasterio": importlib.util.find_spec("rasterio") is not None,
    }


@dataclass(frozen=True)
class TileReadResult:
    grid: RasterGrid
    quality: Optional[QualityMatrix]
    metadata: GranuleMetadata
    layer_metadata: LayerMetadata


def _import_h5py() -> Any:
    try:
        import h5py  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ImportError(
            "h5py is not installed; it is required only to read real "
            "HDF-EOS5 granules (pip install h5py). Core processing works "
            "without it."
        ) from exc
    return h5py


def _find_hdf5_dataset(handle: Any, layer: str) -> tuple[str, Any]:
    """Locate a dataset by full path or unique basename.

    Expected (to verify on first real file) location:
    ``HDFEOS/GRIDS/VNP_Grid_DNB/Data Fields/<layer>``.  Searching by
    basename keeps the reader working if the grid group name differs
    between VNP46A3 and VJ146A3, while ambiguity raises loudly.
    """
    if "/" in layer:
        return layer, handle[layer]
    matches: list[str] = []

    def visitor(name: str, obj: Any) -> None:
        if name.rsplit("/", 1)[-1] == layer and hasattr(obj, "shape"):
            matches.append(name)

    handle.visititems(visitor)
    if not matches:
        available: list[str] = []
        handle.visititems(
            lambda n, o: available.append(n.rsplit("/", 1)[-1])
            if hasattr(o, "shape")
            else None
        )
        raise KeyError(
            f"layer {layer!r} not found in granule; "
            f"available datasets: {sorted(set(available))}"
        )
    # Prefer the documented Data Fields location if several match.
    matches.sort(key=lambda p: ("Data Fields" not in p and "Data_Fields" not in p, p))
    if len(matches) > 1 and "Data Fields" not in matches[0] and "Data_Fields" not in matches[0]:
        raise KeyError(f"layer {layer!r} is ambiguous in granule: {matches}")
    return matches[0], handle[matches[0]]


def _window_indices(
    tile: BBox, shape: tuple[int, int], bbox: Optional[BBox]
) -> tuple[int, int, int, int, BBox]:
    """(row0, row1, col0, col1, snapped bbox) for reading ``bbox`` of a tile."""
    rows, cols = shape
    if bbox is None:
        return 0, rows, 0, cols, tile
    if not tile.intersects(bbox):
        raise ValueError(f"bbox {bbox} does not intersect tile {tile}")
    dx, dy = tile.width / cols, tile.height / rows
    col0 = max(0, math.floor((bbox.west - tile.west) / dx))
    col1 = min(cols, math.ceil((bbox.east - tile.west) / dx))
    row0 = max(0, math.floor((tile.north - bbox.north) / dy))
    row1 = min(rows, math.ceil((tile.north - bbox.south) / dy))
    snapped = BBox(
        west=tile.west + col0 * dx,
        south=tile.north - row1 * dy,
        east=tile.west + col1 * dx,
        north=tile.north - row0 * dy,
    )
    return row0, row1, col0, col1, snapped


def _slice_to_lists(dataset: Any, row0: int, row1: int, col0: int, col1: int) -> list:
    chunk = dataset[row0:row1, col0:col1]
    return chunk.tolist() if hasattr(chunk, "tolist") else [list(r) for r in chunk]


def read_hdf5_metadata(
    path: str | Path, layer: Optional[str] = DEFAULT_LAYER
) -> tuple[GranuleMetadata, Optional[LayerMetadata]]:
    """Read global + layer metadata from a granule without loading pixels."""
    h5py = _import_h5py()
    with h5py.File(path, "r") as handle:
        metadata = metadata_from_attrs(dict(handle.attrs), filename=path)
        layer_meta: Optional[LayerMetadata] = None
        if layer is not None:
            ds_path, dataset = _find_hdf5_dataset(handle, layer)
            layer_meta = _layer_metadata(
                layer.rsplit("/", 1)[-1],
                dict(dataset.attrs),
                path=ds_path,
                dtype=str(getattr(dataset, "dtype", "")) or None,
                shape=tuple(dataset.shape),
            )
    return metadata, layer_meta


def read_hdf5_tile(
    path: str | Path,
    *,
    layer: str = DEFAULT_LAYER,
    bbox: Optional[BBox] = None,
    quality_layer: Optional[str] = "auto",
    keep_quality: Optional[Iterable[int]] = (0,),
    clip_negative: bool = False,
) -> TileReadResult:
    """Read one granule layer, convert radiance, and apply the QA mask.

    ``bbox`` (e.g. ``SYRIA_BBOX``) windows the read at the HDF5 level so a
    full 2400x2400 tile is never materialised as Python tuples.
    ``quality_layer="auto"`` uses the companion ``<layer>_Quality``;
    pass ``None`` to skip QA entirely (then ``keep_quality`` must also be
    ``None``).  Default ``keep_quality=(0,)`` keeps good-quality pixels
    only -- record any other choice in the indicator methodology.
    """
    if quality_layer is None and keep_quality is not None:
        raise ValueError("keep_quality requires a quality layer")
    h5py = _import_h5py()
    with h5py.File(path, "r") as handle:
        metadata = metadata_from_attrs(dict(handle.attrs), filename=path)
        if metadata.bbox is None:
            raise ValueError(
                "cannot locate tile: no bounding coords or tile numbers "
                f"in {Path(path).name}"
            )
        ds_path, dataset = _find_hdf5_dataset(handle, layer)
        layer_name = layer.rsplit("/", 1)[-1]
        layer_meta = _layer_metadata(
            layer_name,
            dict(dataset.attrs),
            path=ds_path,
            dtype=str(getattr(dataset, "dtype", "")) or None,
            shape=tuple(dataset.shape),
        )
        if len(dataset.shape) != 2:
            raise ValueError(f"layer {layer_name} is not 2-D: shape={dataset.shape}")
        row0, row1, col0, col1, snapped = _window_indices(
            metadata.bbox, (int(dataset.shape[0]), int(dataset.shape[1])), bbox
        )
        raw = _slice_to_lists(dataset, row0, row1, col0, col1)
        data = convert_radiance(
            raw,
            scale_factor=layer_meta.scale_factor,
            offset=layer_meta.offset,
            fill_values=(layer_meta.fill_value,),
            clip_negative=clip_negative,
        )

        quality: Optional[QualityMatrix] = None
        if quality_layer is not None:
            q_name = (
                companion_layers(layer_name)["quality"]
                if quality_layer == "auto"
                else quality_layer
            )
            _, q_dataset = _find_hdf5_dataset(handle, q_name)
            if tuple(q_dataset.shape) != tuple(dataset.shape):
                raise ValueError(
                    f"quality layer {q_name} shape {tuple(q_dataset.shape)} "
                    f"does not match radiance shape {tuple(dataset.shape)}"
                )
            quality = _validate_quality(
                _slice_to_lists(q_dataset, row0, row1, col0, col1)
            )
            if keep_quality is not None:
                data = apply_quality_mask(data, quality, keep=keep_quality)

    grid = RasterGrid(data=data, bbox=snapped, layer=layer_name)
    return TileReadResult(
        grid=grid, quality=quality, metadata=metadata, layer_metadata=layer_meta
    )


def read_rasterio_tile(
    path: str | Path,
    *,
    band: int = 1,
    bbox: Optional[BBox] = None,
    layer: str = DEFAULT_LAYER,
    clip_negative: bool = False,
) -> TileReadResult:
    """Read a single-band raster (e.g. a GeoTIFF export) via rasterio.

    Thin abstraction for pre-converted files: scale/offset/nodata come
    from the raster band, geography from its transform.  Only north-up,
    unrotated lat/lon rasters are accepted.  QA is not available here --
    mask before export or use the HDF5 reader.
    """
    try:
        import rasterio  # type: ignore[import-not-found]
        from rasterio.windows import Window  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ImportError(
            "rasterio is not installed; it is required only for the "
            "rasterio reader (pip install rasterio). Core processing and "
            "the h5py reader work without it."
        ) from exc

    with rasterio.open(path) as dataset:
        bounds = dataset.bounds
        tile = BBox(
            west=float(bounds.left),
            south=float(bounds.bottom),
            east=float(bounds.right),
            north=float(bounds.top),
        )
        row0, row1, col0, col1, snapped = _window_indices(
            tile, (int(dataset.height), int(dataset.width)), bbox
        )
        window = Window(col0, row0, col1 - col0, row1 - row0)
        transform = dataset.window_transform(window)
        if transform.b != 0 or transform.d != 0 or transform.a <= 0 or transform.e >= 0:
            raise ValueError("only north-up unrotated lat/lon rasters are supported")
        raw_chunk = dataset.read(band, window=window)
        raw = (
            raw_chunk.tolist()
            if hasattr(raw_chunk, "tolist")
            else [list(r) for r in raw_chunk]
        )
        scale = float(dataset.scales[band - 1]) if dataset.scales else 1.0
        offset = float(dataset.offsets[band - 1]) if dataset.offsets else 0.0
        nodata = dataset.nodatavals[band - 1] if dataset.nodatavals else None
        tags = dict(dataset.tags()) if hasattr(dataset, "tags") else {}
        metadata = metadata_from_attrs(tags, filename=None)
        layer_meta = LayerMetadata(
            name=layer,
            path=f"band {band}",
            dtype=str(dataset.dtypes[band - 1]) if dataset.dtypes else None,
            shape=(int(dataset.height), int(dataset.width)),
            scale_factor=scale,
            offset=offset,
            fill_value=float(nodata) if nodata is not None else None,
            units=(dataset.units[band - 1] if getattr(dataset, "units", None) else None),
            long_name=(
                dataset.descriptions[band - 1]
                if getattr(dataset, "descriptions", None)
                else None
            ),
            attrs=_normalize_attrs(tags),
            warnings=() if nodata is not None else ("raster band has no nodata value",),
        )

    data = convert_radiance(
        raw,
        scale_factor=scale,
        offset=offset,
        fill_values=(layer_meta.fill_value,),
        clip_negative=clip_negative,
    )
    return TileReadResult(
        grid=RasterGrid(data=data, bbox=snapped, layer=layer),
        quality=None,
        metadata=metadata,
        layer_metadata=layer_meta,
    )
