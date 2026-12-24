#!/usr/bin/env python3
"""Monthly ingestion pipeline for the Syrian Night Lighting Indicator.

One month, one product, two Syria tiles (``h21v05`` + ``h22v05``):

1. **Discover** granules via NASA CMR (keyless metadata), or read a
   discovery report produced earlier by ``src/cmr_discovery.py``.
   Default target: the newest *complete* month (calendar month fully
   ended, both tiles present in CMR) for ``VJ146A3`` (NOAA-20),
   searching back a bounded number of months. ``--period YYYY-MM``
   pins one explicit month. A missing tile is an explicit failure,
   never a zero and never a silent product substitution.
2. **Boundaries**: fetch the UN OCHA COD-AB ADM1 geometry from HDX
   (CKAN API, no auth) inside the run, or read a local GeoJSON /
   shapefile-zip via ``--boundaries-file``. Features are matched to
   the 14 governorates in ``data/reference/governorates.json`` by
   P-code, then by English/Arabic name. Anything unmatched, duplicated
   or ambiguous fails loudly -- mismatches are documented and fixed by
   a human, never corrected silently (docs/boundaries.md).
3. **Download** the two granules with the Earthdata bearer token read
   from the ``EARTHDATA_TOKEN`` environment variable only. The token
   is sent solely as an ``Authorization`` header to allowlisted NASA
   hosts, is stripped on redirects elsewhere, and never appears in
   URLs, CLI arguments, logs, error messages or outputs. 401/403 fail
   immediately; there is no unauthenticated fallback.
4. **Read** the HDF5 layer (default main layer
   ``AllAngle_Composite_Snow_Free`` plus its ``_Num`` / ``_Quality``
   companions; ``NearNadir_Composite_Snow_Free`` is the sensitivity
   layer, selectable via ``--layer`` as a separate series, never mixed
   into the main one) via ``src/black_marble.py`` (h5py, imported
   lazily there), mosaic the tiles and clip to an operational Syria
   bbox. The layer decision follows docs/methodology.md 2.3: the
   NearNadir QA-0 coverage gate failed structurally (45.18% national
   coverage in 2026-10, 99.675% of the area observed at QA 0+1), so
   AllAngle is the main layer and NearNadir the sensitivity layer.
5. **Aggregate** per governorate and nationally with fractional
   pixel-area weights (supersampled scanline rasterisation of the
   boundary polygons; docs/methodology.md section 3): SOL
   ``sum(w * A * L)`` over good-quality (QA 0) pixels, mean over the
   valid area, lit area above declared thresholds, QA area shares,
   median observation count, and coverage gates (>=90% main,
   80-90% low-quality flag, <80% value withheld as a gap). QA 2
   (gap-filled) never enters any indicator; QA 1 only in a labelled
   sensitivity sum; negative/fill radiance is missing, counted, never
   clipped silently. Gas-flare masking IS applied: the frozen OGIM
   Syria extract ``data/reference/flares_syria.geojson`` (157 sites,
   CC BY 4.0; provenance alongside it, SHA-256 verified fail-closed
   before any download) defines a constant all-years union mask;
   pixels whose centres lie within 5 km of a flare site are excluded
   from numerator AND denominator, the masked area/SOL shares are
   reported per row, and sensitivity at {1.4, 2.5, 5, 10} km is
   recorded in aggregates/provenance. ``flare_masked=true`` is only
   ever written when that mask was actually built and excluded
   governorate pixels in the run.
6. **Write** small aggregates only (CSV + JSON + provenance + a run
   manifest with SHA-256 of outputs, raw granules and the boundary
   resource) under ``--out-dir/monthly/``. Raw granules stay in
   ``--raw-dir`` for the caller (the GitHub workflow fingerprints and
   deletes them in an ``if: always()`` step; they are never committed
   or uploaded).

Failure policy: any failure raises :class:`PipelineError` and the CLI
exits non-zero with a JSON error on stderr. Nothing is masked,
skipped silently, or backfilled with zeros.

Standard library only at import time; h5py is needed only to read real
granules (installed in the ingest job, see
docs/workflows/monthly-refresh.yml). All network/file boundaries are
injectable so the test suite runs fully offline on synthetic data.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import struct
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

# Sibling modules live flat in src/ (see pyproject.toml). Make imports work
# both as `python3 src/pipeline.py` and when tests import this file.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import black_marble as bm  # noqa: E402
import cmr_discovery as cmr  # noqa: E402
import indicators  # noqa: E402
import manifest as manifest_mod  # noqa: E402
import quality as quality_mod  # noqa: E402

PIPELINE_VERSION = "0.1.0"
TOKEN_ENV_VAR = "EARTHDATA_TOKEN"
DEFAULT_PRODUCT = "VJ146A3"
DEFAULT_TILES = cmr.SYRIA_TILES  # ("h21v05", "h22v05")
# Layer roles (docs/methodology.md 2.3 decision gate, applied
# 2026-12-23): AllAngle_Composite_Snow_Free is the MAIN layer -- the
# NearNadir QA-0 coverage gate failed structurally (45.18% national
# coverage in 2026-10 while 99.675% of the area was observed at
# QA 0+1; the 0-20 degree view-zenith strip rarely yields >3 clear
# observations per pixel per month). NearNadir_Composite_Snow_Free is
# the SENSITIVITY layer. The two are different measurements (mixed
# view angles vs near-nadir; different radiance levels) and must
# never be mixed in one series: a series is one (product, layer)
# pair, site/data publishes the main layer only, and every output
# records its layer role in provenance. black_marble.DEFAULT_LAYER
# is the same AllAngle layer (reader-level default unified with the
# series decision); the pipeline is where the series decision lives.
MAIN_LAYER = "AllAngle_Composite_Snow_Free"
SENSITIVITY_LAYER = "NearNadir_Composite_Snow_Free"
DEFAULT_LAYER = MAIN_LAYER
assert MAIN_LAYER in bm.RADIANCE_LAYERS
assert SENSITIVITY_LAYER in bm.RADIANCE_LAYERS


def layer_role(layer: str) -> str:
    """Series role of a radiance layer: main / sensitivity / other."""
    if layer == MAIN_LAYER:
        return "main"
    if layer == SENSITIVITY_LAYER:
        return "sensitivity"
    return "other"


def layer_status(layer: str) -> str:
    """Provenance text naming the layer's role and the no-mixing rule."""
    role = layer_role(layer)
    if role == "main":
        return (
            "main layer (docs/methodology.md 2.3 decision gate: "
            "NearNadir QA-0 coverage failed structurally, 45.18% "
            "nationally in 2026-10); "
            f"{SENSITIVITY_LAYER} is the sensitivity layer, a "
            "separate series that is never mixed into this one and "
            "whose radiance levels are not directly comparable"
        )
    if role == "sensitivity":
        return (
            "sensitivity layer (docs/methodology.md 2.3); the main "
            f"layer is {MAIN_LAYER}. This run is a separate series: "
            "never mixed into the main series, radiance levels not "
            "directly comparable with it, and it does not replace "
            "site/data"
        )
    return (
        "non-main exploratory layer; the main layer is "
        f"{MAIN_LAYER} and the sensitivity layer is "
        f"{SENSITIVITY_LAYER} (docs/methodology.md 2.3). Separate "
        "series only: never mixed into the main series and does not "
        "replace site/data"
    )
DEFAULT_LIT_THRESHOLDS = (1.0, 5.0, 10.0)  # docs/methodology.md 3.2
# Gas-flare mask (docs/calibration.md section 4, docs/methodology.md
# 4.1): primary exclusion radius 5 km (World Bank Syria precedent),
# mandatory sensitivity radii {1.4, 2.5, 5, 10} km. The frozen site
# list is the OGIM v3.1 Syria extract (CC BY 4.0) committed under
# data/reference/ with its provenance file; the loader verifies the
# provenance SHA-256/count/license fail-closed, so a missing, empty,
# corrupted or silently swapped reference stops the run before any
# download instead of producing an unmasked "flare-masked" series.
# Changing the radius or the site list is a series break: it changes
# the input fingerprint and must be a documented new series version,
# never a silent mid-series swap.
FLARE_RADIUS_KM = quality_mod.FLARE_RADIUS_PRIMARY_KM  # 5.0
FLARE_SENSITIVITY_RADII_KM = quality_mod.FLARE_RADIUS_SENSITIVITY_KM
DEFAULT_FLARES_PATH = Path("data/reference/flares_syria.geojson")
FLARE_MASK_RULE = (
    "pixel-centre great-circle distance <= radius (inclusive) to any "
    "site in the frozen constant all-years union mask; masked pixels "
    "are excluded from numerator and denominator (never zeroed), and "
    "the masked area/SOL shares are reported"
)
DEFAULT_LOOKBACK_MONTHS = 6
# Operational clip window, deliberately wider than Syria itself; only
# pixels inside a governorate polygon are ever aggregated, so a generous
# window cannot contaminate the numbers. Not a boundary, not a mask.
PIPELINE_BBOX = bm.BBox(west=35.6, south=32.0, east=42.5, north=37.4)
EARTH_RADIUS_KM = 6371.0088
HDF5_MAGIC = b"\x89HDF\r\n\x1a\n"
HDX_API_BASE = "https://data.humdata.org/api/3/action"
DEFAULT_HDX_DATASET = "cod-ab-syr"
BOUNDARY_ATTRIBUTION = (
    "Administrative boundaries: UN OCHA / UNCS via HDX (CC BY-IGO); "
    "geometry used as fetched, no simplification for analysis. "
    "Boundaries and names do not imply any position on legal status."
)

# NASA Black Marble acknowledgement + citation (LAADS DAAC requests both
# when its data or derived results are published; the data are used
# subject to NASA/LAADS terms, with acknowledgement and citation).
# Citations/DOIs verified 2026-12-23 against the LAADS DAAC product page
# for VJ146A3 (ladsweb.modaps.eosdis.nasa.gov) and the Earthdata catalog
# record for VNP46A3. Cite the product/version actually ingested; an
# unknown product gets the acknowledgement without an invented DOI.
NASA_PRODUCT_CITATIONS = {
    "VJ146A3": {
        "doi": "10.5067/VIIRS/VJ146A3.002",
        "citation": (
            "NASA VIIRS Land Science Investigator-led Processing System. "
            "(2025). VIIRS/JPSS1 Lunar BRDF-Adjusted Nighttime Lights "
            "Monthly L3 Global 15 arc second Linear Lat Lon Grid "
            "[Dataset]. NASA Level 1 and Atmosphere Archive and "
            "Distribution System Distributed Active Archive Center. "
            "https://doi.org/10.5067/VIIRS/VJ146A3.002"
        ),
    },
    "VNP46A3": {
        "doi": "10.5067/VIIRS/VNP46A3.002",
        "citation": (
            "NASA VIIRS Land Science Investigator-led Processing System. "
            "(2025). VIIRS/NPP Lunar BRDF-Adjusted Nighttime Lights "
            "Monthly L3 Global 15 arc second Linear Lat Lon Grid "
            "[Dataset]. NASA Level 1 and Atmosphere Archive and "
            "Distribution System Distributed Active Archive Center. "
            "https://doi.org/10.5067/VIIRS/VNP46A3.002"
        ),
    },
}


# Owner decision (2026-12-23): code MIT (LICENSE); project-derived
# aggregates/documentation CC BY 4.0 for the project's own
# contribution only (LICENSE-DATA.md). Source data stays under its
# providers' terms and must be attributed alongside the project.
DERIVED_DATA_LICENSE = (
    "Project aggregates/documentation: CC BY 4.0 (see "
    "LICENSE-DATA.md), covering only the project's own contribution; "
    "source data (NASA Black Marble with DOI in attribution, OGIM, "
    "OCHA) remains under its providers' terms and must be "
    "attributed alongside the project."
)


def nasa_attribution(product: str) -> dict[str, Any]:
    """Acknowledgement + citation block that travels with every output."""
    entry = NASA_PRODUCT_CITATIONS.get(str(product), {})
    return {
        "acknowledgement": (
            f"Nighttime-light inputs are from NASA Black Marble {product} "
            "version 2.0, obtained from the NASA Level 1 and Atmosphere "
            "Archive and Distribution System Distributed Active Archive "
            "Center (LAADS DAAC) via NASA Earthdata. LAADS DAAC data are "
            "used subject to NASA/LAADS terms, with acknowledgement "
            "and citation. "
            "Governorate aggregation, indicator calculations and "
            "interpretation are by this project and are not NASA "
            "products. Acknowledgement does not imply NASA endorsement."
        ),
        "product": str(product),
        "version": "2.0",
        "provider": "NASA Earthdata / LAADS DAAC",
        "doi": entry.get("doi"),
        "citation": entry.get("citation"),
        "terms": (
            "Subject to NASA/LAADS terms; acknowledgement and "
            "citation requested"
        ),
    }
# The bearer token may only ever be sent to these NASA host suffixes.
AUTH_HOST_SUFFIXES = (
    ".earthdatacloud.nasa.gov",
    ".earthdata.nasa.gov",
    ".eosdis.nasa.gov",
)
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
# Hard streaming cap per granule when CMR gives no size (a monthly tile
# is ~100 MB; 1 GiB is generous headroom, not a target). With a CMR
# size the cap is 2x expected, matching _check_granule_size's ratio.
MAX_GRANULE_BYTES = 1024 * 1024 * 1024
MAX_BOUNDARY_BYTES = 100 * 1024 * 1024
MAX_ZIP_MEMBER_BYTES = 200 * 1024 * 1024

_PERIOD_RE = re.compile(r"^(20\d{2})-(0[1-9]|1[0-2])$")


class PipelineError(RuntimeError):
    """Explicit pipeline failure. The run must stop; nothing is masked."""


# Pinned 2026-12-24: the COD-AB resource hash recorded in every
# published run's provenance (2026-10/11). The CLI defaults to it, so
# a changed HDX resource fails closed; adopting a new boundary
# version is a deliberate series-release decision, never a silent
# mid-series swap.
PINNED_BOUNDARY_SHA256 = (
    "2119d965418a2bc2c43f6bfcd447b90f3337dcebbc1c6231d7590f0972f083de"
)


@dataclass(frozen=True)
class PipelineConfig:
    """Everything one monthly run needs; defaults are the methodology's."""

    period: Optional[str] = None  # None = newest complete month
    product: str = DEFAULT_PRODUCT
    layer: str = DEFAULT_LAYER
    tiles: tuple[str, ...] = DEFAULT_TILES
    discovery_path: Optional[Path] = None
    raw_dir: Path = Path("work/raw")
    out_dir: Path = Path("data/processed")
    governorates_path: Path = Path("data/reference/governorates.json")
    # Frozen gas-flare reference (OGIM Syria extract). Loaded and
    # verified fail-closed at the start of every run; there is no
    # unmasked mode and no CLI switch to skip it. The provenance file
    # defaults to the sibling "<name>.provenance.json" and its
    # recorded SHA-256/count/license must match the GeoJSON exactly.
    flares_path: Path = DEFAULT_FLARES_PATH
    flares_provenance_path: Optional[Path] = None
    boundaries_file: Optional[Path] = None  # None = fetch from HDX
    hdx_dataset: str = DEFAULT_HDX_DATASET
    lookback_months: int = DEFAULT_LOOKBACK_MONTHS
    lit_thresholds: tuple[float, ...] = DEFAULT_LIT_THRESHOLDS
    supersample: int = 4  # subpixels per axis for fractional weights
    min_coverage_main: float = 0.90
    min_coverage_low: float = 0.80
    min_granule_bytes: int = 1_000_000
    timeout: float = 120.0
    retries: int = 4
    force: bool = False
    # Sanity range for the summed governorate area (Syria ~185k km2).
    # Tests with synthetic mini-governorates pass None via the API.
    expected_total_area_km2: Optional[tuple[float, float]] = (140_000.0, 230_000.0)
    # Site data outputs (latest/series/geojson/cities). None via API
    # (tests); CLI defaults to site/data so workflow validation passes.
    site_data_dir: Optional[Path] = None
    # Methodology 3.1: one frozen boundary version per series. When set,
    # the fetched/local boundary resource must hash to exactly this
    # SHA-256 or the run fails before any granule download -- a silent
    # HDX resource update must never change governorate areas mid-series.
    # None via API (tests with synthetic boundaries); the CLI pins
    # PINNED_BOUNDARY_SHA256 by default (see below).
    expected_boundary_sha256: Optional[str] = None
    # First-real-file gate: assumed scale/fill attributes (warnings from
    # black_marble) fail the run unless the operator has verified them
    # against the actual granule and explicitly allows the assumption.
    allow_assumed_layer_metadata: bool = False

    def validate(self) -> None:
        if self.product not in cmr.PRODUCTS:
            raise PipelineError(
                f"unknown product {self.product!r}; expected one of "
                f"{sorted(cmr.PRODUCTS)} (no silent sensor substitution)"
            )
        if self.layer not in bm.RADIANCE_LAYERS:
            raise PipelineError(
                f"unknown radiance layer {self.layer!r}; expected one of "
                f"{sorted(bm.RADIANCE_LAYERS)}"
            )
        if self.period is not None and not _PERIOD_RE.match(self.period):
            raise PipelineError(f"period must be YYYY-MM, got {self.period!r}")
        if not self.tiles:
            raise PipelineError("at least one tile is required")
        for tile in self.tiles:
            try:
                cmr.tile_bounds(tile)
            except ValueError as exc:
                raise PipelineError(str(exc)) from exc
        if len(set(self.tiles)) != len(self.tiles):
            raise PipelineError(f"duplicate tiles: {self.tiles}")
        if not 1 <= self.lookback_months <= 24:
            raise PipelineError("lookback_months must be 1..24")
        if not self.lit_thresholds or any(
            not math.isfinite(t) or t <= 0 for t in self.lit_thresholds
        ):
            raise PipelineError("lit thresholds must be positive finite numbers")
        if tuple(sorted(set(self.lit_thresholds))) != tuple(self.lit_thresholds):
            raise PipelineError("lit thresholds must be sorted and unique")
        if not 1 <= self.supersample <= 16:
            raise PipelineError("supersample must be 1..16")
        if not 0 < self.min_coverage_low <= self.min_coverage_main <= 1:
            raise PipelineError(
                "coverage gates must satisfy 0 < low <= main <= 1, got "
                f"low={self.min_coverage_low} main={self.min_coverage_main}"
            )
        if self.min_granule_bytes < len(HDF5_MAGIC):
            raise PipelineError("min_granule_bytes is implausibly small")
        if self.retries < 0 or self.timeout <= 0:
            raise PipelineError("retries must be >= 0 and timeout > 0")
        if self.expected_boundary_sha256 is not None and not re.fullmatch(
            r"[0-9a-f]{64}", self.expected_boundary_sha256
        ):
            raise PipelineError(
                "expected_boundary_sha256 must be 64 lowercase hex chars"
            )


# ---------------------------------------------------------------------------
# Months
# ---------------------------------------------------------------------------


def parse_period(period: str) -> tuple[int, int]:
    match = _PERIOD_RE.match(period or "")
    if not match:
        raise PipelineError(f"period must be YYYY-MM, got {period!r}")
    return int(match.group(1)), int(match.group(2))


def period_str(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}"


def add_months(period: str, delta: int) -> str:
    year, month = parse_period(period)
    index = year * 12 + (month - 1) + delta
    return period_str(index // 12, index % 12 + 1)


def last_complete_month(today: date) -> str:
    """Newest calendar month that has fully ended before ``today`` (UTC)."""
    if today.month == 1:
        return period_str(today.year - 1, 12)
    return period_str(today.year, today.month - 1)


def month_bounds_utc(period: str) -> tuple[datetime, datetime]:
    """[start, end) datetimes covering the whole month, UTC."""
    year, month = parse_period(period)
    start = datetime(year, month, 1, tzinfo=timezone.utc)
    end = datetime(
        year + (month == 12), 1 if month == 12 else month + 1, 1,
        tzinfo=timezone.utc,
    )
    return start, end


def production_datetime(stamp: str) -> datetime:
    """Parse a granule production stamp ``YYYYDDDHHMMSS`` (UTC)."""
    if not re.fullmatch(r"\d{13}", stamp or ""):
        raise PipelineError(f"invalid production stamp: {stamp!r}")
    year, doy = int(stamp[0:4]), int(stamp[4:7])
    hour, minute, second = int(stamp[7:9]), int(stamp[9:11]), int(stamp[11:13])
    try:
        day = date(year, 1, 1) + timedelta(days=doy - 1)
        if day.year != year:
            raise ValueError("day-of-year out of range")
        return datetime(
            day.year, day.month, day.day, hour, minute, second,
            tzinfo=timezone.utc,
        )
    except ValueError as exc:
        raise PipelineError(f"invalid production stamp {stamp!r}: {exc}") from exc


# ---------------------------------------------------------------------------
# Discovery: candidates, selection, partial-month rejection
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GranuleCandidate:
    product: str
    month: str
    tile: str
    producer_granule_id: str
    data_url: str
    production: datetime
    collection: str
    concept_id: Optional[str] = None
    time_start: Optional[str] = None
    time_end: Optional[str] = None
    granule_size_mb: Optional[float] = None
    warnings: tuple[str, ...] = ()

    def provenance(self) -> dict[str, Any]:
        # The data URL itself is a public CMR link (no credential in it),
        # but only host + filename are recorded: a signed/redirected URL
        # must never end up in a committed file (docs/security.md).
        host = urllib.parse.urlsplit(self.data_url).hostname or ""
        return {
            "producer_granule_id": self.producer_granule_id,
            "product": self.product,
            "tile": self.tile,
            "month": self.month,
            "collection": self.collection,
            "production_datetime_utc": self.production.strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            "concept_id": self.concept_id,
            "time_start": self.time_start,
            "time_end": self.time_end,
            "cmr_granule_size_mb": self.granule_size_mb,
            "data_host": host,
            "warnings": list(self.warnings),
        }


def _pick_data_url(urls: Sequence[str], producer_id: str) -> Optional[str]:
    """Prefer the https .h5 link whose basename is the granule itself."""
    https = [u for u in urls if u.startswith("https://") and u.endswith(".h5")]
    for url in https:
        if urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1] == producer_id:
            return url
    return https[0] if https else None


def _candidate_from_fields(
    *,
    product: str,
    month: str,
    tile: str,
    producer_id: str,
    data_urls: Sequence[str],
    concept_id: Optional[str],
    time_start: Optional[str],
    time_end: Optional[str],
    size_mb: Any,
    warnings: Sequence[str],
) -> GranuleCandidate:
    try:
        parsed = bm.parse_granule_filename(producer_id)
    except ValueError as exc:
        raise PipelineError(f"unrecognised granule id from CMR: {exc}") from exc
    if parsed.product != product:
        raise PipelineError(
            f"granule {producer_id} is product {parsed.product}, not {product}"
        )
    filename_tile = f"h{parsed.tile_h:02d}v{parsed.tile_v:02d}"
    if filename_tile != tile:
        raise PipelineError(
            f"granule {producer_id}: filename tile {filename_tile} != "
            f"CMR tile {tile}"
        )
    filename_month = period_str(
        parsed.acquisition_date.year, parsed.acquisition_date.month
    )
    if filename_month != month:
        raise PipelineError(
            f"granule {producer_id}: filename month {filename_month} != "
            f"CMR month {month}"
        )
    if parsed.acquisition_date.day != 1:
        raise PipelineError(
            f"granule {producer_id}: monthly composite acquisition date "
            f"{parsed.acquisition_date} is not the 1st of the month; "
            "refusing to guess what this file is"
        )
    url = _pick_data_url(data_urls, producer_id)
    if url is None:
        raise PipelineError(
            f"granule {producer_id} has no https .h5 data link in CMR; "
            "cannot download it (s3/opendap are not used by this pipeline)"
        )
    host = urllib.parse.urlsplit(url).hostname or ""
    if not host.endswith(AUTH_HOST_SUFFIXES):
        raise PipelineError(
            f"granule {producer_id}: data host {host!r} is not an "
            "allowlisted NASA host; refusing to send the Earthdata token "
            "anywhere else"
        )
    try:
        size = float(size_mb) if size_mb is not None else None
    except (TypeError, ValueError):
        size = None
    return GranuleCandidate(
        product=product,
        month=month,
        tile=tile,
        producer_granule_id=producer_id,
        data_url=url,
        production=production_datetime(parsed.production_stamp),
        collection=parsed.collection,
        concept_id=concept_id,
        time_start=time_start,
        time_end=time_end,
        granule_size_mb=size,
        warnings=tuple(warnings),
    )


def candidates_from_discovery_report(
    report: Mapping[str, Any], product: str
) -> list[GranuleCandidate]:
    """Extract candidates for one product from a cmr_discovery report."""
    products = report.get("products")
    if not isinstance(products, Mapping) or product not in products:
        raise PipelineError(
            f"discovery report has no section for product {product}; "
            f"present: {sorted(products) if isinstance(products, Mapping) else 'none'}"
        )
    section = products[product]
    granules = section.get("granules") if isinstance(section, Mapping) else None
    if not isinstance(granules, list):
        raise PipelineError(
            f"discovery report section {product} has no granules list"
        )
    candidates = []
    for entry in granules:
        if not isinstance(entry, Mapping):
            raise PipelineError("discovery report granule entry is not an object")
        links = entry.get("links") or {}
        urls = links.get("data_https") or entry.get("data_https") or []
        candidates.append(
            _candidate_from_fields(
                product=str(entry.get("product") or product),
                month=str(entry.get("month") or ""),
                tile=str(entry.get("tile") or ""),
                producer_id=str(entry.get("producer_granule_id") or ""),
                data_urls=[str(u) for u in urls],
                concept_id=entry.get("concept_id"),
                time_start=entry.get("time_start"),
                time_end=entry.get("time_end"),
                size_mb=entry.get("granule_size_mb"),
                warnings=[str(w) for w in entry.get("warnings") or []],
            )
        )
    return candidates


def candidates_from_cmr(
    client: Any,
    config: PipelineConfig,
    start_month: str,
    end_month: str,
) -> list[GranuleCandidate]:
    """Live CMR discovery (keyless) for the configured product/tiles."""
    try:
        result = client.search_granules(
            config.product,
            start_month,
            end_month,
            tiles=config.tiles,
        )
    except cmr.CMRError as exc:
        raise PipelineError(f"CMR discovery failed: {exc}") from exc
    return [
        _candidate_from_fields(
            product=g.product,
            month=g.month,
            tile=g.tile,
            producer_id=g.producer_granule_id,
            data_urls=list(g.data_https),
            concept_id=g.concept_id,
            time_start=g.time_start,
            time_end=g.time_end,
            size_mb=g.granule_size_mb,
            warnings=list(g.warnings),
        )
        for g in result.granules
    ]


@dataclass
class Selection:
    period: str
    granules: list[GranuleCandidate]  # one per tile, config tile order
    discarded_duplicates: list[GranuleCandidate] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _check_time_coverage(cand: GranuleCandidate, month: str) -> None:
    """CMR time_start/time_end, when present, must span the whole month."""
    start, end = month_bounds_utc(month)
    for label, raw, bound, is_start in (
        ("time_start", cand.time_start, start, True),
        ("time_end", cand.time_end, end, False),
    ):
        if not raw:
            continue
        try:
            parsed = datetime.fromisoformat(
                str(raw).replace("Z", "+00:00")
            )
        except ValueError as exc:
            raise PipelineError(
                f"granule {cand.producer_granule_id}: unparsable CMR "
                f"{label} {raw!r}"
            ) from exc
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        # Allow the common convention time_end = last instant of month.
        if is_start and parsed > bound:
            raise PipelineError(
                f"granule {cand.producer_granule_id}: CMR time_start "
                f"{raw} is after month {month} began; partial month"
            )
        if not is_start and parsed < bound - timedelta(seconds=1):
            raise PipelineError(
                f"granule {cand.producer_granule_id}: CMR time_end "
                f"{raw} ends before month {month} ended; partial month"
            )


def select_granules(
    candidates: Sequence[GranuleCandidate],
    config: PipelineConfig,
    today: date,
) -> Selection:
    """Pick the target month and one granule per tile, or fail explicitly.

    Explicit ``config.period`` must be a complete calendar month with
    both tiles present. Otherwise the newest complete month with both
    tiles wins, searching back ``config.lookback_months``. Duplicate
    productions of one tile/month resolve to the latest production
    timestamp (recorded, never averaged). A granule produced before
    its month ended is a partial month and is rejected
    (docs/runbook.md section 5).
    """
    complete_until = last_complete_month(today)
    warnings: list[str] = []
    by_cell: dict[tuple[str, str], list[GranuleCandidate]] = {}
    for cand in candidates:
        if cand.product != config.product or cand.tile not in config.tiles:
            continue
        if cand.month > complete_until:
            warnings.append(
                f"ignoring {cand.producer_granule_id}: month {cand.month} "
                f"is not complete yet (last complete: {complete_until})"
            )
            continue
        by_cell.setdefault((cand.month, cand.tile), []).append(cand)

    if config.period is not None:
        if config.period > complete_until:
            raise PipelineError(
                f"period {config.period} is not a complete month yet "
                f"(last complete: {complete_until}); refusing to ingest "
                "a partial month"
            )
        months_to_try = [config.period]
    else:
        months_to_try = [
            add_months(complete_until, -offset)
            for offset in range(config.lookback_months)
        ]

    missing_report: list[str] = []
    for month in months_to_try:
        missing = [t for t in config.tiles if (month, t) not in by_cell]
        if missing:
            missing_report.append(f"{month}: missing {', '.join(missing)}")
            continue
        chosen: list[GranuleCandidate] = []
        discarded: list[GranuleCandidate] = []
        for tile in config.tiles:
            options = sorted(
                by_cell[(month, tile)],
                key=lambda c: (c.production, c.producer_granule_id),
            )
            pick = options[-1]
            if len(options) > 1 and options[-2].production == pick.production:
                raise PipelineError(
                    f"{month} {tile}: two granules share the latest "
                    f"production timestamp ({options[-2].producer_granule_id}, "
                    f"{pick.producer_granule_id}); refusing to choose blindly"
                )
            discarded.extend(options[:-1])
            _, month_end = month_bounds_utc(month)
            if pick.production < month_end:
                raise PipelineError(
                    f"granule {pick.producer_granule_id} was produced "
                    f"{pick.production.strftime('%Y-%m-%dT%H:%M:%SZ')}, before "
                    f"month {month} ended; treating it as a partial month "
                    "and refusing to ingest it"
                )
            if pick.production > datetime.now(timezone.utc) + timedelta(days=2):
                warnings.append(
                    f"{pick.producer_granule_id}: production timestamp is "
                    "in the future; check clock/CMR metadata"
                )
            chosen.append(pick)
        collections = {c.collection for c in chosen}
        if len(collections) > 1:
            raise PipelineError(
                f"{month}: tiles come from different collections "
                f"{sorted(collections)}; mixing collections in one month "
                "would bake a processing change into the series"
            )
        for cand in chosen:
            _check_time_coverage(cand, month)
        if month != months_to_try[0]:
            warnings.append(
                f"newest complete month {months_to_try[0]} not fully "
                f"published yet; ingesting {month} "
                f"({'; '.join(missing_report)})"
            )
        return Selection(
            period=month,
            granules=chosen,
            discarded_duplicates=discarded,
            warnings=warnings,
        )

    if config.period is not None:
        raise PipelineError(
            f"period {config.period} is incomplete in CMR for "
            f"{config.product} ({'; '.join(missing_report)}). The gap "
            "stays a gap: no zero fill, no product substitution."
        )
    raise PipelineError(
        f"no complete month with tiles {list(config.tiles)} for "
        f"{config.product} in the last {config.lookback_months} complete "
        f"months ({'; '.join(missing_report)}). Failing loudly instead "
        "of ingesting a partial month."
    )


# ---------------------------------------------------------------------------
# HTTP transport (injectable) + authenticated granule download
# ---------------------------------------------------------------------------

# opener(url, headers, timeout) -> response with .status, .headers
# (lowercase keys), .read(n) -> bytes, .close(). Tests inject fakes;
# the default opener below is the only real network path.
Opener = Callable[[str, dict, float], Any]


def _host_allowed_for_auth(url: str) -> bool:
    host = urllib.parse.urlsplit(url).hostname or ""
    return host.endswith(AUTH_HOST_SUFFIXES)


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follow https redirects; never leak Authorization off NASA hosts.

    Earthdata downloads commonly redirect to a pre-signed storage URL.
    The bearer token must not travel to that host: it is stripped
    unless the redirect target is still an allowlisted NASA host.
    Downgrades to plain http are refused outright.
    """

    max_redirections = 10

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        if not newurl.startswith("https://"):
            raise PipelineError(
                "refusing non-https redirect during download "
                f"(host: {urllib.parse.urlsplit(newurl).hostname or '?'})"
            )
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and not _host_allowed_for_auth(newurl):
            new.remove_header("Authorization")
        return new


class _UrllibResponse:
    def __init__(self, raw: Any, status: int):
        self._raw = raw
        self.status = status
        self.headers = {
            k.lower(): v for k, v in (getattr(raw, "headers", {}) or {}).items()
        }

    def read(self, n: int = -1) -> bytes:
        return self._raw.read(n)

    def close(self) -> None:
        try:
            self._raw.close()
        except Exception:
            pass


def urllib_opener(url: str, headers: dict, timeout: float) -> _UrllibResponse:
    """Default opener. Sends exactly the headers it is given, no more."""
    if not url.startswith("https://"):
        raise PipelineError(
            "refusing non-https URL "
            f"(host: {urllib.parse.urlsplit(url).hostname or '?'})"
        )
    opener = urllib.request.build_opener(_SafeRedirectHandler())
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        raw = opener.open(request, timeout=timeout)
        return _UrllibResponse(raw, raw.status)
    except urllib.error.HTTPError as exc:
        # 4xx/5xx are data for the caller (retry / fail decisions);
        # the body is never echoed into logs or errors.
        return _UrllibResponse(exc, exc.code)


def _retry_delay(attempt: int, headers: Mapping[str, str]) -> float:
    retry_after = headers.get("retry-after")
    if retry_after:
        try:
            return min(60.0, max(0.0, float(retry_after)))
        except ValueError:
            pass
    return min(30.0, 2.0**attempt)


def _http_get_bytes(
    url: str,
    *,
    opener: Opener,
    timeout: float,
    retries: int,
    sleep: Callable[[float], None],
    what: str,
    max_bytes: int,
) -> tuple[bytes, dict[str, str]]:
    """GET a bounded public resource (HDX metadata / boundaries). No auth."""
    last_error: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            response = opener(
                url,
                {"Accept": "application/json, */*",
                 "User-Agent": "Syrian-Night-Lighting-Indicator/pipeline"},
                timeout,
            )
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
            if attempt < retries:
                sleep(_retry_delay(attempt, {}))
                continue
            raise PipelineError(
                f"{what}: request failed after {attempt + 1} attempts "
                f"({type(exc).__name__})"
            ) from exc
        try:
            if response.status == 200:
                chunks: list[bytes] = []
                total = 0
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise PipelineError(
                            f"{what}: response exceeds {max_bytes} bytes; "
                            "refusing to buffer it"
                        )
                    chunks.append(chunk)
                return b"".join(chunks), dict(response.headers)
            if response.status in RETRYABLE_STATUS and attempt < retries:
                sleep(_retry_delay(attempt, response.headers))
                continue
            raise PipelineError(
                f"{what}: HTTP {response.status} "
                f"(host: {urllib.parse.urlsplit(url).hostname or '?'})"
            )
        finally:
            response.close()
    raise PipelineError(f"{what}: request failed: {last_error}")  # unreachable


@dataclass(frozen=True)
class DownloadedGranule:
    candidate: GranuleCandidate
    path: Path
    size_bytes: int
    sha256: str
    reused_existing: bool = False

    def provenance(self) -> dict[str, Any]:
        record = self.candidate.provenance()
        record.update(
            {
                "size_bytes": self.size_bytes,
                "sha256": self.sha256,
                "reused_existing_raw_file": self.reused_existing,
            }
        )
        return record


def _check_granule_size(
    candidate: GranuleCandidate, size_bytes: int, min_bytes: int
) -> None:
    if size_bytes < min_bytes:
        raise PipelineError(
            f"{candidate.producer_granule_id}: downloaded {size_bytes} bytes, "
            f"below the {min_bytes}-byte floor for a monthly tile; "
            "treating as a failed/partial download"
        )
    if candidate.granule_size_mb:
        expected = candidate.granule_size_mb * 1_000_000
        ratio = size_bytes / expected
        if not 0.5 <= ratio <= 2.0:
            raise PipelineError(
                f"{candidate.producer_granule_id}: size {size_bytes} bytes is "
                f"{ratio:.2f}x the CMR-reported "
                f"{candidate.granule_size_mb} MB; order-of-magnitude "
                "mismatch means a partial or wrong file (runbook section 5)"
            )


def download_granule(
    candidate: GranuleCandidate,
    raw_dir: Path,
    token: str,
    *,
    opener: Opener = urllib_opener,
    timeout: float = 120.0,
    retries: int = 4,
    min_bytes: int = 1_000_000,
    sleep: Callable[[float], None] = time.sleep,
) -> DownloadedGranule:
    """Download one granule into ``raw_dir`` with the bearer token.

    Streams to a ``.part`` file, verifies HDF5 magic bytes (an auth
    failure that returns an HTML login page with HTTP 200 is caught
    here), Content-Length, size floor and CMR size ratio, then renames
    atomically. Errors name the file and HTTP status only -- never the
    token, headers, response body or signed URL.
    """
    if not token:
        raise PipelineError(
            f"{TOKEN_ENV_VAR} is not set; refusing to download without "
            "authentication (no unauthenticated fallback)"
        )
    if not _host_allowed_for_auth(candidate.data_url):
        raise PipelineError(
            f"{candidate.producer_granule_id}: data host is not an "
            "allowlisted NASA host; refusing to send the token there"
        )
    raw_dir.mkdir(parents=True, exist_ok=True)
    final_path = raw_dir / candidate.producer_granule_id
    if final_path.is_file() and not final_path.is_symlink():
        # Same filename = same production stamp = same granule. Reuse
        # only after the same integrity checks a fresh download gets.
        with final_path.open("rb") as handle:
            magic = handle.read(len(HDF5_MAGIC))
        size = final_path.stat().st_size
        if magic == HDF5_MAGIC:
            _check_granule_size(candidate, size, min_bytes)
            return DownloadedGranule(
                candidate=candidate,
                path=final_path,
                size_bytes=size,
                sha256=manifest_mod.sha256_file(final_path),
                reused_existing=True,
            )
        raise PipelineError(
            f"existing raw file {final_path.name} is not HDF5; delete it "
            "manually and re-run (refusing to overwrite blindly)"
        )

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/octet-stream",
        "User-Agent": "Syrian-Night-Lighting-Indicator/pipeline",
    }
    part_path = raw_dir / (candidate.producer_granule_id + ".part")
    last_error: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            response = opener(candidate.data_url, dict(headers), timeout)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
            if attempt < retries:
                sleep(_retry_delay(attempt, {}))
                continue
            raise PipelineError(
                f"download of {candidate.producer_granule_id} failed after "
                f"{attempt + 1} attempts ({type(exc).__name__})"
            ) from exc
        try:
            if response.status in (401, 403):
                raise PipelineError(
                    f"download of {candidate.producer_granule_id}: HTTP "
                    f"{response.status}. The Earthdata token is likely "
                    "expired (60-day lifetime) or the account profile is "
                    "incomplete; rotate the secret per docs/security.md. "
                    "No unauthenticated fallback was attempted."
                )
            if response.status in RETRYABLE_STATUS and attempt < retries:
                sleep(_retry_delay(attempt, response.headers))
                continue
            if response.status != 200:
                raise PipelineError(
                    f"download of {candidate.producer_granule_id}: "
                    f"HTTP {response.status}"
                )
            digest = hashlib.sha256()
            total = 0
            prefix = b""
            with part_path.open("wb") as handle:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    if len(prefix) < len(HDF5_MAGIC):
                        prefix += chunk[: len(HDF5_MAGIC) - len(prefix)]
                        if len(prefix) == len(HDF5_MAGIC) and prefix != HDF5_MAGIC:
                            raise PipelineError(
                                f"{candidate.producer_granule_id}: response "
                                "is not HDF5 (magic bytes mismatch) -- "
                                "likely an auth/login page, not data"
                            )
                    total += len(chunk)
                    cap = MAX_GRANULE_BYTES
                    if candidate.granule_size_mb:
                        cap = min(
                            cap,
                            int(candidate.granule_size_mb * 1_000_000 * 2)
                            + 1024 * 1024,
                        )
                    if total > cap:
                        raise PipelineError(
                            f"{candidate.producer_granule_id}: download "
                            f"exceeds {cap} bytes cap; aborting instead "
                            "of filling the disk with a wrong/partial file"
                        )
                    digest.update(chunk)
                    handle.write(chunk)
            if prefix != HDF5_MAGIC:
                raise PipelineError(
                    f"{candidate.producer_granule_id}: response shorter "
                    "than an HDF5 header; treating as failed download"
                )
            declared = response.headers.get("content-length")
            if declared is not None:
                try:
                    declared_int = int(declared)
                except ValueError:
                    declared_int = None
                if declared_int is not None and declared_int != total:
                    raise PipelineError(
                        f"{candidate.producer_granule_id}: received {total} "
                        f"bytes but Content-Length promised {declared_int}; "
                        "truncated download"
                    )
            _check_granule_size(candidate, total, min_bytes)
            os.replace(part_path, final_path)
            return DownloadedGranule(
                candidate=candidate,
                path=final_path,
                size_bytes=total,
                sha256=digest.hexdigest(),
            )
        except PipelineError:
            part_path.unlink(missing_ok=True)
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            part_path.unlink(missing_ok=True)
            last_error = exc
            if attempt < retries:
                sleep(_retry_delay(attempt, {}))
                continue
            raise PipelineError(
                f"download of {candidate.producer_granule_id} failed after "
                f"{attempt + 1} attempts ({type(exc).__name__})"
            ) from exc
        finally:
            response.close()
    raise PipelineError(  # unreachable
        f"download of {candidate.producer_granule_id} failed: {last_error}"
    )


# ---------------------------------------------------------------------------
# Governorate reference + boundary geometry (HDX COD-AB ADM1)
# ---------------------------------------------------------------------------

Ring = tuple[tuple[float, float], ...]  # (lon, lat) vertices, closed


@dataclass(frozen=True)
class GovernorateRef:
    iso3166_2: str
    name_ar: str
    name_en: str  # OCHA spelling, the display name
    name_en_iso: str
    pcode_legacy: str  # SY01..SY14 per data/reference/governorates.json


@dataclass
class BoundaryFeature:
    properties: dict[str, Any]
    rings: list[Ring]  # all rings; even-odd fill handles holes/parts
    source_name: str = ""


@dataclass
class MatchedGovernorate:
    ref: GovernorateRef
    rings: list[Ring]
    matched_by: str
    source_pcode: Optional[str]
    source_name_en: Optional[str]
    source_name_ar: Optional[str]


def load_governorate_refs(path: Path) -> tuple[list[GovernorateRef], dict[str, Any]]:
    """Load and validate the 14-governorate reference file."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PipelineError(f"cannot read governorates reference {path}: {exc}") from exc
    entries = payload.get("governorates") if isinstance(payload, Mapping) else None
    if not isinstance(entries, list) or len(entries) != 14:
        raise PipelineError(
            f"{path}: expected exactly 14 governorates, got "
            f"{len(entries) if isinstance(entries, list) else 'none'}"
        )
    refs: list[GovernorateRef] = []
    for entry in entries:
        try:
            refs.append(
                GovernorateRef(
                    iso3166_2=str(entry["iso3166_2"]),
                    name_ar=str(entry["name_ar"]),
                    name_en=str(entry["name_en_ocha"]),
                    name_en_iso=str(entry["name_en_iso3166_2"]),
                    pcode_legacy=str(entry["ocha_pcode_legacy"]),
                )
            )
        except (KeyError, TypeError) as exc:
            raise PipelineError(
                f"{path}: governorate entry missing a required field: {entry!r}"
            ) from exc
    for field_name in ("iso3166_2", "pcode_legacy", "name_ar"):
        values = [getattr(r, field_name) for r in refs]
        if len(set(values)) != len(values):
            raise PipelineError(f"{path}: duplicate {field_name} values")
    meta = {
        "reference_file": path.name,
        "reference_sha256": manifest_mod.sha256_file(path),
        "boundary_source_selected": (
            payload.get("boundary_source_selected") or {}
        ).get("id"),
        "attribution_ar": (
            payload.get("boundary_source_selected") or {}
        ).get("attribution_required_ar"),
    }
    return refs, meta


def _clean_ring(coords: Sequence[Any], what: str) -> Ring:
    points: list[tuple[float, float]] = []
    for coord in coords:
        if not isinstance(coord, (list, tuple)) or len(coord) < 2:
            raise PipelineError(f"{what}: malformed coordinate {coord!r}")
        lon, lat = float(coord[0]), float(coord[1])
        if not (math.isfinite(lon) and math.isfinite(lat)):
            raise PipelineError(f"{what}: non-finite coordinate {coord!r}")
        if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
            raise PipelineError(
                f"{what}: coordinate out of lon/lat range {coord!r}; "
                "boundaries must be WGS84 (EPSG:4326)"
            )
        if not points or points[-1] != (lon, lat):
            points.append((lon, lat))
    if len(points) < 3:
        raise PipelineError(f"{what}: ring with fewer than 3 distinct points")
    if points[0] != points[-1]:
        points.append(points[0])
    if len(points) < 4:
        raise PipelineError(f"{what}: degenerate ring")
    return tuple(points)


def _rings_from_geometry(geometry: Mapping[str, Any], what: str) -> list[Ring]:
    gtype = geometry.get("type")
    coords = geometry.get("coordinates")
    rings: list[Ring] = []
    if gtype == "Polygon":
        polygons = [coords]
    elif gtype == "MultiPolygon":
        polygons = coords
    else:
        raise PipelineError(
            f"{what}: unsupported geometry type {gtype!r}; "
            "ADM1 boundaries must be Polygon/MultiPolygon"
        )
    if not isinstance(polygons, list) or not polygons:
        raise PipelineError(f"{what}: empty {gtype} coordinates")
    for polygon in polygons:
        if not isinstance(polygon, list) or not polygon:
            raise PipelineError(f"{what}: empty polygon in {gtype}")
        for ring in polygon:
            rings.append(_clean_ring(ring, what))
    return rings


def _prop(properties: Mapping[str, Any], names: Sequence[str]) -> Optional[Any]:
    lowered = {str(k).lower(): v for k, v in properties.items()}
    for name in names:
        value = lowered.get(name.lower())
        if value is not None and str(value).strip() != "":
            return value
    return None


def _is_adm1_feature(properties: Mapping[str, Any]) -> Optional[bool]:
    """True/False if properties identify the admin level, else None."""
    adm2 = _prop(properties, ("adm2_pcode", "adm2_name", "adm2_en"))
    if adm2 is not None:
        return False
    adm1 = _prop(
        properties,
        ("adm1_pcode", "adm1_name", "adm1_en", "adm1_name1", "adm1_ar"),
    )
    if adm1 is not None:
        return True
    level = _prop(properties, ("admin_level", "adm_level", "level"))
    if level is not None:
        try:
            return int(float(str(level))) == 1
        except ValueError:
            return None
    return None


def parse_geojson(payload: bytes | Mapping[str, Any], what: str) -> list[BoundaryFeature]:
    """Parse a GeoJSON FeatureCollection into boundary features."""
    if isinstance(payload, (bytes, bytearray)):
        try:
            payload = json.loads(bytes(payload).decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PipelineError(f"{what}: not valid GeoJSON JSON: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise PipelineError(f"{what}: GeoJSON root is not an object")
    if payload.get("type") == "FeatureCollection":
        raw_features = payload.get("features") or []
    elif payload.get("type") == "Feature":
        raw_features = [payload]
    else:
        raise PipelineError(
            f"{what}: expected GeoJSON FeatureCollection, got "
            f"type={payload.get('type')!r}"
        )
    features: list[BoundaryFeature] = []
    for index, raw in enumerate(raw_features):
        if not isinstance(raw, Mapping) or not isinstance(raw.get("geometry"), Mapping):
            raise PipelineError(f"{what}: feature {index} has no geometry object")
        properties = dict(raw.get("properties") or {})
        features.append(
            BoundaryFeature(
                properties=properties,
                rings=_rings_from_geometry(
                    raw["geometry"], f"{what} feature {index}"
                ),
                source_name=what,
            )
        )
    return _select_adm1(features, what)


def _select_adm1(
    features: list[BoundaryFeature], what: str
) -> list[BoundaryFeature]:
    """Keep ADM1 features when levels are identifiable; else keep all.

    COD-AB archives ship one file per level, so an unlabelled file is
    taken as-is and the exact-14 match downstream is the real guard.
    A mixed file (ADM0+ADM1+ADM2 in one) is filtered by its fields.
    """
    labelled = [_is_adm1_feature(f.properties) for f in features]
    if any(v is True for v in labelled):
        selected = [f for f, v in zip(features, labelled) if v is True]
        return selected
    if features and all(v is False for v in labelled):
        raise PipelineError(
            f"{what}: every feature is labelled non-ADM1; wrong boundary layer"
        )
    return features


# --- Minimal shapefile reader (stdlib only) --------------------------------
# COD-AB's newest HDX resource is a shapefile zip. Reading Polygon
# shapefiles needs no GDAL: .shp geometry + .dbf attributes are simple
# documented binary formats. Only polygon shape types are supported;
# anything else fails explicitly rather than being approximated.


def _parse_dbf(data: bytes, what: str, encoding: str) -> list[dict[str, Any]]:
    if len(data) < 32:
        raise PipelineError(f"{what}: truncated .dbf")
    record_count = struct.unpack_from("<I", data, 4)[0]
    header_len = struct.unpack_from("<H", data, 8)[0]
    record_len = struct.unpack_from("<H", data, 10)[0]
    fields: list[tuple[str, str, int, int]] = []
    offset = 32
    while offset + 32 <= len(data) and data[offset] != 0x0D:
        raw_name = data[offset : offset + 11].split(b"\x00")[0]
        name = raw_name.decode("ascii", "replace").strip()
        ftype = chr(data[offset + 11])
        flen = data[offset + 16]
        fdec = data[offset + 17]
        fields.append((name, ftype, flen, fdec))
        offset += 32
    if not fields:
        raise PipelineError(f"{what}: .dbf declares no fields")
    records: list[dict[str, Any]] = []
    pos = header_len
    for _ in range(record_count):
        record = data[pos : pos + record_len]
        if len(record) < record_len:
            raise PipelineError(f"{what}: truncated .dbf record")
        pos += record_len
        if record[0:1] == b"*":  # deleted flag
            records.append({})
            continue
        values: dict[str, Any] = {}
        cursor = 1
        for name, ftype, flen, _fdec in fields:
            raw = record[cursor : cursor + flen]
            cursor += flen
            text = raw.decode(encoding, "replace").strip()
            if ftype in ("N", "F") and text:
                try:
                    values[name] = float(text)
                    continue
                except ValueError:
                    pass
            values[name] = text if text else None
        records.append(values)
    return records


def _parse_shp_polygons(data: bytes, what: str) -> list[Optional[list[Ring]]]:
    if len(data) < 100:
        raise PipelineError(f"{what}: truncated .shp")
    file_code = struct.unpack_from(">i", data, 0)[0]
    if file_code != 9994:
        raise PipelineError(f"{what}: not a shapefile (file code {file_code})")
    shape_type = struct.unpack_from("<i", data, 32)[0]
    if shape_type not in (5, 15, 25):  # Polygon, PolygonZ, PolygonM
        raise PipelineError(
            f"{what}: shape type {shape_type} is not Polygon (5/15/25); "
            "wrong boundary layer"
        )
    geometries: list[Optional[list[Ring]]] = []
    pos = 100
    while pos + 8 <= len(data):
        _record_no, content_words = struct.unpack_from(">ii", data, pos)
        content_len = content_words * 2
        content = data[pos + 8 : pos + 8 + content_len]
        if len(content) < content_len or content_len < 4:
            raise PipelineError(f"{what}: truncated .shp record")
        pos += 8 + content_len
        record_type = struct.unpack_from("<i", content, 0)[0]
        if record_type == 0:  # null shape
            geometries.append(None)
            continue
        if record_type not in (5, 15, 25):
            raise PipelineError(
                f"{what}: record shape type {record_type} is not Polygon"
            )
        if len(content) < 44:
            raise PipelineError(f"{what}: truncated polygon record")
        num_parts, num_points = struct.unpack_from("<ii", content, 36)
        parts_offset = 44
        points_offset = parts_offset + 4 * num_parts
        if len(content) < points_offset + 16 * num_points:
            raise PipelineError(f"{what}: polygon record overruns its content")
        parts = [
            struct.unpack_from("<i", content, parts_offset + 4 * i)[0]
            for i in range(num_parts)
        ]
        points = [
            struct.unpack_from("<dd", content, points_offset + 16 * i)
            for i in range(num_points)
        ]
        rings: list[Ring] = []
        for part_index, start in enumerate(parts):
            end = parts[part_index + 1] if part_index + 1 < num_parts else num_points
            rings.append(
                _clean_ring(points[start:end], f"{what} ring {part_index}")
            )
        geometries.append(rings)
    return geometries


def parse_shapefile(
    shp: bytes,
    dbf: bytes,
    what: str,
    *,
    cpg: Optional[bytes] = None,
    prj: Optional[bytes] = None,
) -> list[BoundaryFeature]:
    encoding = "utf-8"
    if cpg:
        declared = cpg.decode("ascii", "replace").strip().lower()
        if declared in ("utf-8", "utf8", "65001"):
            encoding = "utf-8"
        elif declared:
            encoding = declared
    warnings_prj = ""
    if prj:
        prj_text = prj.decode("utf-8", "replace")
        if not re.search(r"WGS|4326|GCS", prj_text, re.IGNORECASE):
            warnings_prj = " (.prj does not mention WGS84; coordinates are " \
                "still validated as lon/lat and will fail if projected)"
    try:
        records = _parse_dbf(dbf, what, encoding)
    except (LookupError, UnicodeError) as exc:
        raise PipelineError(f"{what}: .dbf encoding {encoding!r} unusable: {exc}") from exc
    geometries = _parse_shp_polygons(shp, what)
    if len(records) != len(geometries):
        raise PipelineError(
            f"{what}: .dbf has {len(records)} records but .shp has "
            f"{len(geometries)} geometries{warnings_prj}"
        )
    features = []
    for index, (record, rings) in enumerate(zip(records, geometries)):
        if rings is None:
            raise PipelineError(f"{what}: feature {index} has null geometry")
        features.append(
            BoundaryFeature(properties=record, rings=rings, source_name=what)
        )
    return _select_adm1(features, what)


def parse_boundary_archive(data: bytes, what: str) -> tuple[list[BoundaryFeature], str]:
    """Parse boundary bytes: GeoJSON, or a zip holding ADM1 GeoJSON/SHP."""
    if data[:2] != b"PK":
        return parse_geojson(data, what), "geojson"
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise PipelineError(f"{what}: not a readable zip archive: {exc}") from exc
    names = [n for n in archive.namelist() if not n.endswith("/")]
    for name in names:
        info = archive.getinfo(name)
        if info.file_size > MAX_ZIP_MEMBER_BYTES:
            raise PipelineError(
                f"{what}: zip member {name} is {info.file_size} bytes; "
                "refusing to expand it"
            )

    def admin_level(name: str) -> Optional[int]:
        """Admin level named in a member filename, if any.

        COD-AB naming is not stable across HDX resources: the same
        ADM1 layer appears as ``syr_admbnda_adm1_uncs`` in the
        shapefile zip and as ``syr_admin1.geojson`` in the GeoJSON
        zip (next to ``syr_admin0/2/3.geojson``). A plain ``"adm1"``
        substring test misses the ``admin1`` spelling, so match the
        level token itself: adm/admin, optional separator, digit.
        """
        stem = Path(name).name.lower()
        match = re.search(r"adm(?:in)?[_-]?([0-4])(?![0-9])", stem)
        return int(match.group(1)) if match else None

    def pick(suffix: str) -> Optional[str]:
        candidates = [n for n in names if n.lower().endswith(suffix)]
        adm1 = [n for n in candidates if admin_level(n) == 1]
        if len(adm1) > 1:
            # COD-AB archives can also carry ADM1 boundary *lines* or
            # label points next to the polygons (admbndl/admbndp). The
            # area layer (admbnda) is the aggregation geometry; lines
            # and points are not candidates at all.
            areas = [
                n for n in adm1
                if "bnda" in Path(n).name.lower()
                or not any(
                    marker in Path(n).name.lower()
                    for marker in ("bndl", "bndp", "line", "point", "label")
                )
            ]
            if len(areas) == 1:
                return areas[0]
            raise PipelineError(
                f"{what}: multiple ADM1 {suffix} members {adm1}; "
                "refusing to guess which is authoritative"
            )
        if len(adm1) == 1:
            return adm1[0]
        # No ADM1-named member: a lone candidate is taken as-is (the
        # exact-14 match downstream is the guard), but several
        # candidates with no ADM1 among them -- e.g. only
        # admin0/admin2 layers -- must not be guessed at.
        if len(candidates) == 1 and admin_level(candidates[0]) is None:
            return candidates[0]
        return None

    shp_name = pick(".shp")
    geojson_name = pick(".geojson") or pick(".json")
    # Prefer the shapefile when both exist: it is the full-precision
    # COD-AB geometry; GeoJSON in the same archive may be simplified.
    if shp_name is not None:
        stem = shp_name[: -len(".shp")]

        def sibling(suffix: str) -> Optional[bytes]:
            for name in names:
                if name.lower() == (stem + suffix).lower():
                    return archive.read(name)
            return None

        dbf = sibling(".dbf")
        if dbf is None:
            raise PipelineError(f"{what}: {shp_name} has no sibling .dbf")
        features = parse_shapefile(
            archive.read(shp_name),
            dbf,
            f"{what}:{Path(shp_name).name}",
            cpg=sibling(".cpg"),
            prj=sibling(".prj"),
        )
        return features, f"shapefile:{Path(shp_name).name}"
    if geojson_name is not None:
        features = parse_geojson(
            archive.read(geojson_name), f"{what}:{Path(geojson_name).name}"
        )
        return features, f"geojson:{Path(geojson_name).name}"
    raise PipelineError(
        f"{what}: archive contains no ADM1 .shp or .geojson member; "
        f"members: {names[:20]}"
    )


def _resource_rank(resource: Mapping[str, Any]) -> Optional[tuple[str, int]]:
    """(last_modified, format_rank) for usable HDX resources, else None."""
    fmt = str(resource.get("format") or "").strip().lower()
    name = str(resource.get("name") or "").lower()
    url = str(resource.get("url") or "").lower()
    blob = f"{fmt} {name} {url}"
    if any(bad in blob for bad in ("gdb", "geodatabase", "csv", "pdf", "xlsx")):
        return None
    if "shp" in blob or "shapefile" in blob:
        rank = 2
    elif "geojson" in blob:
        rank = 1
    else:
        return None
    modified = str(
        resource.get("last_modified") or resource.get("created") or ""
    )
    return modified, rank


def fetch_hdx_boundaries(
    dataset_id: str,
    *,
    opener: Opener = urllib_opener,
    timeout: float = 120.0,
    retries: int = 4,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[list[BoundaryFeature], dict[str, Any]]:
    """Fetch COD-AB ADM1 geometry from HDX (public, no auth).

    Uses the CKAN ``package_show`` API, picks the newest usable
    resource (shapefile zip or GeoJSON; geodatabase/CSV/PDF are not
    parseable here and are skipped explicitly), downloads it, and
    records full provenance including the resource SHA-256. Any
    surprise -- no usable resource, HTTP failure, unparseable archive
    -- is a PipelineError, never a silent fallback to other geometry.
    """
    api_url = f"{HDX_API_BASE}/package_show?" + urllib.parse.urlencode(
        {"id": dataset_id}
    )
    payload_bytes, _ = _http_get_bytes(
        api_url, opener=opener, timeout=timeout, retries=retries,
        sleep=sleep, what=f"HDX package_show {dataset_id}",
        max_bytes=10 * 1024 * 1024,
    )
    try:
        payload = json.loads(payload_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PipelineError(f"HDX package_show {dataset_id}: non-JSON reply") from exc
    result = payload.get("result") if isinstance(payload, Mapping) else None
    if not payload.get("success") or not isinstance(result, Mapping):
        raise PipelineError(
            f"HDX package_show {dataset_id}: success flag missing/false"
        )
    resources = result.get("resources") or []
    usable: list[tuple[tuple[str, int], Mapping[str, Any]]] = []
    skipped: list[str] = []
    for resource in resources:
        if not isinstance(resource, Mapping):
            continue
        rank = _resource_rank(resource)
        label = (
            f"{resource.get('name') or '?'} "
            f"[{resource.get('format') or '?'}]"
        )
        if rank is None or not str(resource.get("url") or "").startswith("https://"):
            skipped.append(label)
            continue
        usable.append((rank, resource))
    if not usable:
        raise PipelineError(
            f"HDX dataset {dataset_id} has no usable shapefile/GeoJSON "
            f"resource; resources seen: {skipped or 'none'}"
        )
    usable.sort(key=lambda item: item[0])
    _rank, chosen = usable[-1]
    url = str(chosen["url"])
    data, _headers = _http_get_bytes(
        url, opener=opener, timeout=timeout, retries=retries, sleep=sleep,
        what=f"HDX boundary resource {chosen.get('name')}",
        max_bytes=MAX_BOUNDARY_BYTES,
    )
    features, parsed_as = parse_boundary_archive(
        data, f"HDX {dataset_id}/{chosen.get('name')}"
    )
    provenance = {
        "source": "hdx",
        "dataset_id": dataset_id,
        "dataset_title": result.get("title"),
        "dataset_version": result.get("version"),
        "dataset_date": result.get("dataset_date"),
        "license_title": result.get("license_title"),
        "resource_name": chosen.get("name"),
        "resource_format": chosen.get("format"),
        "resource_last_modified": chosen.get("last_modified"),
        "resource_url_host": urllib.parse.urlsplit(url).hostname,
        "resource_size_bytes": len(data),
        "resource_sha256": hashlib.sha256(data).hexdigest(),
        "parsed_as": parsed_as,
        "feature_count": len(features),
        "resources_skipped": skipped,
        "attribution": BOUNDARY_ATTRIBUTION,
    }
    return features, provenance


def load_boundaries_file(
    path: Path,
) -> tuple[list[BoundaryFeature], dict[str, Any]]:
    """Local boundary contract: a GeoJSON file or ADM1 zip on disk."""
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise PipelineError(f"cannot read boundaries file {path}: {exc}") from exc
    if len(data) > MAX_BOUNDARY_BYTES:
        raise PipelineError(f"boundaries file {path} exceeds size cap")
    features, parsed_as = parse_boundary_archive(data, path.name)
    provenance = {
        "source": "local_file",
        "file_name": path.name,
        "resource_size_bytes": len(data),
        "resource_sha256": hashlib.sha256(data).hexdigest(),
        "parsed_as": parsed_as,
        "feature_count": len(features),
        "attribution": BOUNDARY_ATTRIBUTION,
        "note": "Local file supplied via --boundaries-file; its origin "
        "and licence are the operator's responsibility to document.",
    }
    return features, provenance


# --- Matching features to the 14 reference governorates ---------------------

_ARABIC_FOLD = str.maketrans(
    {"إ": "ا", "أ": "ا", "آ": "ا", "ة": "ه", "ى": "ي", "ؤ": "و", "ئ": "ي"}
)
_NAME_PREFIXES = {"al", "ar", "as", "ad", "ash", "az", "an", "at"}


def normalize_name(value: Any) -> str:
    """Fold a governorate name for matching (not for display)."""
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.translate(_ARABIC_FOLD).replace("ـ", "")
    text = re.sub(r"[^0-9a-z\u0600-\u06ff]+", " ", text.lower()).strip()
    tokens = text.split()
    if tokens and tokens[0] in _NAME_PREFIXES and len(tokens) > 1:
        tokens = tokens[1:]
    return "".join(tokens)


def _pcode_legacy_index(value: Any) -> Optional[int]:
    """SY01 / SYR.001 / SYR001 -> 1; anything else -> None."""
    text = str(value or "").strip().upper()
    match = re.fullmatch(r"SYR?\.?0*(\d{1,2})", text)
    if not match:
        return None
    index = int(match.group(1))
    return index if 1 <= index <= 14 else None


def match_governorates(
    features: Sequence[BoundaryFeature], refs: Sequence[GovernorateRef]
) -> list[MatchedGovernorate]:
    """Match boundary features to references; exact 14 or explicit failure."""
    if len(features) != len(refs):
        raise PipelineError(
            f"boundary layer has {len(features)} ADM1 features, expected "
            f"{len(refs)} governorates; wrong layer or changed COD-AB "
            "structure -- investigate before ingesting"
        )
    by_pcode = {r.pcode_legacy: r for r in refs}
    by_iso = {r.iso3166_2.upper(): r for r in refs}
    by_name: dict[str, GovernorateRef] = {}
    for ref in refs:
        for alias in (ref.name_en, ref.name_en_iso, ref.name_ar):
            by_name.setdefault(normalize_name(alias), ref)

    matched: dict[str, MatchedGovernorate] = {}
    problems: list[str] = []
    for feature in features:
        props = feature.properties
        pcode_raw = _prop(
            props, ("adm1_pcode", "pcode", "adm1_code", "code")
        )
        name_en = _prop(
            props, ("adm1_name", "adm1_en", "name_en", "name", "adm1_name_en")
        )
        name_ar = _prop(
            props, ("adm1_name1", "adm1_ar", "name_ar", "adm1_name_ar")
        )
        ref: Optional[GovernorateRef] = None
        matched_by = ""
        index = _pcode_legacy_index(pcode_raw)
        if index is not None:
            ref = by_pcode.get(f"SY{index:02d}")
            matched_by = f"pcode:{pcode_raw}"
        if ref is None and pcode_raw and str(pcode_raw).upper() in by_iso:
            ref = by_iso[str(pcode_raw).upper()]
            matched_by = f"iso3166_2:{pcode_raw}"
        if ref is None:
            for candidate_name in (name_en, name_ar):
                key = normalize_name(candidate_name)
                if key and key in by_name:
                    ref = by_name[key]
                    matched_by = f"name:{candidate_name}"
                    break
        label = (
            f"pcode={pcode_raw!r} name_en={name_en!r} name_ar={name_ar!r}"
        )
        if ref is None:
            problems.append(f"unmatched boundary feature ({label})")
            continue
        if ref.iso3166_2 in matched:
            problems.append(
                f"duplicate boundary feature for {ref.name_en} ({label})"
            )
            continue
        # Cross-check: a pcode match whose name clearly belongs to a
        # different governorate means the join keys disagree -- fail
        # rather than silently trusting one of them.
        if matched_by.startswith("pcode:"):
            for candidate_name in (name_en, name_ar):
                key = normalize_name(candidate_name)
                other = by_name.get(key) if key else None
                if other is not None and other.iso3166_2 != ref.iso3166_2:
                    problems.append(
                        f"pcode/name disagreement ({label}): pcode maps to "
                        f"{ref.name_en} but name maps to {other.name_en}"
                    )
                    ref = None
                    break
            if ref is None:
                continue
        matched[ref.iso3166_2] = MatchedGovernorate(
            ref=ref,
            rings=feature.rings,
            matched_by=matched_by,
            source_pcode=str(pcode_raw) if pcode_raw is not None else None,
            source_name_en=str(name_en) if name_en is not None else None,
            source_name_ar=str(name_ar) if name_ar is not None else None,
        )
    missing = [r.name_en for r in refs if r.iso3166_2 not in matched]
    if problems or missing:
        details = problems + (
            [f"no boundary feature for: {', '.join(missing)}"] if missing else []
        )
        raise PipelineError(
            "boundary/governorate matching failed: " + "; ".join(details)
        )
    return [matched[r.iso3166_2] for r in refs]


# ---------------------------------------------------------------------------
# Raster reading (HDF5 via black_marble; injectable for offline tests)
# ---------------------------------------------------------------------------


@dataclass
class TileData:
    radiance: bm.RasterGrid  # unmasked; QA applied during aggregation
    quality: tuple[tuple[Optional[int], ...], ...]
    num: Optional[bm.RasterGrid]
    metadata: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


# reader(path, layer, bbox) -> TileData
TileReader = Callable[[Path, str, bm.BBox], TileData]


def hdf5_tile_reader(
    path: Path,
    layer: str,
    bbox: bm.BBox,
    *,
    allow_assumed_layer_metadata: bool = False,
) -> TileData:
    """Read radiance + QA + Num for one granule window via h5py.

    Radiance is read *unmasked* (``keep_quality=None``) because the
    aggregator classifies every pixel itself (QA 0/1/2/other,
    negative, fill) and reports area shares for each class.
    """
    companions = bm.companion_layers(layer)
    try:
        main = bm.read_hdf5_tile(
            path, layer=layer, bbox=bbox, keep_quality=None
        )
        num_result = bm.read_hdf5_tile(
            path,
            layer=companions["num"],
            bbox=bbox,
            quality_layer=None,
            keep_quality=None,
        )
    except ImportError as exc:
        raise PipelineError(
            f"cannot read {path.name}: {exc} Install h5py in the "
            "ingest environment (docs/workflows/monthly-refresh.yml)."
        ) from exc
    except (KeyError, ValueError, OSError) as exc:
        raise PipelineError(f"cannot read {path.name}: {exc}") from exc
    if main.quality is None:
        raise PipelineError(f"{path.name}: quality layer missing")
    metadata = {
        "product": main.metadata.product,
        "tile_h": main.metadata.tile_h,
        "tile_v": main.metadata.tile_v,
        "collection": main.metadata.collection,
        "layer_path": main.layer_metadata.path,
        "layer_dtype": main.layer_metadata.dtype,
        "layer_shape": (
            list(main.layer_metadata.shape)
            if main.layer_metadata.shape
            else None
        ),
        "scale_factor": main.layer_metadata.scale_factor,
        "offset": main.layer_metadata.offset,
        "fill_value": main.layer_metadata.fill_value,
        "units": main.layer_metadata.units,
        "num_layer_path": num_result.layer_metadata.path,
        "num_scale_factor": num_result.layer_metadata.scale_factor,
        "num_fill_value": num_result.layer_metadata.fill_value,
    }
    assumed = [
        w for w in (
            *main.layer_metadata.warnings,
            *num_result.layer_metadata.warnings,
        )
        if "assuming" in w and ("scale_factor" in w or "_FillValue" in w)
    ]
    if assumed and not allow_assumed_layer_metadata:
        raise PipelineError(
            f"{path.name}: layer scale/fill attributes are assumed, not "
            f"read from the file ({'; '.join(assumed)}). Verify against "
            "the real granule (docs/processing.md) and only then re-run "
            "with --allow-assumed-layer-metadata; a wrong scale would "
            "silently rescale every published value."
        )
    warnings = list(main.metadata.warnings)
    warnings.extend(
        f"layer metadata: {w}" for w in main.layer_metadata.warnings
    )
    warnings.extend(
        f"num layer metadata: {w}" for w in num_result.layer_metadata.warnings
    )
    return TileData(
        radiance=main.grid,
        quality=main.quality,
        num=num_result.grid,
        metadata=metadata,
        warnings=warnings,
    )


def _quality_grid(tile: TileData, layer: str) -> bm.RasterGrid:
    data = tuple(
        tuple(float(v) if v is not None else None for v in row)
        for row in tile.quality
    )
    return bm.RasterGrid(
        data=data, bbox=tile.radiance.bbox, layer=f"{layer}_Quality"
    )


def mosaic_tiles_data(
    tiles: Sequence[TileData], layer: str
) -> tuple[bm.RasterGrid, bm.RasterGrid, Optional[bm.RasterGrid]]:
    """Mosaic + clip radiance/quality/num; all three must align exactly."""
    if not tiles:
        raise PipelineError("no tiles to mosaic")
    try:
        radiance = bm.clip_to_bbox(
            bm.mosaic_tiles([t.radiance for t in tiles], overlap="error"),
            PIPELINE_BBOX,
        )
        quality = bm.clip_to_bbox(
            bm.mosaic_tiles(
                [_quality_grid(t, layer) for t in tiles], overlap="error"
            ),
            PIPELINE_BBOX,
        )
        num: Optional[bm.RasterGrid] = None
        if all(t.num is not None for t in tiles):
            num = bm.clip_to_bbox(
                bm.mosaic_tiles(
                    [t.num for t in tiles if t.num is not None],
                    overlap="error",
                ),
                PIPELINE_BBOX,
            )
    except ValueError as exc:
        raise PipelineError(f"tile mosaic/clip failed: {exc}") from exc
    for name, grid in (("quality", quality), ("num", num)):
        if grid is not None and (
            grid.rows != radiance.rows
            or grid.cols != radiance.cols
            or grid.bbox != radiance.bbox
        ):
            raise PipelineError(
                f"{name} grid does not align with radiance grid "
                f"({grid.rows}x{grid.cols} {grid.bbox} vs "
                f"{radiance.rows}x{radiance.cols} {radiance.bbox})"
            )
    return radiance, quality, num



# ---------------------------------------------------------------------------
# Gas-flare reference (frozen OGIM extract) + mask construction
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FlareReference:
    """Verified frozen flare site list; ``points`` are (lat, lon)."""

    points: tuple[tuple[float, float], ...]
    meta: dict[str, Any]


@dataclass(frozen=True)
class FlareMask:
    """Masked grid cells at the primary radius + every sensitivity radius.

    ``cells_by_radius`` maps each sensitivity radius to the set of
    (row, col) cells whose centres lie within it; ``primary_cells`` is
    the 5 km set actually excluded from the headline aggregates. The
    sets are nested (larger radius supersets smaller) by construction.
    """

    reference: FlareReference
    radius_km: float
    primary_cells: frozenset
    cells_by_radius: dict[float, frozenset]

    def summary(self) -> dict[str, Any]:
        return {
            "applied": True,
            "radius_km": self.radius_km,
            "sensitivity_radii_km": list(FLARE_SENSITIVITY_RADII_KM),
            "rule": FLARE_MASK_RULE,
            "reference": self.reference.meta,
            "masked_cells_in_grid_by_radius": {
                ("%g" % radius): len(cells)
                for radius, cells in sorted(self.cells_by_radius.items())
            },
        }


def _default_flares_provenance_path(flares_path: Path) -> Path:
    name = flares_path.name
    if name.endswith(".geojson"):
        name = name[: -len(".geojson")] + ".provenance.json"
    else:
        name = name + ".provenance.json"
    return flares_path.with_name(name)


def load_flare_reference(
    flares_path: Path,
    provenance_path: Optional[Path] = None,
) -> FlareReference:
    """Load and verify the frozen flare reference, failing closed.

    Every check must pass or the run stops with :class:`PipelineError`
    before any network/download: the GeoJSON exists, is a non-empty
    FeatureCollection of Point features with finite in-range
    coordinates and unique ``ogim_id`` values; the provenance file
    exists and its recorded output SHA-256, feature count and source
    license (CC BY 4.0) match the GeoJSON actually on disk. An empty
    or swapped site list must never silently produce an unmasked
    series labelled ``flare_masked=true``.
    """
    provenance_path = provenance_path or _default_flares_provenance_path(
        flares_path
    )
    try:
        raw = flares_path.read_bytes()
    except OSError as exc:
        raise PipelineError(
            f"cannot read flare reference {flares_path}: {exc}; "
            "gas-flare masking is mandatory and has no unmasked "
            "fallback (failing closed)"
        ) from exc
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PipelineError(
            f"flare reference {flares_path} is not valid GeoJSON JSON: {exc}"
        ) from exc
    if not isinstance(payload, Mapping) or payload.get("type") != "FeatureCollection":
        raise PipelineError(
            f"flare reference {flares_path}: expected a GeoJSON "
            f"FeatureCollection, got type="
            f"{payload.get('type') if isinstance(payload, Mapping) else type(payload).__name__!r}"
        )
    features = payload.get("features")
    if not isinstance(features, list) or not features:
        raise PipelineError(
            f"flare reference {flares_path}: features list is empty or "
            "missing; refusing to build an unmasked flare mask"
        )
    points: list[tuple[float, float]] = []
    ogim_ids: list[Any] = []
    by_country: dict[str, int] = {}
    for index, feature in enumerate(features):
        what = f"flare reference {flares_path.name} feature {index}"
        if not isinstance(feature, Mapping):
            raise PipelineError(f"{what}: not an object")
        geometry = feature.get("geometry")
        if not isinstance(geometry, Mapping) or geometry.get("type") != "Point":
            raise PipelineError(f"{what}: geometry must be a Point")
        coords = geometry.get("coordinates")
        if (
            not isinstance(coords, (list, tuple))
            or len(coords) < 2
            or any(
                isinstance(c, bool) or not isinstance(c, (int, float))
                for c in coords[:2]
            )
        ):
            raise PipelineError(f"{what}: malformed coordinates {coords!r}")
        lon, lat = float(coords[0]), float(coords[1])
        if not (math.isfinite(lon) and math.isfinite(lat)):
            raise PipelineError(f"{what}: non-finite coordinates {coords!r}")
        if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
            raise PipelineError(
                f"{what}: coordinates out of lon/lat range {coords!r}; "
                "the reference must be WGS84 (EPSG:4326) [lon, lat]"
            )
        properties = feature.get("properties")
        if not isinstance(properties, Mapping):
            raise PipelineError(f"{what}: properties must be an object")
        ogim_id = properties.get("ogim_id")
        if isinstance(ogim_id, bool) or not isinstance(ogim_id, int):
            raise PipelineError(
                f"{what}: properties.ogim_id must be an int, got {ogim_id!r}"
            )
        ogim_ids.append(ogim_id)
        country = properties.get("country")
        if not isinstance(country, str) or not country:
            raise PipelineError(
                f"{what}: properties.country must be a non-empty string"
            )
        by_country[country] = by_country.get(country, 0) + 1
        points.append((lat, lon))
    if len(set(ogim_ids)) != len(ogim_ids):
        raise PipelineError(
            f"flare reference {flares_path}: duplicate ogim_id values; "
            "the frozen extract must be deduplicated (see provenance)"
        )

    # Provenance cross-check: the committed provenance must describe
    # exactly the bytes on disk, or the reference was swapped/corrupted.
    try:
        provenance_raw = provenance_path.read_bytes()
        provenance = json.loads(provenance_raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PipelineError(
            f"cannot read flare provenance {provenance_path}: {exc}; "
            "the frozen reference is unverifiable (failing closed)"
        ) from exc
    if not isinstance(provenance, Mapping):
        raise PipelineError(f"flare provenance {provenance_path} is not an object")
    sha256 = hashlib.sha256(raw).hexdigest()
    recorded_sha = (provenance.get("output") or {}).get("sha256")
    if recorded_sha != sha256:
        raise PipelineError(
            f"flare reference {flares_path.name} SHA-256 {sha256} != "
            f"provenance-recorded {recorded_sha!r}; the frozen site "
            "list changed without a new documented series version "
            "(failing closed)"
        )
    recorded_count = (provenance.get("counts") or {}).get("features_total")
    if recorded_count != len(points):
        raise PipelineError(
            f"flare reference has {len(points)} features but provenance "
            f"records {recorded_count!r} (failing closed)"
        )
    source = provenance.get("source") or {}
    if source.get("license") != "CC BY 4.0":
        raise PipelineError(
            f"flare provenance license is {source.get('license')!r}, "
            "expected 'CC BY 4.0' (failing closed)"
        )
    for field_name in ("name", "version", "doi", "attribution"):
        if not source.get(field_name):
            raise PipelineError(
                f"flare provenance source.{field_name} is missing; "
                "attribution must travel with the mask (failing closed)"
            )
    meta = {
        "reference_file": flares_path.name,
        "reference_sha256": sha256,
        "reference_size_bytes": len(raw),
        "provenance_file": provenance_path.name,
        "provenance_sha256": hashlib.sha256(provenance_raw).hexdigest(),
        "site_count": len(points),
        "sites_by_country": dict(sorted(by_country.items())),
        "mask_definition": "constant all-years union of every site in "
        "the extract (incl. neighbour-country sites inside the "
        "expanded Syria bbox, so border contamination is masked; "
        "they are not counted as Syrian sites)",
        "source": {
            "name": source.get("name"),
            "version": source.get("version"),
            "doi": source.get("doi"),
            "license": source.get("license"),
            "attribution": source.get("attribution"),
            "upstream_flare_source": source.get("upstream_flare_source"),
        },
    }
    return FlareReference(points=tuple(points), meta=meta)


def build_flare_mask(grid: bm.RasterGrid, reference: FlareReference) -> FlareMask:
    """Masked cells per sensitivity radius on the mosaicked grid.

    Uses :func:`quality.flare_mask_cells` (windowed, exact haversine
    membership, pixel-centre inclusive rule). Sites outside the grid
    still mask edge cells within the radius.
    """
    cells_by_radius: dict[float, frozenset] = {}
    for radius in FLARE_SENSITIVITY_RADII_KM:
        try:
            cells = quality_mod.flare_mask_cells(
                grid.rows,
                grid.cols,
                grid.bbox.west,
                grid.bbox.north,
                grid.dx,
                grid.dy,
                reference.points,
                radius_km=radius,
            )
        except ValueError as exc:
            raise PipelineError(f"flare mask construction failed: {exc}") from exc
        cells_by_radius[float(radius)] = frozenset(cells)
    return FlareMask(
        reference=reference,
        radius_km=FLARE_RADIUS_KM,
        primary_cells=cells_by_radius[FLARE_RADIUS_KM],
        cells_by_radius=cells_by_radius,
    )


# ---------------------------------------------------------------------------
# Fractional zonal weights (supersampled scanline rasterisation)
# ---------------------------------------------------------------------------


def pixel_area_km2(grid: bm.RasterGrid, row: int) -> float:
    """Exact spherical area of one pixel in ``row``."""
    lat_north = math.radians(grid.bbox.north - row * grid.dy)
    lat_south = math.radians(grid.bbox.north - (row + 1) * grid.dy)
    return (
        EARTH_RADIUS_KM**2
        * math.radians(grid.dx)
        * (math.sin(lat_north) - math.sin(lat_south))
    )


def rasterize_weights(
    governorates: Sequence[MatchedGovernorate],
    grid: bm.RasterGrid,
    supersample: int,
) -> tuple[dict[tuple[int, int], dict[int, float]], dict[str, int]]:
    """Fractional pixel weights per governorate.

    Each pixel is split into ``supersample`` x ``supersample``
    subpixels; a subpixel belongs to a governorate when its centre is
    inside the polygon (even-odd scanline fill, so holes subtract and
    multi-part polygons add). Weight = owned subpixels / S^2, the
    fractional-area weight ``w_i`` of docs/methodology.md 3.1 -- not a
    pixel-centre rule. Overlapping governorates: the earlier one in
    reference order wins the subpixel and the overlap is counted and
    reported, never double-counted into the national total.

    Returns ``({(row, col): {gov_index: weight}}, stats)``.
    """
    rows, cols = grid.rows, grid.cols
    sub_rows, sub_cols = rows * supersample, cols * supersample
    sub_dx = grid.bbox.width / sub_cols
    sub_dy = grid.bbox.height / sub_rows
    west, north = grid.bbox.west, grid.bbox.north

    # Bucket scanline intersections per governorate per sub-row. Edges
    # are bucketed by the sub-rows they cross, so detailed COD-AB
    # geometry (tens of thousands of short segments) stays cheap.
    intersections: list[dict[int, list[float]]] = []
    for gov in governorates:
        per_row: dict[int, list[float]] = {}
        for ring in gov.rings:
            for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
                if y1 == y2:
                    continue
                y_lo, y_hi = (y1, y2) if y1 < y2 else (y2, y1)
                # Sub-row centres lat = north - (sr + 0.5) * sub_dy must
                # satisfy y_lo <= lat < y_hi (half-open: shared vertices
                # are counted exactly once).
                sr_first = math.floor((north - y_hi) / sub_dy - 0.5) + 1
                sr_last = math.floor((north - y_lo) / sub_dy - 0.5)
                sr_first = max(0, sr_first)
                sr_last = min(sub_rows - 1, sr_last)
                for sr in range(sr_first, sr_last + 1):
                    lat = north - (sr + 0.5) * sub_dy
                    if y_lo <= lat < y_hi:
                        x = x1 + (lat - y1) * (x2 - x1) / (y2 - y1)
                        per_row.setdefault(sr, []).append(x)
        intersections.append(per_row)

    weights: dict[tuple[int, int], dict[int, float]] = {}
    overlap_subpixels = 0
    assigned_subpixels = 0
    inv_sub_area = 1.0 / (supersample * supersample)

    for sr in range(sub_rows):
        spans: list[tuple[int, int, int]] = []  # (gov_index, sc0, sc1)
        for gov_index, per_row in enumerate(intersections):
            xs = per_row.get(sr)
            if not xs:
                continue
            xs.sort()
            if len(xs) % 2 != 0:
                raise PipelineError(
                    f"governorate {governorates[gov_index].ref.name_en}: "
                    f"odd scanline intersection count ({len(xs)}) on "
                    f"sub-row {sr}; boundary ring is likely broken -- "
                    "refusing to aggregate over suspect geometry"
                )
            for i in range(0, len(xs), 2):
                x_left, x_right = xs[i], xs[i + 1]
                if x_right <= x_left:
                    continue
                sc0 = math.ceil((x_left - west) / sub_dx - 0.5)
                sc1 = math.ceil((x_right - west) / sub_dx - 0.5)
                sc0 = max(0, sc0)
                sc1 = min(sub_cols, sc1)
                if sc1 > sc0:
                    spans.append((gov_index, sc0, sc1))
        if not spans:
            continue
        # Sweep segments between span edges; earliest governorate in
        # reference order wins overlaps (counted, never double-counted).
        critical = sorted({p for _g, a, b in spans for p in (a, b)})
        row = sr // supersample
        for seg_start, seg_end in zip(critical, critical[1:]):
            covering = [
                g for g, a, b in spans if a <= seg_start and seg_end <= b
            ]
            if not covering:
                continue
            winner = min(covering)
            if len(covering) > 1:
                overlap_subpixels += seg_end - seg_start
            assigned_subpixels += seg_end - seg_start
            col = seg_start // supersample
            last_col = (seg_end - 1) // supersample
            while col <= last_col:
                cell_start = max(seg_start, col * supersample)
                cell_end = min(seg_end, (col + 1) * supersample)
                key = (row, col)
                entry = weights.get(key)
                if entry is None:
                    entry = weights[key] = {}
                entry[winner] = entry.get(winner, 0.0) + (
                    (cell_end - cell_start) * inv_sub_area
                )
                col += 1

    stats = {
        "assigned_subpixels": assigned_subpixels,
        "overlap_subpixels": overlap_subpixels,
        "weighted_pixels": len(weights),
    }
    return weights, stats


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------


@dataclass
class _Accumulator:
    total_area: float = 0.0
    valid_area: float = 0.0  # QA 0, finite, non-negative
    sol: float = 0.0  # sum(w * A * L) over valid
    sol_incl_qa1: float = 0.0
    area_incl_qa1: float = 0.0
    qa0_invalid_area: float = 0.0  # QA 0 but fill/negative radiance
    negative_area: float = 0.0
    qa1_area: float = 0.0
    qa2_area: float = 0.0
    qa_other_area: float = 0.0  # 255 / missing / unknown QA
    weighted_pixels: float = 0.0
    valid_pixel_entries: int = 0
    lit_area: dict[float, float] = field(default_factory=dict)
    # (value, area weight) pairs: quantiles are area-weighted, and the
    # national accumulator gets one entry per pixel (total weight), so
    # a border pixel split between governorates is never double-counted.
    radiance_values: list[tuple[float, float]] = field(default_factory=list)
    num_values: list[tuple[float, float]] = field(default_factory=list)
    # Gas-flare masked share (primary radius): excluded from every
    # numerator AND denominator above; tracked here so the masked
    # area/SOL shares are reported, never silently dropped. Masked
    # SOL counts QA-0 valid pixels only, like the headline SOL.
    masked_area: float = 0.0
    masked_valid_area: float = 0.0
    masked_sol: float = 0.0
    masked_weighted_pixels: float = 0.0


@dataclass
class _FlareBandAccumulator:
    """One flare-radius band for sensitivity (see _aggregate_impl).

    Band ``i`` holds cells first masked at sensitivity radius ``i``
    (band ``len(radii)`` = never masked even at the widest radius).
    Sensitivity totals at radius ``i`` are cumulative sums over
    bands, so the cell loop stays O(1) per governorate weight.
    """

    area: float = 0.0
    valid_area: float = 0.0  # QA 0, finite, non-negative
    sol: float = 0.0


def _weighted_quantile(
    pairs: Sequence[tuple[float, float]], q: float
) -> Optional[float]:
    """Area-weighted quantile of (value, weight) pairs.

    The value at which cumulative weight first reaches ``q`` of the
    total (lower weighted quantile; q=0.5 is the area-weighted median).
    """
    if not pairs:
        return None
    ordered = sorted(pairs)
    total = sum(w for _v, w in ordered)
    if total <= 0:
        return None
    target = q * total
    cumulative = 0.0
    for value, weight in ordered:
        cumulative += weight
        if cumulative >= target:
            return value
    return ordered[-1][0]


def aggregate(
    radiance: bm.RasterGrid,
    quality: bm.RasterGrid,
    num: Optional[bm.RasterGrid],
    weights: Mapping[tuple[int, int], Mapping[int, float]],
    governorates: Sequence[MatchedGovernorate],
    config: PipelineConfig,
    period: str,
    flare_mask: Optional[FlareMask] = None,
) -> list[dict[str, Any]]:
    """Governorate + national rows for one month (methodology section 3).

    Headline ``sol`` / ``mean_radiance`` / lit areas are withheld
    (``None``) below the low coverage gate; the observed values stay
    visible in ``*_observed`` fields so the gap is auditable, and
    ``status`` says why. Shares of national SOL are all-or-nothing via
    :func:`indicators.governorate_shares`.

    With ``flare_mask`` given, primary-radius (5 km) masked cells are
    excluded from numerator and denominator and rows say
    ``flare_masked=true`` with the masked shares; without it rows say
    ``flare_masked=false`` (library/diagnostic use only --
    :func:`run_monthly` always builds and passes a verified mask).
    """
    rows, _sensitivity = _aggregate_impl(
        radiance, quality, num, weights, governorates, config, period,
        flare_mask=flare_mask,
    )
    return rows


def aggregate_with_flare_sensitivity(
    radiance: bm.RasterGrid,
    quality: bm.RasterGrid,
    num: Optional[bm.RasterGrid],
    weights: Mapping[tuple[int, int], Mapping[int, float]],
    governorates: Sequence[MatchedGovernorate],
    config: PipelineConfig,
    period: str,
    flare_mask: FlareMask,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Rows + per-radius flare sensitivity (national + governorates).

    One sensitivity entry per radius in
    ``FLARE_SENSITIVITY_RADII_KM`` {1.4, 2.5, 5, 10} km, each with
    retained/masked area and SOL under that radius. The 5 km entry
    reproduces the headline rows' denominator/SOL by construction.
    """
    return _aggregate_impl(
        radiance, quality, num, weights, governorates, config, period,
        flare_mask=flare_mask,
    )


def _aggregate_impl(
    radiance: bm.RasterGrid,
    quality: bm.RasterGrid,
    num: Optional[bm.RasterGrid],
    weights: Mapping[tuple[int, int], Mapping[int, float]],
    governorates: Sequence[MatchedGovernorate],
    config: PipelineConfig,
    period: str,
    flare_mask: Optional[FlareMask] = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    accumulators = [_Accumulator() for _ in governorates]
    national = _Accumulator()
    # Flare sensitivity bands: per governorate + national, one
    # accumulator per "first masked at radius i" band (last = never).
    band_count = len(FLARE_SENSITIVITY_RADII_KM) + 1
    gov_bands = [
        [_FlareBandAccumulator() for _ in range(band_count)]
        for _ in governorates
    ]
    national_bands = [_FlareBandAccumulator() for _ in range(band_count)]
    row_areas = [pixel_area_km2(radiance, r) for r in range(radiance.rows)]

    for (row, col), gov_weights in weights.items():
        value = radiance.data[row][col]
        if value is not None and not math.isfinite(value):
            value = None  # inf/NaN radiance is missing, never aggregated
        qa_value = quality.data[row][col]
        # Only integral QA flags are recognised; truncating 0.9 -> 0
        # would fabricate good quality (cf. black_marble._validate_quality).
        qa = (
            int(qa_value)
            if qa_value is not None
            and math.isfinite(qa_value)
            and float(qa_value) == int(qa_value)
            else None
        )
        num_value = num.data[row][col] if num is not None else None
        if num_value is not None and not math.isfinite(num_value):
            num_value = None
        area_per_pixel = row_areas[row]
        total_weight = sum(gov_weights.values())
        # Flare band of this cell: first sensitivity radius masking
        # it, or the last band when no radius does. Primary (5 km)
        # masking is band <= index of FLARE_RADIUS_KM. Without a mask
        # every cell is in the never-masked band.
        if flare_mask is None:
            flare_band = band_count - 1
            primary_masked = False
        else:
            flare_band = band_count - 1
            for band_index, radius in enumerate(FLARE_SENSITIVITY_RADII_KM):
                if (row, col) in flare_mask.cells_by_radius[float(radius)]:
                    flare_band = band_index
                    break
            primary_masked = (row, col) in flare_mask.primary_cells
        valid = qa == 0 and value is not None and value >= 0
        for gov_index, weight in gov_weights.items():
            area = weight * area_per_pixel
            if flare_mask is not None:
                for band_acc in (
                    gov_bands[gov_index][flare_band],
                    national_bands[flare_band],
                ):
                    band_acc.area += area
                    if valid:
                        band_acc.valid_area += area
                        band_acc.sol += area * value  # type: ignore[operator]
            for acc in (accumulators[gov_index], national):
                if primary_masked:
                    # Excluded from numerator AND denominator: no
                    # total/valid area, no SOL, no QA shares, no lit
                    # area, no quantiles. Only the masked-share
                    # accounting below sees this pixel.
                    acc.masked_area += area
                    acc.masked_weighted_pixels += weight
                    if valid:
                        acc.masked_valid_area += area
                        acc.masked_sol += area * value  # type: ignore[operator]
                    continue
                acc.total_area += area
                acc.weighted_pixels += weight
                if qa == 0 and value is not None and value >= 0:
                    acc.valid_area += area
                    acc.sol += area * value
                    acc.sol_incl_qa1 += area * value
                    acc.area_incl_qa1 += area
                    acc.valid_pixel_entries += 1
                    # National quantile weight = whole pixel share once,
                    # not once per governorate the pixel touches.
                    qweight = (
                        area if acc is not national
                        else total_weight * area_per_pixel
                        if gov_index == min(gov_weights) else 0.0
                    )
                    if qweight > 0:
                        acc.radiance_values.append((value, qweight))
                        if num_value is not None and num_value >= 0:
                            acc.num_values.append(
                                (float(num_value), qweight)
                            )
                    for threshold in config.lit_thresholds:
                        if value > threshold:
                            acc.lit_area[threshold] = (
                                acc.lit_area.get(threshold, 0.0) + area
                            )
                elif qa == 0:
                    acc.qa0_invalid_area += area
                    if value is not None and value < 0:
                        acc.negative_area += area
                elif qa == 1:
                    acc.qa1_area += area
                    if value is not None and value >= 0:
                        acc.sol_incl_qa1 += area * value
                        acc.area_incl_qa1 += area
                elif qa == 2:
                    acc.qa2_area += area
                else:
                    acc.qa_other_area += area

    def build_row(
        acc: _Accumulator,
        *,
        level: str,
        ref: Optional[GovernorateRef],
    ) -> dict[str, Any]:
        if acc.total_area <= 0:
            raise PipelineError(
                f"{ref.name_en if ref else 'national'}: zero "
                "unmasked boundary area on the raster grid; "
                "geometry/grid/flare-mask mismatch"
            )
        coverage = acc.valid_area / acc.total_area
        if coverage >= config.min_coverage_main:
            status = "ok"
        elif coverage >= config.min_coverage_low:
            status = "low_quality"
        else:
            status = "missing_coverage"
        publish = status != "missing_coverage" and acc.valid_area > 0
        sol_observed = acc.sol if acc.valid_area > 0 else None
        mean_observed = (
            acc.sol / acc.valid_area if acc.valid_area > 0 else None
        )
        ordered = acc.radiance_values
        row: dict[str, Any] = {
            "period": period,
            "product": config.product,
            "layer": config.layer,
            "layer_role": layer_role(config.layer),
            "level": level,
            "iso3166_2": ref.iso3166_2 if ref else "SY",
            "pcode_legacy": ref.pcode_legacy if ref else None,
            "name_ar": ref.name_ar if ref else "سوريا",
            "name_en": ref.name_en if ref else "Syria",
            "status": status,
            "coverage_share": coverage,
            "total_area_post_mask_km2": acc.total_area,
            "valid_area_km2": acc.valid_area,
            "sol": sol_observed if publish else None,
            "sol_observed": sol_observed,
            "mean_radiance": mean_observed if publish else None,
            "mean_radiance_observed": mean_observed,
            # Area-weighted quantiles over valid pixels (not pixel-count
            # medians: border pixels carry fractional area).
            "median_radiance_valid": _weighted_quantile(ordered, 0.5),
            "p95_radiance_valid": _weighted_quantile(ordered, 0.95),
            # Sensitivity sums obey the same coverage withholding as the
            # headline; observed copies stay for audit.
            "sol_incl_qa1_sensitivity": (
                acc.sol_incl_qa1
                if publish and acc.area_incl_qa1 > 0 else None
            ),
            "sol_incl_qa1_sensitivity_observed": (
                acc.sol_incl_qa1 if acc.area_incl_qa1 > 0 else None
            ),
            "mean_incl_qa1_sensitivity": (
                acc.sol_incl_qa1 / acc.area_incl_qa1
                if publish and acc.area_incl_qa1 > 0
                else None
            ),
            "qa0_valid_share": coverage,
            "qa0_invalid_share": acc.qa0_invalid_area / acc.total_area,
            "negative_radiance_share": acc.negative_area / acc.total_area,
            "qa1_poor_share": acc.qa1_area / acc.total_area,
            "qa2_gap_filled_share": acc.qa2_area / acc.total_area,
            "qa_other_share": acc.qa_other_area / acc.total_area,
            "median_num_obs_valid": _weighted_quantile(
                acc.num_values, 0.5
            ),
            "mean_num_obs_valid": (
                sum(v * w for v, w in acc.num_values)
                / sum(w for _v, w in acc.num_values)
                if acc.num_values else None
            ),
            "weighted_pixel_count": acc.weighted_pixels,
            "valid_pixel_entries": acc.valid_pixel_entries,
            "share_of_national_sol": None,  # filled below
            # True only when a verified flare mask was actually
            # applied in this aggregation (run_monthly always does
            # and fails if it excluded no governorate pixel).
            "flare_masked": flare_mask is not None,
            "flare_mask_radius_km": (
                flare_mask.radius_km if flare_mask is not None else None
            ),
            # Masked shares are of the pre-mask total (retained +
            # masked), so they read as "share removed by the mask";
            # total_area_post_mask_km2 itself is the post-mask denominator.
            "flare_masked_area_km2": acc.masked_area,
            "flare_masked_area_share": (
                acc.masked_area / (acc.total_area + acc.masked_area)
                if (acc.total_area + acc.masked_area) > 0 else None
            ),
            "flare_masked_valid_area_km2": acc.masked_valid_area,
            "flare_masked_sol_observed": (
                acc.masked_sol if acc.masked_valid_area > 0 else None
            ),
            "flare_masked_sol_share": (
                acc.masked_sol / (acc.sol + acc.masked_sol)
                if (acc.sol + acc.masked_sol) > 0 else None
            ),
            "flare_masked_weighted_pixel_count": acc.masked_weighted_pixels,
            # Exact-zero masked SOL is data, not missingness: masked
            # SOL sums area*value over QA-0 valid (value >= 0) pixels
            # with positive area weights, so 0.0 with valid masked
            # area > 0 means every such pixel's radiance is exactly
            # 0 (e.g. Ar-Raqqa 2026-10/11: 146.75 km2 masked, all
            # valid, SOL 0.0, while the 10 km sensitivity ring is
            # non-zero). Null -- not 0.0 -- means no valid masked
            # area at all. Flag it so consumers never read the zero
            # as a dropped/failed aggregation.
            "flare_masked_sol_zero_valid": bool(
                acc.masked_valid_area > 0 and acc.masked_sol == 0.0
            ),
            # Methodology 4.3 headline needs BOTH >=90% area coverage
            # AND >=95% reference-lit coverage, on a flare-masked
            # series. The flare mask now exists; the reference-lit
            # gate does not, so no row is headline-eligible however
            # good its area coverage looks; status "ok" means
            # area-coverage-ok only.
            "headline_eligible": False,
            "headline_blockers": (
                []
                if flare_mask is not None
                else ["flare_mask_not_applied"]
            ) + ["reference_lit_coverage_not_evaluated"],
            # Row-level label travels with every row (CSV included):
            # status="ok" is coverage-only and must never be read as
            # headline eligibility. sol null => withheld, never zero.
            "headline_status": (
                "withheld" if not publish
                else "provisional_not_headline_eligible"
            ),
            "sol_unit": "nW cm-2 sr-1 * km2",
            "mean_radiance_unit": "nW cm-2 sr-1",
        }
        for threshold in config.lit_thresholds:
            token = ("%g" % threshold).replace(".", "_")
            lit = acc.lit_area.get(threshold, 0.0)
            row[f"lit_area_km2_gt_{token}"] = lit if publish else None
            row[f"lit_area_km2_gt_{token}_observed"] = (
                lit if acc.valid_area > 0 else None
            )
            row[f"lit_share_of_valid_gt_{token}"] = (
                lit / acc.valid_area if publish else None
            )
        return row

    gov_rows = [
        build_row(acc, level="governorate", ref=gov.ref)
        for acc, gov in zip(accumulators, governorates)
    ]
    national_row = build_row(national, level="national", ref=None)

    if config.expected_total_area_km2 is not None:
        # Sanity range is on the pre-mask governorate area (retained
        # + flare-masked): the mask must not shrink Syria itself.
        low, high = config.expected_total_area_km2
        pre_mask_area = national.total_area + national.masked_area
        if not low <= pre_mask_area <= high:
            raise PipelineError(
                f"summed governorate area {pre_mask_area:,.0f} km2 "
                f"(pre-flare-mask) is outside the sanity range "
                f"[{low:,.0f}, {high:,.0f}] km2; boundary geometry or "
                "grid is wrong -- refusing to publish aggregates"
            )
    shares = indicators.governorate_shares(
        {row["iso3166_2"]: row["sol"] for row in gov_rows}
    )
    for row in gov_rows:
        row["share_of_national_sol"] = shares[row["iso3166_2"]]
    national_row["share_of_national_sol"] = (
        1.0 if national_row["sol"] is not None else None
    )

    # Sensitivity per radius from cumulative bands: retained bands
    # are those first masked above the radius; masked bands are the
    # rest. Same QA-0 valid definition and coverage withholding as
    # the headline rows (sol/mean withheld below the low gate,
    # *_observed always present for audit).
    def sensitivity_entry(bands: list[_FlareBandAccumulator], radius_index: int):
        retained = bands[radius_index + 1:]
        masked = bands[: radius_index + 1]
        total_area = sum(b.area for b in retained)
        valid_area = sum(b.valid_area for b in retained)
        sol = sum(b.sol for b in retained)
        masked_area = sum(b.area for b in masked)
        masked_valid_area = sum(b.valid_area for b in masked)
        masked_sol = sum(b.sol for b in masked)
        coverage = valid_area / total_area if total_area > 0 else None
        publish = (
            coverage is not None
            and coverage >= config.min_coverage_low
            and valid_area > 0
        )
        return {
            "total_area_post_mask_km2": total_area,
            "valid_area_km2": valid_area,
            "coverage_share": coverage,
            "sol": sol if publish else None,
            "sol_observed": sol if valid_area > 0 else None,
            "mean_radiance": (
                sol / valid_area if publish else None
            ),
            "mean_radiance_observed": (
                sol / valid_area if valid_area > 0 else None
            ),
            "flare_masked_area_km2": masked_area,
            "flare_masked_area_share": (
                masked_area / (total_area + masked_area)
                if (total_area + masked_area) > 0 else None
            ),
            "flare_masked_valid_area_km2": masked_valid_area,
            "flare_masked_sol_observed": (
                masked_sol if masked_valid_area > 0 else None
            ),
            "flare_masked_sol_share": (
                masked_sol / (sol + masked_sol)
                if (sol + masked_sol) > 0 else None
            ),
            # Same exact-zero semantics as the headline rows.
            "flare_masked_sol_zero_valid": bool(
                masked_valid_area > 0 and masked_sol == 0.0
            ),
        }

    sensitivity: list[dict[str, Any]] = []
    if flare_mask is not None:
        for radius_index, radius in enumerate(FLARE_SENSITIVITY_RADII_KM):
            sensitivity.append({
                "radius_km": float(radius),
                "is_primary": float(radius) == flare_mask.radius_km,
                "national": sensitivity_entry(national_bands, radius_index),
                "governorates": [
                    {
                        "iso3166_2": gov.ref.iso3166_2,
                        "name_en": gov.ref.name_en,
                        **sensitivity_entry(gov_bands[i], radius_index),
                    }
                    for i, gov in enumerate(governorates)
                ],
            })
    return [national_row, *gov_rows], sensitivity


# ---------------------------------------------------------------------------
# Outputs: CSV / JSON aggregates + provenance + SHA-256 run manifest
# ---------------------------------------------------------------------------


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="")
    os.replace(tmp, path)


def _csv_text(rows: Sequence[Mapping[str, Any]]) -> str:
    if not rows:
        raise PipelineError("no aggregate rows to write")
    # Union of keys in first-seen order: series.csv spans months whose
    # aggregate rows may come from older schema versions (backfill);
    # a column present in any month must not crash or be dropped.
    columns: list[str] = []
    for row in rows:
        for key in row:
            if key not in columns:
                columns.append(key)
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow(
            {
                key: ("" if row.get(key) is None else row.get(key))
                for key in columns
            }
        )
    return buffer.getvalue()


def _output_paths(config: PipelineConfig, period: str) -> dict[str, Path]:
    stem = f"{period}_{config.product}_{config.layer}"
    monthly = config.out_dir / "monthly"
    return {
        "csv": monthly / f"{stem}_governorates.csv",
        "json": monthly / f"{stem}_governorates.json",
        "provenance": monthly / f"{stem}_provenance.json",
        "manifest": monthly / f"{stem}_manifest.json",
    }


def _code_sha256() -> str:
    try:
        return manifest_mod.sha256_file(Path(__file__).resolve())
    except Exception:
        return "unavailable"



def _ring_centroid(ring: Sequence[tuple[float, float]]) -> tuple[float, float]:
    """Shoelace centroid of a ring; bbox centre fallback if degenerate."""
    area2 = cx = cy = 0.0
    pts = list(ring)
    for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]):
        cross = x1 * y2 - x2 * y1
        area2 += cross
        cx += (x1 + x2) * cross
        cy += (y1 + y2) * cross
    if abs(area2) < 1e-12:
        xs = [q[0] for q in pts]
        ys = [q[1] for q in pts]
        return (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    return cx / (3 * area2), cy / (3 * area2)


def _point_in_ring(point: tuple[float, float], ring: Ring) -> bool:
    x, y = point
    inside = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
        if (y1 > y) != (y2 > y):
            if x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
                inside = not inside
    return inside


def _geojson_geometry(rings: Sequence[Ring]) -> dict[str, Any]:
    """Rebuild Polygon/MultiPolygon grouping from flattened rings.

    Boundary parsing flattens outer rings and holes into one list
    (even-odd rasterisation does not need the grouping), but GeoJSON
    does: emitting every ring as its own polygon would turn holes
    (e.g. an enclave) into filled land on the map.  A ring contained
    by an odd number of other rings is a hole of the smallest outer
    ring containing it; even depth means an outer ring.
    """
    usable = [r for r in rings if len(r) >= 4]
    if not usable:
        raise PipelineError("governorate has no usable boundary ring")
    def ring_area(ring: Ring) -> float:
        return abs(sum(
            x1 * y2 - x2 * y1
            for (x1, y1), (x2, y2) in zip(ring, ring[1:])
        )) / 2.0
    outers: list[Ring] = []
    holes: list[Ring] = []
    for ring in usable:
        depth = sum(
            1 for other in usable
            if other is not ring and _point_in_ring(ring[0], other)
        )
        (holes if depth % 2 else outers).append(ring)
    if not outers:
        raise PipelineError("boundary rings have no outer ring")
    polygons: list[list[Ring]] = [[outer] for outer in outers]
    for hole in holes:
        containers = [
            poly for poly in polygons
            if _point_in_ring(hole[0], poly[0])
        ]
        if not containers:
            raise PipelineError("boundary hole ring has no outer ring")
        min(containers, key=lambda poly: ring_area(poly[0])).append(hole)
    def rounded(ring: Ring) -> list[list[float]]:
        pts = [[round(float(x), 5), round(float(y), 5)] for x, y in ring]
        if pts and pts[0] != pts[-1]:
            pts.append(list(pts[0]))
        return pts
    coords = [[rounded(r) for r in poly] for poly in polygons]
    if len(coords) == 1:
        return {"type": "Polygon", "coordinates": coords[0]}
    return {"type": "MultiPolygon", "coordinates": coords}


def _headline_fields(period: str, rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Unified top-level schema aliases for validators/consumers.

    Canonical field is ``period`` (YYYY-MM); ``month`` is its exact alias
    and ``index`` is the national headline SOL (null when withheld by
    coverage gates, never zero-filled). One definition, used by both
    the aggregates document and site/data/latest.json, so the pipeline
    and the workflow's Validate outputs step cannot drift apart.
    """
    national = next((r for r in rows if r.get("level") == "national"), None)
    # Headline gate (methodology 4.3): a published index whose row is
    # not headline_eligible is a PROVISIONAL aggregate, never a
    # headline. Label it at the top level so no consumer (site,
    # validator, downstream join) can present it as the headline by
    # reading `index` alone. Missing eligibility fails closed.
    eligible = bool(national and national.get("headline_eligible") is True)
    blockers = list((national or {}).get("headline_blockers") or [])
    if not eligible and not blockers:
        blockers = ["headline_eligibility_not_evaluated"]
    index = national.get("sol") if national else None
    if index is None:
        headline_status = "withheld"
    elif eligible:
        headline_status = "headline_eligible"
    else:
        headline_status = "provisional_not_headline_eligible"

    def view(row):
        if row is None:
            return {"index_total": None, "index_mean": None}
        return {
            "adm1_pcode": row.get("pcode_legacy"),
            "iso3166_2": row.get("iso3166_2"),
            "name_ar": row.get("name_ar"), "name_en": row.get("name_en"),
            "status": row.get("status"),
            "index_total": row.get("sol"),
            "index_mean": row.get("mean_radiance"),
            "coverage_share": row.get("coverage_share"),
            "share_of_national_sol": row.get("share_of_national_sol"),
            # From the row itself: true only when the mask was
            # actually applied to that row's aggregation.
            "flare_masked": bool(row.get("flare_masked", False)),
            "flare_mask_radius_km": row.get("flare_mask_radius_km"),
            "flare_masked_area_share": row.get("flare_masked_area_share"),
            "flare_masked_sol_share": row.get("flare_masked_sol_share"),
            "headline_eligible": row.get("headline_eligible") is True,
            "headline_blockers": list(row.get("headline_blockers") or []),
            "headline_status": row.get("headline_status") or (
                "withheld" if row.get("sol") is None
                else "headline_eligible"
                if row.get("headline_eligible") is True
                else "provisional_not_headline_eligible"),
        }

    return {
        "month": period,
        "index": index,
        "headline_eligible": eligible,
        "headline_blockers": blockers,
        "headline_status": headline_status,
        "index_definition": "national SOL (area-weighted radiance "
        "index, nW cm-2 sr-1 * km2); null when withheld by coverage "
        "gates; when headline_status is "
        "provisional_not_headline_eligible the index is a provisional "
        "aggregate and must not be cited as the headline (see "
        "headline_blockers); month is an alias of period; "
        "national.index_total/"
        "index_mean and governorates[].adm1_pcode/index_total/"
        "index_mean are views of the same rows, defined here only; "
        "status is the coverage status only (ok = area-coverage gate "
        "passed), never headline eligibility or publication approval; "
        "coverage_share denominator is the post-flare-mask area when "
        "flare_masked is true, not the full boundary area; "
        "mean_radiance denominator is valid_area_km2 (valid pixels "
        "within the post-mask area), never the full boundary area; "
        "total_area_post_mask_km2 is that post-mask area",
        "index_unit": "nW cm-2 sr-1 * km2",
        "mean_radiance_unit": "nW cm-2 sr-1",
        "national": view(national),
        "governorates": [view(r) for r in rows
                         if r.get("level") == "governorate"],
    }



def write_site_data(
    site_dir: Path,
    *,
    out_dir: Path,
    aggregates_doc: Mapping[str, Any],
    governorates: Sequence[MatchedGovernorate],
    generated_at: str,
) -> dict[str, str]:
    """Generate site/data/{latest.json,series.csv,governorates.geojson,cities.json}.

    Derived only from the aggregates just computed (and prior monthly
    aggregate files for the series) plus the matched HDX boundaries.
    cities.json holds governorate label points (largest-ring centroids),
    explicitly not city measurements. No invented values: withheld
    headline values stay null.

    Series identity and "latest" rules (backfill-safe, no mixing):

    * site/data publishes the MAIN layer only; a sensitivity/other
      layer document is refused here so it can never become the site
      headline by accident (run_monthly skips site outputs for
      non-main runs instead of calling this).
    * The series is exactly one (product, layer) pair -- the current
      run's. Monthly aggregates of any other product or layer on disk
      (e.g. the NearNadir sensitivity series, or VNP46A3) are a
      separate series and are excluded, never merged in.
    * Within that series every month must agree on ``flare_masked``:
      mixing flare-masked and unmasked months would bake the mask
      change into the trend, so a mixed series fails loudly and the
      unmasked months must be re-ingested first (e.g. re-run
      2026-10 masked before adding 2026-11).
    * latest.json / governorates.geojson / cities.json always come
      from the maximum period present in that series (prior months
      plus the current run), NOT from the run's own period: ingesting
      an older month (backfill) must never move the site backwards.
      validate_outputs.py enforces the same rule on the written files.
    """
    run_period = aggregates_doc.get("period")
    product = aggregates_doc.get("product")
    layer = aggregates_doc.get("layer")
    if not (isinstance(run_period, str) and _PERIOD_RE.match(run_period)):
        raise PipelineError(
            f"aggregates period must be YYYY-MM, got {run_period!r}"
        )
    if layer != MAIN_LAYER:
        raise PipelineError(
            f"site/data publishes the main layer {MAIN_LAYER} only; "
            f"refusing to write it from {layer!r} "
            f"({layer_role(str(layer))} layer, a separate series that "
            "must never replace or mix into the main series)"
        )
    if not product:
        raise PipelineError("aggregates document has no product")
    # Load every monthly aggregate present (current run included).
    # An unreadable prior month fails loudly: silently dropping it
    # would rewrite published history.
    docs: dict[tuple[str, str, str], Mapping[str, Any]] = {}
    monthly_dir = out_dir / "monthly"
    if monthly_dir.is_dir():
        for f in sorted(monthly_dir.glob("*_governorates.json")):
            try:
                doc = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise PipelineError(
                    f"prior monthly aggregate {f.name} is unreadable "
                    f"({exc}); refusing to silently drop it from the "
                    "published series"
                ) from exc
            if not isinstance(doc, Mapping) or "rows" not in doc:
                raise PipelineError(
                    f"prior monthly aggregate {f.name} has no rows; "
                    "refusing to silently drop it from the series"
                )
            docs[(doc.get("period"), doc.get("product"),
                  doc.get("layer"))] = doc
    docs[(run_period, product, layer)] = aggregates_doc
    # One series only: this run's (product, layer). Other products /
    # layers on disk are separate series, excluded -- never mixed.
    series_docs = {
        period: doc
        for (period, doc_product, doc_layer), doc in docs.items()
        if doc_product == product and doc_layer == layer
    }
    for period in series_docs:
        if not (isinstance(period, str) and _PERIOD_RE.match(period)):
            raise PipelineError(
                f"monthly aggregate in series {product}/{layer} has "
                f"invalid period {period!r}; refusing to guess its "
                "place in the series"
            )
    flare_flags = {
        period: bool(doc.get("flare_masked", False))
        for period, doc in series_docs.items()
    }
    if len(set(flare_flags.values())) > 1:
        raise PipelineError(
            f"series {product}/{layer} mixes flare-masked and "
            f"unmasked months {sorted(flare_flags.items())}; refusing "
            "to publish a series whose trend would include the mask "
            "change itself -- re-ingest the unmasked month(s) with "
            "the flare mask first, then re-run"
        )
    # "Latest" is the maximum processed period in the series, not the
    # run's period: a backfill of an older month must not move
    # latest.json/geojson/cities backwards.
    latest_period = max(series_docs)
    latest_doc = series_docs[latest_period]

    def _normalise_row(r):
        # Prior-month documents written before headline_status /
        # layer_role / units travelled per row are labelled on read,
        # derived from the row itself -- never upgraded: a missing
        # eligibility stays not-eligible, a null sol stays withheld.
        r = dict(r)
        r.setdefault("layer_role", layer_role(str(r.get("layer") or layer)))
        r.setdefault("headline_status",
                     "withheld" if r.get("sol") is None
                     else "headline_eligible"
                     if r.get("headline_eligible") is True
                     else "provisional_not_headline_eligible")
        r.setdefault("sol_unit", "nW cm-2 sr-1 * km2")
        r.setdefault("mean_radiance_unit", "nW cm-2 sr-1")
        return r

    rows = [_normalise_row(r) for r in latest_doc["rows"]]
    headline_top = _headline_fields(latest_period, rows)
    by_iso = {r["iso3166_2"]: r for r in rows}
    site_dir.mkdir(parents=True, exist_ok=True)
    latest = {
        **dict(latest_doc),
        **headline_top,
        "rows": rows,
        "layer_role": layer_role(layer),
        "attribution": nasa_attribution(str(product)),
        "derived_data_license": DERIVED_DATA_LICENSE,
        "latest_period": latest_period,
        "run_period": run_period,
        "generated_at": generated_at,
        "note": "Latest monthly aggregates of the main series "
        f"({product} / {layer}); latest_period is the maximum "
        "processed period in that series, so backfilling an older "
        "month never moves this file backwards. Sensitivity/other "
        "layers are separate series and are never mixed in. "
        f"flare_masked={str(bool(latest_doc.get('flare_masked', False))).lower()} "
        "(5 km OGIM union mask when true; see provenance and the "
        "flare_mask block). Null headline values "
        "are withheld by coverage gates, never zeros.",
    }
    _atomic_write_text(site_dir / "latest.json",
                       json.dumps(latest, ensure_ascii=False, indent=2) + "\n")
    series_rows: list[dict[str, Any]] = []
    for period in sorted(series_docs):
        doc = series_docs[period]
        for r in doc["rows"]:
            r = _normalise_row(r)
            _attr = nasa_attribution(str(doc["product"]))
            series_rows.append({"period": doc["period"],
                                "product": doc["product"],
                                "source_doi": _attr["doi"],
                                "source_citation": _attr["citation"],
                                "layer": doc["layer"],
                                "layer_role": layer_role(doc["layer"]),
                                **r,
                                "derived_data_license":
                                    DERIVED_DATA_LICENSE})
    _atomic_write_text(site_dir / "series.csv", _csv_text(series_rows))
    features = []
    cities = []
    for gov in governorates:
        row = by_iso.get(gov.ref.iso3166_2, {})
        geometry = _geojson_geometry(gov.rings)
        features.append({
            "type": "Feature",
            "properties": {
                "iso3166_2": gov.ref.iso3166_2,
                "pcode_legacy": gov.ref.pcode_legacy,
                "name_ar": gov.ref.name_ar, "name_en": gov.ref.name_en,
                "period": latest_period, "product": product,
                "layer": layer, "layer_role": layer_role(layer),
                "status": row.get("status"), "sol": row.get("sol"),
                "mean_radiance": row.get("mean_radiance"),
                "coverage_share": row.get("coverage_share"),
                "share_of_national_sol": row.get("share_of_national_sol"),
                "flare_masked": bool(row.get("flare_masked", False)),
                "flare_mask_radius_km": row.get("flare_mask_radius_km"),
                "flare_masked_area_share": row.get(
                    "flare_masked_area_share"),
                "flare_masked_sol_share": row.get(
                    "flare_masked_sol_share"),
                # The provisional label travels with the number into
                # the GeoJSON too: status="ok" alone is coverage-only.
                "headline_eligible":
                    row.get("headline_eligible") is True,
                "headline_blockers":
                    list(row.get("headline_blockers") or []),
                "headline_status": row.get("headline_status"),
            },
            "geometry": geometry,
        })
        largest = max(gov.rings, key=len) if gov.rings else []
        lon, lat = _ring_centroid(largest) if largest else (None, None)
        cities.append({
            "name_ar": gov.ref.name_ar, "name_en": gov.ref.name_en,
            "iso3166_2": gov.ref.iso3166_2,
            "pcode_legacy": gov.ref.pcode_legacy,
            "lon": round(lon, 5) if lon is not None else None,
            "lat": round(lat, 5) if lat is not None else None,
            "point_type": "governorate_label_point_centroid",
            "period": latest_period,
            "sol": row.get("sol"), "status": row.get("status"),
            "headline_eligible": row.get("headline_eligible") is True,
            "headline_blockers": list(row.get("headline_blockers") or []),
            "headline_status": row.get("headline_status"),
        })
    _atomic_write_text(site_dir / "governorates.geojson", json.dumps({
        "type": "FeatureCollection", "generated_at": generated_at,
        "period": latest_period, "product": product, "layer": layer,
        "layer_role": layer_role(layer),
        "attribution": "Boundaries: UN OCHA / UNCS via HDX (CC BY-IGO); "
        "coordinates rounded to 5 decimals for display. "
        + nasa_attribution(str(product))["acknowledgement"] + " "
        + (nasa_attribution(str(product))["citation"] or ""),
        "source_attribution": nasa_attribution(str(product)),
        "derived_data_license": DERIVED_DATA_LICENSE,
        "headline_eligible": headline_top["headline_eligible"],
        "headline_blockers": headline_top["headline_blockers"],
        "headline_status": headline_top["headline_status"],
        "sol_unit": "nW cm-2 sr-1 * km2",
        "mean_radiance_unit": "nW cm-2 sr-1",
        "features": features}, ensure_ascii=False) + "\n")
    _atomic_write_text(site_dir / "cities.json", json.dumps({
        "generated_at": generated_at, "period": latest_period,
        "product": product, "layer": layer,
        "layer_role": layer_role(layer),
        "attribution": nasa_attribution(str(product)),
        "derived_data_license": DERIVED_DATA_LICENSE,
        "headline_eligible": headline_top["headline_eligible"],
        "headline_blockers": headline_top["headline_blockers"],
        "headline_status": headline_top["headline_status"],
        "sol_unit": "nW cm-2 sr-1 * km2",
        "note": "Governorate label points (largest-ring centroids) for "
        "map labelling; not city locations or city measurements.",
        "cities": cities}, ensure_ascii=False, indent=2) + "\n")
    return {name: str(site_dir / name) for name in
            ("latest.json", "series.csv", "governorates.geojson", "cities.json")}


def _site_outputs_for_run(
    config: PipelineConfig,
    aggregates_doc: Mapping[str, Any],
    governorates: Sequence[MatchedGovernorate],
    generated_at: str,
) -> tuple[dict[str, str], Optional[str]]:
    """Site outputs for one run, or a skip reason for non-main layers.

    A sensitivity/other-layer run still writes its own aggregates and
    provenance (a separate series on disk), but must never replace
    site/data, which publishes the main layer only.
    """
    if config.site_data_dir is None:
        return {}, None
    if config.layer != MAIN_LAYER:
        return {}, (
            f"site/data not written: {config.layer} is the "
            f"{layer_role(config.layer)} layer; site/data publishes "
            f"the main layer {MAIN_LAYER} only, and series are never "
            "mixed"
        )
    return write_site_data(
        config.site_data_dir, out_dir=config.out_dir,
        aggregates_doc=aggregates_doc, governorates=governorates,
        generated_at=generated_at), None


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


def run_monthly(
    config: PipelineConfig,
    *,
    environ: Optional[Mapping[str, str]] = None,
    opener: Opener = urllib_opener,
    cmr_client: Any = None,
    tile_reader: TileReader = hdf5_tile_reader,
    today: Optional[date] = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Run one monthly ingestion end to end; return a summary dict.

    Raises :class:`PipelineError` on any failure. The Earthdata token
    is read from ``environ[EARTHDATA_TOKEN]`` only, checked before any
    network call, and used solely for the granule downloads.
    """
    config.validate()
    environ = os.environ if environ is None else environ
    token = (environ.get(TOKEN_ENV_VAR) or "").strip()
    if not token:
        raise PipelineError(
            f"{TOKEN_ENV_VAR} environment variable is not set. In GitHub "
            "Actions it must come from the repository/environment secret "
            "of the same name (docs/runbook.md); locally it is never "
            "requested or stored by this pipeline. Failing before any "
            "network call; no unauthenticated fallback."
        )
    raw_resolved = config.raw_dir.resolve()
    out_resolved = config.out_dir.resolve()
    if raw_resolved == out_resolved or out_resolved in raw_resolved.parents:
        raise PipelineError(
            "raw-dir must not be inside out-dir: raw granules must never "
            "reach the aggregates tree that gets committed"
        )
    today = today or datetime.now(timezone.utc).date()
    warnings: list[str] = []

    refs, refs_meta = load_governorate_refs(config.governorates_path)
    # Frozen flare reference, verified fail-closed before any network
    # call or download: a missing/corrupt/swapped site list stops the
    # run here instead of yielding an unmasked series.
    flare_reference = load_flare_reference(
        config.flares_path, config.flares_provenance_path
    )

    # 1. Discovery (keyless CMR metadata, or a pre-produced report).
    if config.discovery_path is not None:
        try:
            report = json.loads(
                config.discovery_path.read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError) as exc:
            raise PipelineError(
                f"cannot read discovery report {config.discovery_path}: {exc}"
            ) from exc
        candidates = candidates_from_discovery_report(report, config.product)
        discovery_meta: dict[str, Any] = {
            "source": "discovery_file",
            "file_name": config.discovery_path.name,
            "generated_at": report.get("generated_at"),
            "query": report.get("query"),
        }
    else:
        complete_until = last_complete_month(today)
        if config.period is not None:
            start_month = end_month = config.period
        else:
            end_month = complete_until
            start_month = add_months(end_month, -(config.lookback_months - 1))
        client = cmr_client or cmr.CMRClient(
            timeout=min(config.timeout, 60.0), max_retries=config.retries
        )
        candidates = candidates_from_cmr(client, config, start_month, end_month)
        discovery_meta = {
            "source": "cmr_live",
            "endpoint": cmr.CMR_GRANULES_URL,
            "query": {
                "product": config.product,
                "start_month": start_month,
                "end_month": end_month,
                "tiles": list(config.tiles),
            },
        }
    selection = select_granules(candidates, config, today)
    period = selection.period
    warnings.extend(selection.warnings)
    for discarded in selection.discarded_duplicates:
        warnings.append(
            f"duplicate production discarded in favour of latest: "
            f"{discarded.producer_granule_id}"
        )

    # 2. Boundaries before downloading ~200 MB of raw data.
    if config.boundaries_file is not None:
        features, boundary_meta = load_boundaries_file(config.boundaries_file)
    else:
        features, boundary_meta = fetch_hdx_boundaries(
            config.hdx_dataset,
            opener=opener,
            timeout=config.timeout,
            retries=config.retries,
            sleep=sleep,
        )
    if config.expected_boundary_sha256 is not None:
        actual = boundary_meta.get("resource_sha256")
        if actual != config.expected_boundary_sha256:
            raise PipelineError(
                "boundary resource SHA-256 "
                f"{actual} != frozen {config.expected_boundary_sha256}; "
                "the boundary version changed (methodology 3.1: a new "
                "boundary version means a new series release, never a "
                "silent mid-series swap)"
            )
    governorates = match_governorates(features, refs)

    # 3. Download both tiles (token from the environment only).
    downloaded = [
        download_granule(
            candidate,
            config.raw_dir,
            token,
            opener=opener,
            timeout=config.timeout,
            retries=config.retries,
            min_bytes=config.min_granule_bytes,
            sleep=sleep,
        )
        for candidate in selection.granules
    ]

    # 4. Read HDF5 windows, mosaic, clip.
    tiles_data: list[TileData] = []
    granule_records: list[dict[str, Any]] = []
    for item in downloaded:
        if tile_reader is hdf5_tile_reader:
            tile_data = hdf5_tile_reader(
                item.path, config.layer, PIPELINE_BBOX,
                allow_assumed_layer_metadata=(
                    config.allow_assumed_layer_metadata
                ),
            )
        else:
            tile_data = tile_reader(item.path, config.layer, PIPELINE_BBOX)
        meta_product = tile_data.metadata.get("product")
        if meta_product and meta_product != config.product:
            raise PipelineError(
                f"{item.path.name}: HDF5 ShortName {meta_product!r} != "
                f"expected {config.product!r}"
            )
        meta_collection = tile_data.metadata.get("collection")
        if meta_collection and str(meta_collection).lstrip("0") not in (
            item.candidate.collection.lstrip("0") or "0",
        ) and str(meta_collection) != item.candidate.collection:
            raise PipelineError(
                f"{item.path.name}: HDF5 collection {meta_collection!r} "
                f"!= filename collection {item.candidate.collection!r}"
            )
        meta_h, meta_v = (
            tile_data.metadata.get("tile_h"),
            tile_data.metadata.get("tile_v"),
        )
        if meta_h is not None and meta_v is not None:
            meta_tile = f"h{int(meta_h):02d}v{int(meta_v):02d}"
            if meta_tile != item.candidate.tile:
                raise PipelineError(
                    f"{item.path.name}: HDF5 tile {meta_tile} != "
                    f"filename tile {item.candidate.tile}"
                )
        warnings.extend(
            f"{item.path.name}: {w}" for w in tile_data.warnings
        )
        tiles_data.append(tile_data)
        record = item.provenance()
        record["hdf5"] = tile_data.metadata
        record["quality_status"] = "read_ok"
        granule_records.append(record)

    radiance, quality, num = mosaic_tiles_data(tiles_data, config.layer)
    if abs(radiance.dx - bm.NOMINAL_PIXEL_DEGREES) / bm.NOMINAL_PIXEL_DEGREES > 0.02:
        warnings.append(
            f"pixel size dx={radiance.dx:.6f} deg deviates from the "
            f"nominal 15 arc-second grid ({bm.NOMINAL_PIXEL_DEGREES:.6f}); "
            "verify against the first real granule (docs/processing.md)"
        )
    gov_west = min(x for g in governorates for ring in g.rings for x, _ in ring)
    gov_east = max(x for g in governorates for ring in g.rings for x, _ in ring)
    gov_south = min(y for g in governorates for ring in g.rings for _, y in ring)
    gov_north = max(y for g in governorates for ring in g.rings for _, y in ring)
    if (
        gov_west < radiance.bbox.west - radiance.dx
        or gov_east > radiance.bbox.east + radiance.dx
        or gov_south < radiance.bbox.south - radiance.dy
        or gov_north > radiance.bbox.north + radiance.dy
    ):
        raise PipelineError(
            "governorate boundaries extend beyond the mosaicked raster "
            f"({gov_west:.3f},{gov_south:.3f})-({gov_east:.3f},{gov_north:.3f}) "
            f"vs grid {radiance.bbox}; a tile or window is missing"
        )

    # 5. Fractional zonal aggregation.
    weights, weight_stats = rasterize_weights(
        governorates, radiance, config.supersample
    )
    if weight_stats["overlap_subpixels"]:
        warnings.append(
            f"boundary overlap: {weight_stats['overlap_subpixels']} "
            "subpixels claimed by more than one governorate; earliest "
            "in reference order won, national total not double-counted"
        )
    flare_mask = build_flare_mask(radiance, flare_reference)
    rows, flare_sensitivity = aggregate_with_flare_sensitivity(
        radiance, quality, num, weights, governorates, config, period,
        flare_mask=flare_mask,
    )
    if rows[0]["flare_masked_weighted_pixel_count"] <= 0:
        # With 157 frozen sites over Syria this can only mean the
        # grid/reference are wrong. Never label such a run
        # flare_masked=true: it excluded nothing.
        raise PipelineError(
            "flare mask excluded no governorate pixel "
            f"({len(flare_mask.primary_cells)} masked cells in grid, "
            f"{flare_reference.meta['site_count']} sites); refusing "
            "to label the run flare-masked -- check grid/reference"
        )
    primary_sensitivity = next(
        entry for entry in flare_sensitivity if entry["is_primary"]
    )
    flare_summary = {
        **flare_mask.summary(),
        "primary_national": {
            **primary_sensitivity["national"],
            "masked_weighted_pixel_count": rows[0][
                "flare_masked_weighted_pixel_count"
            ],
        },
        "sensitivity": flare_sensitivity,
    }

    # 6. Outputs (small aggregates only) + provenance + run manifest.
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    input_fingerprint = {
        "period": period,
        "product": config.product,
        "layer": config.layer,
        "tiles": list(config.tiles),
        "lit_thresholds": list(config.lit_thresholds),
        "coverage_gates": [config.min_coverage_low, config.min_coverage_main],
        "supersample": config.supersample,
        "granules": [
            {"id": r["producer_granule_id"], "sha256": r["sha256"]}
            for r in granule_records
        ],
        "boundary_sha256": boundary_meta.get("resource_sha256"),
        "expected_boundary_sha256": config.expected_boundary_sha256,
        "allow_assumed_layer_metadata": (
            config.allow_assumed_layer_metadata
        ),
        "governorates_reference_sha256": refs_meta["reference_sha256"],
        "flare_reference_sha256": flare_reference.meta["reference_sha256"],
        "flare_provenance_sha256": flare_reference.meta[
            "provenance_sha256"
        ],
        "flare_radius_km": FLARE_RADIUS_KM,
        "flare_sensitivity_radii_km": list(FLARE_SENSITIVITY_RADII_KM),
        "pipeline_version": PIPELINE_VERSION,
        "pipeline_code_sha256": _code_sha256(),
    }
    paths = _output_paths(config, period)
    if not config.force and all(p.is_file() for p in paths.values()):
        try:
            existing = json.loads(paths["provenance"].read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            existing = {}
        if existing.get("input_fingerprint") == input_fingerprint:
            site_outputs, site_note = _site_outputs_for_run(
                config,
                {"period": period, "product": config.product,
                 "layer": config.layer,
                 "layer_role": layer_role(config.layer), "rows": rows,
                 "flare_masked": True, "flare_mask": flare_summary},
                governorates, generated_at)
            summary = {
                "status": "unchanged",
                "period": period,
                "product": config.product,
                "layer": config.layer,
                "layer_role": layer_role(config.layer),
                "outputs": {k: str(v) for k, v in paths.items()},
                "site_outputs": site_outputs,
                "warnings": warnings,
                "note": "identical inputs already ingested; outputs "
                "left untouched so the run commits nothing",
            }
            if site_note:
                summary["site_data_note"] = site_note
            return summary

    method = {
        "layer": config.layer,
        "layer_role": layer_role(config.layer),
        "main_layer": MAIN_LAYER,
        "sensitivity_layer": SENSITIVITY_LAYER,
        "layer_status": layer_status(config.layer),
        "series_identity": {
            "product": config.product,
            "layer": config.layer,
            "rule": "one series = one (product, layer) pair; main and "
            "sensitivity layers and different products are separate "
            "series, never mixed, and radiance levels across layers "
            "are not directly comparable",
        },
        "quality_rule": "QA 0 only for headline values; QA 1 only in "
        "*_incl_qa1_sensitivity; QA 2 (gap-filled) excluded everywhere; "
        "negative/fill radiance treated as missing and counted",
        "sol_definition": "sum(w * A * L) over valid pixels, w = "
        "fractional pixel weight inside the governorate, A = exact "
        "spherical pixel area km2, L = radiance nW cm-2 sr-1; an "
        "area-weighted radiance index, not total light output in watts",
        "fractional_weights": f"supersampled scanline rasterisation, "
        f"{config.supersample}x{config.supersample} subpixels per pixel, "
        "even-odd fill; approximation error shrinks with supersample",
        "lit_thresholds": list(config.lit_thresholds),
        "lit_rule": "radiance strictly greater than threshold",
        "coverage_gates": {
            "main_min": config.min_coverage_main,
            "low_quality_min": config.min_coverage_low,
            "below_low": "headline values withheld (null), status "
            "missing_coverage, observed values retained for audit",
            "reference_lit_mask_gate": "not applied: no frozen reference "
            "lit mask exists yet (docs/methodology.md 4.3)",
        },
        "flare_masked": True,
        "flare_note": "gas-flare masking applied: pixels whose "
        "centres lie within 5 km of any of the "
        f"{flare_reference.meta['site_count']} frozen OGIM sites "
        "(constant all-years union mask, CC BY 4.0) are excluded "
        "from numerator and denominator; masked area/SOL shares are "
        "in every row and sensitivity at {1.4, 2.5, 5, 10} km is in "
        "flare_mask.sensitivity. The mask reduces flare "
        "contamination, it does not eliminate it (halo beyond 5 km, "
        "missed small/intermittent flares); headline eligibility "
        "still also needs the reference-lit coverage gate.",
        "flare_mask": flare_summary,
        "land_only": "denominators are governorate polygon area; sea "
        "pixels outside the polygons never enter any aggregate",
    }
    provenance = {
        "schema_version": 1,
        "dataset": manifest_mod.DATASET,
        "period": period,
        "product": config.product,
        "platform": cmr.PRODUCTS[config.product].platform,
        "layer": config.layer,
        "layer_role": layer_role(config.layer),
        "generated_at": generated_at,
        "attribution": nasa_attribution(config.product),
        "derived_data_license": DERIVED_DATA_LICENSE,
        "pipeline_version": PIPELINE_VERSION,
        "pipeline_code_sha256": input_fingerprint["pipeline_code_sha256"],
        "input_fingerprint": input_fingerprint,
        "discovery": discovery_meta,
        "granules": granule_records,
        "discarded_duplicate_granules": [
            g.provenance() for g in selection.discarded_duplicates
        ],
        "boundaries": {
            **boundary_meta,
            "governorates_reference": refs_meta,
            "matched": [
                {
                    "iso3166_2": g.ref.iso3166_2,
                    "name_en": g.ref.name_en,
                    "name_ar": g.ref.name_ar,
                    "matched_by": g.matched_by,
                    "source_pcode": g.source_pcode,
                    "source_name_en": g.source_name_en,
                    "source_name_ar": g.source_name_ar,
                    "ring_count": len(g.rings),
                }
                for g in governorates
            ],
        },
        "grid": {
            "bbox_wsen": [
                radiance.bbox.west,
                radiance.bbox.south,
                radiance.bbox.east,
                radiance.bbox.north,
            ],
            "rows": radiance.rows,
            "cols": radiance.cols,
            "dx_degrees": radiance.dx,
            "dy_degrees": radiance.dy,
            "weight_stats": weight_stats,
        },
        "method": method,
        "warnings": warnings,
    }
    aggregates_doc = {
        "schema_version": 1,
        "dataset": manifest_mod.DATASET,
        "period": period,
        "product": config.product,
        "layer": config.layer,
        "layer_role": layer_role(config.layer),
        "generated_at": generated_at,
        "flare_masked": True,
        "flare_mask": flare_summary,
        "attribution": nasa_attribution(config.product),
        "derived_data_license": DERIVED_DATA_LICENSE,
        **_headline_fields(period, rows),
        "method_summary": method["sol_definition"],
        "provenance_file": paths["provenance"].name,
        "rows": rows,
    }
    _atomic_write_text(paths["csv"], _csv_text([
        {**r, "derived_data_license": DERIVED_DATA_LICENSE} for r in rows
    ]))
    _atomic_write_text(
        paths["json"],
        json.dumps(aggregates_doc, ensure_ascii=False, indent=2) + "\n",
    )
    _atomic_write_text(
        paths["provenance"],
        json.dumps(provenance, ensure_ascii=False, indent=2) + "\n",
    )
    run_manifest = {
        "schema_version": 1,
        "dataset": manifest_mod.DATASET,
        "period": period,
        "product": config.product,
        "layer": config.layer,
        "layer_role": layer_role(config.layer),
        "generated_at": generated_at,
        "derived_data_license": DERIVED_DATA_LICENSE,
        "input_fingerprint": input_fingerprint,
        "files": [
            {
                "path": paths[key].relative_to(config.out_dir).as_posix(),
                "sha256": manifest_mod.sha256_file(paths[key]),
                "size_bytes": paths[key].stat().st_size,
            }
            for key in ("csv", "json", "provenance")
        ],
        "raw_granules": [
            {
                "producer_granule_id": r["producer_granule_id"],
                "size_bytes": r["size_bytes"],
                "sha256": r["sha256"],
            }
            for r in granule_records
        ],
        "boundary_resource_sha256": boundary_meta.get("resource_sha256"),
        "note": "This run manifest does not hash itself. The committed "
        "data/manifest.json (src/manifest.py) covers every aggregate "
        "file including this one. Raw granules are fingerprinted here "
        "and deleted by the caller; they are never committed.",
    }
    site_outputs, site_note = _site_outputs_for_run(
        config, aggregates_doc, governorates, generated_at)
    _atomic_write_text(
        paths["manifest"],
        json.dumps(run_manifest, ensure_ascii=False, indent=2) + "\n",
    )

    status_counts: dict[str, int] = {}
    for row in rows:
        status_counts[row["status"]] = status_counts.get(row["status"], 0) + 1
    summary = {
        "status": "completed",
        "period": period,
        "product": config.product,
        "layer": config.layer,
        "layer_role": layer_role(config.layer),
        "outputs": {k: str(v) for k, v in paths.items()},
        "site_outputs": site_outputs,
        "row_status_counts": status_counts,
        "flare_masked": True,
        "flare_mask_radius_km": FLARE_RADIUS_KM,
        "national_flare_masked_area_share": rows[0][
            "flare_masked_area_share"
        ],
        "national_flare_masked_sol_share": rows[0][
            "flare_masked_sol_share"
        ],
        "national_coverage_share": rows[0]["coverage_share"],
        "national_status": rows[0]["status"],
        "warnings": warnings,
    }
    if site_note:
        summary["site_data_note"] = site_note
    return summary


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Monthly Black Marble ingestion for Syria: CMR "
        "discovery, HDX boundaries, authenticated download, governorate "
        "aggregation. The Earthdata token is read from the "
        f"{TOKEN_ENV_VAR} environment variable only."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    monthly = sub.add_parser(
        "monthly", help="ingest one month (default: newest complete)"
    )
    monthly.add_argument(
        "--period",
        default=None,
        help="month YYYY-MM (default: newest complete month with both "
        "tiles in CMR)",
    )
    monthly.add_argument(
        "--product",
        default=DEFAULT_PRODUCT,
        choices=sorted(cmr.PRODUCTS),
        help=f"Black Marble product (default {DEFAULT_PRODUCT})",
    )
    monthly.add_argument(
        "--layer",
        default=DEFAULT_LAYER,
        choices=sorted(bm.RADIANCE_LAYERS),
        help=f"composite radiance layer (default {MAIN_LAYER}, the "
        f"main layer; {SENSITIVITY_LAYER} is the sensitivity layer). "
        "Each (product, layer) pair is a separate series, never "
        "mixed; non-main runs write aggregates/provenance but do not "
        "replace site/data",
    )
    monthly.add_argument(
        "--tiles",
        default=",".join(DEFAULT_TILES),
        help="comma-separated tile ids (default h21v05,h22v05)",
    )
    monthly.add_argument(
        "--discovery",
        type=Path,
        default=None,
        help="cmr_discovery.py report JSON to select from instead of "
        "querying CMR live",
    )
    monthly.add_argument("--raw-dir", type=Path, default=Path("work/raw"))
    monthly.add_argument(
        "--out-dir", type=Path, default=Path("data/processed")
    )
    monthly.add_argument(
        "--governorates",
        type=Path,
        default=Path("data/reference/governorates.json"),
    )
    monthly.add_argument(
        "--flares", type=Path, default=DEFAULT_FLARES_PATH,
        help="frozen gas-flare reference GeoJSON (default "
        "data/reference/flares_syria.geojson, OGIM CC BY 4.0); "
        "verified fail-closed with its provenance file -- there is "
        "no switch to skip flare masking",
    )
    monthly.add_argument(
        "--flares-provenance", type=Path, default=None,
        help="flare provenance JSON (default: sibling "
        "<flares>.provenance.json); its SHA-256/count/license must "
        "match the GeoJSON exactly",
    )
    monthly.add_argument(
        "--boundaries-file",
        type=Path,
        default=None,
        help="local ADM1 GeoJSON or shapefile/GeoJSON zip; default is "
        "fetching COD-AB from HDX in-run",
    )
    monthly.add_argument("--hdx-dataset", default=DEFAULT_HDX_DATASET)
    monthly.add_argument(
        "--lookback-months", type=int, default=DEFAULT_LOOKBACK_MONTHS
    )
    monthly.add_argument(
        "--lit-thresholds",
        default=",".join("%g" % t for t in DEFAULT_LIT_THRESHOLDS),
        help="comma-separated radiance thresholds (default 1,5,10)",
    )
    monthly.add_argument("--supersample", type=int, default=4)
    monthly.add_argument("--min-coverage-main", type=float, default=0.90)
    monthly.add_argument("--min-coverage-low", type=float, default=0.80)
    monthly.add_argument(
        "--min-granule-bytes", type=int, default=1_000_000
    )
    monthly.add_argument("--timeout", type=float, default=120.0)
    monthly.add_argument("--retries", type=int, default=4)
    monthly.add_argument(
        "--as-of",
        default=None,
        help="treat this YYYY-MM-DD as today (reproducibility/testing)",
    )
    monthly.add_argument(
        "--site-data-dir", type=Path, default=Path("site/data"),
        help="write latest.json/series.csv/governorates.geojson/"
        "cities.json here (default site/data)",
    )
    monthly.add_argument(
        "--expected-boundary-sha256",
        default="2119d965418a2bc2c43f6bfcd447b90f3337dcebbc1c6231d7590f0972f083de",
        help="frozen boundary resource SHA-256 (methodology 3.1); "
        "mismatch fails before any granule download",
    )
    monthly.add_argument(
        "--allow-assumed-layer-metadata", action="store_true",
        help="allow assumed scale/fill layer attributes after verifying "
        "them against the real granule (first-file gate)",
    )
    monthly.add_argument(
        "--force",
        action="store_true",
        help="rewrite outputs even if identical inputs were ingested",
    )
    return parser


def main(
    argv: Optional[Sequence[str]] = None,
    *,
    environ: Optional[Mapping[str, str]] = None,
    opener: Opener = urllib_opener,
    cmr_client: Any = None,
    tile_reader: TileReader = hdf5_tile_reader,
    sleep: Callable[[float], None] = time.sleep,
    out: Any = None,
    err: Any = None,
) -> int:
    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr
    args = build_parser().parse_args(argv)
    try:
        tiles = tuple(t.strip() for t in args.tiles.split(",") if t.strip())
        thresholds = tuple(
            float(t) for t in args.lit_thresholds.split(",") if t.strip()
        )
        today = None
        if args.as_of:
            today = date.fromisoformat(args.as_of)
        config = PipelineConfig(
            period=args.period,
            product=args.product,
            layer=args.layer,
            tiles=tiles,
            discovery_path=args.discovery,
            raw_dir=args.raw_dir,
            out_dir=args.out_dir,
            governorates_path=args.governorates,
            flares_path=args.flares,
            flares_provenance_path=args.flares_provenance,
            boundaries_file=args.boundaries_file,
            hdx_dataset=args.hdx_dataset,
            lookback_months=args.lookback_months,
            lit_thresholds=thresholds,
            supersample=args.supersample,
            min_coverage_main=args.min_coverage_main,
            min_coverage_low=args.min_coverage_low,
            min_granule_bytes=args.min_granule_bytes,
            timeout=args.timeout,
            retries=args.retries,
            force=args.force,
            site_data_dir=args.site_data_dir,
            expected_boundary_sha256=args.expected_boundary_sha256,
            allow_assumed_layer_metadata=(
                args.allow_assumed_layer_metadata
            ),
        )
        summary = run_monthly(
            config,
            environ=environ,
            opener=opener,
            cmr_client=cmr_client,
            tile_reader=tile_reader,
            today=today,
            sleep=sleep,
        )
    except PipelineError as exc:
        json.dump({"error": str(exc)}, err, ensure_ascii=False)
        err.write("\n")
        return 1
    except ValueError as exc:  # bad CLI numeric/date values
        json.dump({"error": str(exc)}, err, ensure_ascii=False)
        err.write("\n")
        return 2
    json.dump(summary, out, ensure_ascii=False, indent=2)
    out.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
