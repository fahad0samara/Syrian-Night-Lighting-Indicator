"""Quality assessment and gas-flare masking for Syrian night lighting.

Pure, dependency-free helpers (standard library only).  Nothing here reads
files, touches the network, or knows about raster formats: callers flatten
their arrays / zonal extractions into plain sequences and pass them in.

Semantics implemented here (see ``docs/quality-gas-flaring.md`` for sources):

* Black Marble monthly/annual composites (VNP46A3 / VNP46A4) quality flag:
  ``0`` good (composite built from > 3 observations), ``1`` poor
  (<= 3 observations), ``2`` gap-filled from historical data.
* Black Marble daily product (VNP46A2) Collection 2
  ``Mandatory_Quality_Flag``: ``0`` high quality, ``1``-``5`` poor quality
  (outlier/cloud, high solar zenith angle, lunar eclipse, aurora, glint).
  Collection 1 used different values (``1`` = high-quality ephemeral), so the
  collection must be pinned by the ingestion layer and never mixed.
* Gas-flare masking is a *spatial exclusion*: pixels within a radius of a
  known flare location are removed from numerator **and** denominator, and
  the masked share is reported.  Masked pixels are never silently zeroed in
  a way that would look like "no light".

All thresholds in :class:`MonthAcceptancePolicy` are *project policy*
defaults, not NASA/World Bank constants.  They are configurable and must be
revisited once the empirical coverage distribution over Syria is known.
The provisional defaults implement ``docs/methodology.md`` section 4.3
(accept: >= 90% good-quality area **and** >= 95% reference-lit coverage;
warn: 80-90% good area; reject: < 80%) plus integrity sub-gates for
gap-filled / unknown shares.  See ``docs/calibration.md`` for the synthetic
evidence, the flare-radius precedents, and what must be re-calibrated on
the first real month(s) before anything is published.  Nothing here is
calibrated on Syrian data yet, because none has been ingested.
"""

from __future__ import annotations

import math
import re
import statistics
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable, Mapping, Optional, Sequence, Union

__all__ = [
    "MONTHLY_GOOD",
    "MONTHLY_POOR",
    "MONTHLY_GAP_FILLED",
    "FLARE_RADIUS_PRIMARY_KM",
    "FLARE_RADIUS_SENSITIVITY_KM",
    "CoverageReport",
    "WeightedCoverageReport",
    "MonthAcceptancePolicy",
    "MonthDecision",
    "Anomaly",
    "quality_coverage",
    "weighted_quality_coverage",
    "reference_radiance_coverage",
    "coverage_by_group",
    "decode_qf_cloud_mask",
    "is_high_quality_daily",
    "haversine_km",
    "build_flare_mask",
    "flare_mask_cells",
    "apply_mask",
    "masked_share",
    "flare_mask_sensitivity",
    "detect_outliers",
    "find_missing_months",
    "detect_temporal_anomalies",
    "assess_month",
]

# VNP46A3 / VNP46A4 composite quality flag values.
MONTHLY_GOOD = 0
MONTHLY_POOR = 1
MONTHLY_GAP_FILLED = 2

#: Provisional primary gas-flare exclusion radius.  5 km is the World Bank
#: Syria Economic Monitor precedent and the World Bank ADM2 Black Marble
#: dataset's ``ntl_nogf_5km`` convention; the TEPAV Syria monthly study used
#: ~1.4 km (a 0.0125-degree buffer).  There is no literature consensus --
#: the radius is a project-policy choice that MUST be frozen from the
#: radial radiance profile around real flare sites, not from which radius
#: gives a preferred trend.  See docs/calibration.md.
FLARE_RADIUS_PRIMARY_KM = 5.0

#: Mandatory sensitivity radii: TEPAV-like, intermediate, primary, and the
#: wide World Bank variant.  Report the headline at the primary radius with
#: this range alongside; if the sign of a change flips across radii, the
#: change is not resolved.
FLARE_RADIUS_SENSITIVITY_KM = (1.4, 2.5, 5.0, 10.0)

_EARTH_RADIUS_KM = 6371.0088
_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")


def _is_finite_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _flag_category(flag: object) -> str:
    """Map a raw QA value to good/poor/gap_filled/unknown, failing closed.

    Only integral values exactly equal to 0/1/2 are recognised.  Booleans
    (``False == 0`` in Python), non-integral floats (``0.9``), strings,
    ``None``, NaN/inf and fill values such as 255 are all ``unknown`` --
    they must surface in coverage, never silently count as good.
    """
    if not _is_finite_number(flag):
        return "unknown"
    number = float(flag)  # type: ignore[arg-type]
    if number != int(number):
        return "unknown"
    return {0: "good", 1: "poor", 2: "gap_filled"}.get(int(number), "unknown")


# ---------------------------------------------------------------------------
# Coverage
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CoverageReport:
    """Quality composition of one set of pixels (e.g. one governorate-month).

    ``total`` is the denominator: every pixel the caller put in scope
    (typically land pixels inside the governorate, after flare masking if
    that is the series being assessed).  Shares are fractions in [0, 1];
    they are ``None`` when ``total == 0`` so an empty governorate-month can
    never masquerade as 0% or 100% good.
    """

    total: int
    good: int
    poor: int
    gap_filled: int
    unknown: int  # any flag value outside {0, 1, 2}, incl. fill values

    def __post_init__(self) -> None:
        for name in ("total", "good", "poor", "gap_filled", "unknown"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative int, got {value!r}")
        if self.good + self.poor + self.gap_filled + self.unknown != self.total:
            raise ValueError(
                "coverage counts must sum to total: "
                f"{self.good}+{self.poor}+{self.gap_filled}+{self.unknown} != {self.total}"
            )

    @property
    def good_share(self) -> Optional[float]:
        return self.good / self.total if self.total else None

    @property
    def poor_share(self) -> Optional[float]:
        return self.poor / self.total if self.total else None

    @property
    def gap_filled_share(self) -> Optional[float]:
        return self.gap_filled / self.total if self.total else None

    @property
    def unknown_share(self) -> Optional[float]:
        return self.unknown / self.total if self.total else None

    def as_dict(self) -> dict:
        return {
            "total_pixels": self.total,
            "good_pixels": self.good,
            "poor_pixels": self.poor,
            "gap_filled_pixels": self.gap_filled,
            "unknown_pixels": self.unknown,
            "good_share": self.good_share,
            "poor_share": self.poor_share,
            "gap_filled_share": self.gap_filled_share,
            "unknown_share": self.unknown_share,
        }


def quality_coverage(quality_flags: Iterable[Optional[int]]) -> CoverageReport:
    """Count monthly-composite quality flags (unweighted pixel counts).

    ``None`` counts as unknown (missing), never as good.  Fill values such
    as 255, booleans and non-integral floats also land in ``unknown`` so
    they surface instead of vanishing or masquerading as good.

    NOTE: methodology section 4.3 gates on *area* share, not pixel-count
    share.  On the 15-arc-second lat/lon grid a pixel's ground area varies
    with cos(latitude) and boundary pixels enter fractionally, so the
    pipeline should feed :func:`weighted_quality_coverage` with
    area x boundary-fraction weights.  This unweighted version is for
    diagnostics and tests.
    """
    counts = Counter()
    total = 0
    for flag in quality_flags:
        total += 1
        counts[_flag_category(flag)] += 1
    return CoverageReport(
        total=total,
        good=counts["good"],
        poor=counts["poor"],
        gap_filled=counts["gap_filled"],
        unknown=counts["unknown"],
    )


@dataclass(frozen=True)
class WeightedCoverageReport:
    """Area-weighted quality composition (weights = pixel area x fraction).

    Same share semantics as :class:`CoverageReport`, but the denominator
    is assessable land area (after flare masking, for the flare-free
    series) rather than a pixel count.  Shares are ``None`` when the total
    weight is zero.
    """

    total_weight: float
    good_weight: float
    poor_weight: float
    gap_filled_weight: float
    unknown_weight: float

    def __post_init__(self) -> None:
        for name in (
            "total_weight", "good_weight", "poor_weight",
            "gap_filled_weight", "unknown_weight",
        ):
            value = getattr(self, name)
            if not _is_finite_number(value) or float(value) < 0:
                raise ValueError(f"{name} must be finite and >= 0, got {value!r}")
        parts = (
            self.good_weight + self.poor_weight
            + self.gap_filled_weight + self.unknown_weight
        )
        if not math.isclose(parts, self.total_weight, rel_tol=1e-9, abs_tol=1e-12):
            raise ValueError(
                f"coverage weights must sum to total_weight: {parts} != {self.total_weight}"
            )

    @property
    def total(self) -> float:
        return self.total_weight

    @property
    def good_share(self) -> Optional[float]:
        return self.good_weight / self.total_weight if self.total_weight else None

    @property
    def poor_share(self) -> Optional[float]:
        return self.poor_weight / self.total_weight if self.total_weight else None

    @property
    def gap_filled_share(self) -> Optional[float]:
        return self.gap_filled_weight / self.total_weight if self.total_weight else None

    @property
    def unknown_share(self) -> Optional[float]:
        return self.unknown_weight / self.total_weight if self.total_weight else None

    def as_dict(self) -> dict:
        return {
            "total_weight": self.total_weight,
            "good_weight": self.good_weight,
            "poor_weight": self.poor_weight,
            "gap_filled_weight": self.gap_filled_weight,
            "unknown_weight": self.unknown_weight,
            "good_share": self.good_share,
            "poor_share": self.poor_share,
            "gap_filled_share": self.gap_filled_share,
            "unknown_share": self.unknown_share,
        }


def weighted_quality_coverage(
    quality_flags: Sequence[Optional[int]],
    weights: Sequence[float],
) -> WeightedCoverageReport:
    """Area-weighted coverage from parallel flag / weight sequences.

    Weights must be finite and non-negative (pixel ground area times the
    fraction of the pixel inside the governorate, zero for water /
    flare-masked pixels if that is the series being assessed).  Lengths
    must match exactly -- silent truncation would corrupt the denominator.
    """
    if len(quality_flags) != len(weights):
        raise ValueError(
            f"flags/weights length mismatch: {len(quality_flags)} vs {len(weights)}"
        )
    sums = {"good": 0.0, "poor": 0.0, "gap_filled": 0.0, "unknown": 0.0}
    for flag, weight in zip(quality_flags, weights):
        if not _is_finite_number(weight) or float(weight) < 0:
            raise ValueError(f"weights must be finite and >= 0, got {weight!r}")
        sums[_flag_category(flag)] += float(weight)
    return WeightedCoverageReport(
        total_weight=math.fsum(sums.values()),
        good_weight=sums["good"],
        poor_weight=sums["poor"],
        gap_filled_weight=sums["gap_filled"],
        unknown_weight=sums["unknown"],
    )


def reference_radiance_coverage(
    quality_flags: Sequence[Optional[int]],
    reference_radiance: Sequence[float],
    *,
    area_weights: Optional[Sequence[float]] = None,
    lit_threshold: Optional[float] = None,
) -> Optional[float]:
    """Share of *reference* radiance sitting on good-quality pixels.

    ``reference_radiance`` is a frozen reference per pixel (reference-period
    radiance, e.g. from an annual composite or a prior-period median --
    never from the month being assessed, which would be circular).
    ``area_weights`` (pixel area x boundary fraction) defaults to 1 per
    pixel.  With ``lit_threshold`` given, only pixels whose reference
    radiance is at/above the threshold enter the denominator (the
    methodology's reference-lit mask); without it, all reference radiance
    counts, which is the stricter SOL-bias bound.

    Returns ``None`` when there is no reference radiance in scope (the
    gate is then undefined, not 100%).  Area coverage alone cannot bound
    SOL bias: missing pixels concentrated on a city can remove most of
    the light while area coverage stays above 90% (docs/calibration.md).
    This radiance-weighted share is what bounds that bias, under the
    assumption that the spatial distribution has not shifted radically
    since the reference period.
    """
    if len(quality_flags) != len(reference_radiance):
        raise ValueError(
            "flags/reference_radiance length mismatch: "
            f"{len(quality_flags)} vs {len(reference_radiance)}"
        )
    if area_weights is not None and len(area_weights) != len(quality_flags):
        raise ValueError(
            f"flags/area_weights length mismatch: {len(quality_flags)} vs {len(area_weights)}"
        )
    if lit_threshold is not None and (
        not _is_finite_number(lit_threshold) or float(lit_threshold) < 0
    ):
        raise ValueError(f"lit_threshold must be finite and >= 0, got {lit_threshold!r}")
    denominator = 0.0
    numerator = 0.0
    for i, (flag, radiance) in enumerate(zip(quality_flags, reference_radiance)):
        if not _is_finite_number(radiance) or float(radiance) < 0:
            raise ValueError(
                f"reference_radiance must be finite and >= 0, got {radiance!r}"
            )
        area = 1.0 if area_weights is None else area_weights[i]
        if not _is_finite_number(area) or float(area) < 0:
            raise ValueError(f"area_weights must be finite and >= 0, got {area!r}")
        if lit_threshold is not None and float(radiance) < float(lit_threshold):
            continue
        weight = float(radiance) * float(area)
        denominator += weight
        if _flag_category(flag) == "good":
            numerator += weight
    if denominator == 0:
        return None
    return numerator / denominator


def coverage_by_group(
    records: Iterable[tuple[str, str, Optional[int]]],
) -> dict[tuple[str, str], CoverageReport]:
    """Coverage per (governorate, month) from ``(governorate, month, flag)``.

    ``month`` is an opaque label here (use ``YYYY-MM``); grouping is exact,
    so inconsistent labels produce separate groups rather than merging.
    """
    grouped: dict[tuple[str, str], list[Optional[int]]] = {}
    for governorate, month, flag in records:
        grouped.setdefault((governorate, month), []).append(flag)
    return {key: quality_coverage(flags) for key, flags in sorted(grouped.items())}


# ---------------------------------------------------------------------------
# Daily-product QA decoding (VNP46A2, Collection 2)
# ---------------------------------------------------------------------------


def decode_qf_cloud_mask(value: int) -> dict:
    """Decode the packed ``QF_Cloud_Mask`` bit field.

    Bit layout: 0 day/night, 1-3 land/water background, 4-5 cloud-mask
    quality, 6-7 cloud detection confidence, 8 shadow, 9 cirrus,
    10 snow/ice surface.  (Aurora / lunar-eclipse bits exist in newer
    collections; they are exposed raw when present.)
    """
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"QF_Cloud_Mask must be a non-negative int, got {value!r}")
    # Bits 11 and 14+ are not decoded here; surface them raw so a product /
    # collection change cannot slip past the strict screen unnoticed.
    known_mask = 0b11111111111 | (1 << 12) | (1 << 13)  # bits 0-10, 12, 13
    return {
        "is_night": (value & 0b1) == 0,
        "land_water_background": (value >> 1) & 0b111,
        "cloud_mask_quality": (value >> 4) & 0b11,  # 0 poor .. 3 high
        "cloud_confidence": (value >> 6) & 0b11,  # 0 confident clear .. 3 confident cloudy
        "shadow_detected": bool((value >> 8) & 0b1),
        "cirrus_detected": bool((value >> 9) & 0b1),
        "snow_ice_surface": bool((value >> 10) & 0b1),
        "aurora": bool((value >> 12) & 0b1),
        "lunar_eclipse": bool((value >> 13) & 0b1),
        "undecoded_bits": value & ~known_mask,
    }


def is_high_quality_daily(
    mandatory_quality_flag: Optional[int],
    snow_flag: Optional[int],
    qf_cloud_mask: Optional[int],
    *,
    min_cloud_mask_quality: int = 2,
    allow_probably_clear: bool = True,
) -> bool:
    """Strict daily-pixel screen for VNP46A2 Collection 2.

    Requires mandatory quality 0 (high quality), no snow/ice, night,
    cloud-mask quality >= ``min_cloud_mask_quality``, confident-clear
    (or probably-clear when allowed), and no shadow/cirrus/snow-ice/
    aurora/lunar-eclipse bits.  Any missing input fails closed, as do
    booleans masquerading as flags and undecoded QF bits (verify the bit
    layout against the Collection 2 user guide on the first real file --
    if a routinely-set bit is legitimately benign, decode it explicitly
    rather than weakening this screen).  Land/water background is NOT
    screened here; the caller applies the land mask.
    """
    if (
        isinstance(min_cloud_mask_quality, bool)
        or not isinstance(min_cloud_mask_quality, int)
        or not 0 <= min_cloud_mask_quality <= 3
    ):
        raise ValueError(
            f"min_cloud_mask_quality must be an int in 0..3, got {min_cloud_mask_quality!r}"
        )
    for flag in (mandatory_quality_flag, snow_flag):
        if isinstance(flag, bool):
            return False
    if mandatory_quality_flag != 0 or snow_flag != 0 or qf_cloud_mask is None:
        return False
    qf = decode_qf_cloud_mask(qf_cloud_mask)
    max_cloud_confidence = 1 if allow_probably_clear else 0
    return (
        qf["is_night"]
        and qf["cloud_mask_quality"] >= min_cloud_mask_quality
        and qf["cloud_confidence"] <= max_cloud_confidence
        and not qf["shadow_detected"]
        and not qf["cirrus_detected"]
        and not qf["snow_ice_surface"]
        and not qf["aurora"]
        and not qf["lunar_eclipse"]
        and qf["undecoded_bits"] == 0
    )


# ---------------------------------------------------------------------------
# Gas-flare masking
# ---------------------------------------------------------------------------


def _validate_lat_lon(lat: float, lon: float) -> None:
    if not _is_finite_number(lat) or not (-90.0 <= float(lat) <= 90.0):
        raise ValueError(f"latitude out of range: {lat!r}")
    if not _is_finite_number(lon) or not (-180.0 <= float(lon) <= 180.0):
        raise ValueError(f"longitude out of range: {lon!r}")


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometres between two WGS84 points."""
    _validate_lat_lon(lat1, lon1)
    _validate_lat_lon(lat2, lon2)
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * _EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def build_flare_mask(
    pixel_coords: Sequence[tuple[float, float]],
    flare_points: Sequence[tuple[float, float]],
    *,
    radius_km: float = FLARE_RADIUS_PRIMARY_KM,
    allow_empty_flare_points: bool = False,
) -> list[bool]:
    """Return ``True`` for pixels within ``radius_km`` of any flare point.

    ``pixel_coords`` / ``flare_points`` are ``(lat, lon)`` pairs; the
    distance is from the pixel *centre* and the boundary is inclusive
    (``<= radius_km``).  A pixel whose footprint intersects the circle but
    whose centre lies outside is retained -- at small radii this boundary
    band is a material fraction of the masked area, so the centre rule
    must be stated wherever the mask is described, and a
    footprint-intersection variant checked as sensitivity on real data.

    The 5 km default is provisional project policy (see
    ``FLARE_RADIUS_PRIMARY_KM``): World Bank Syria / ADM2 precedent, with
    TEPAV's ~1.4 km Syria buffer as the main alternative.  Always run
    :func:`flare_mask_sensitivity` over
    ``FLARE_RADIUS_SENSITIVITY_KM`` and report how much the series moves.

    An empty ``flare_points`` raises by default: a failed/empty flare
    source must never silently produce an unmasked "flare-free" series.
    Pass ``allow_empty_flare_points=True`` only for a scope verified to
    contain no flare sites.

    Note: this is O(pixels x flares).  For a regular lat/lon raster use
    :func:`flare_mask_cells`, which windows each flare and is
    O(flares x window) with identical centre/inclusive-boundary semantics.
    """
    if not _is_finite_number(radius_km) or float(radius_km) < 0:
        raise ValueError(f"radius_km must be finite and >= 0, got {radius_km!r}")
    if not flare_points and not allow_empty_flare_points:
        raise ValueError(
            "flare_points is empty; refusing to build an unmasked flare mask "
            "(pass allow_empty_flare_points=True only for a verified flare-free scope)"
        )
    for lat, lon in flare_points:
        _validate_lat_lon(lat, lon)
    mask: list[bool] = []
    for lat, lon in pixel_coords:
        _validate_lat_lon(lat, lon)
        mask.append(
            any(haversine_km(lat, lon, f_lat, f_lon) <= radius_km for f_lat, f_lon in flare_points)
        )
    return mask


def flare_mask_cells(
    rows: int,
    cols: int,
    bbox_west: float,
    bbox_north: float,
    dx: float,
    dy: float,
    flare_points: Sequence[tuple[float, float]],
    *,
    radius_km: float = FLARE_RADIUS_PRIMARY_KM,
    allow_empty_flare_points: bool = False,
) -> set[tuple[int, int]]:
    """Set of ``(row, col)`` cells whose centres lie within ``radius_km``
    of a flare point, on a regular north-up lat/lon grid.

    The grid is ``rows`` x ``cols`` cells of ``dx`` degrees longitude by
    ``dy`` degrees latitude, with its north-west corner at
    (``bbox_north``, ``bbox_west``); cell ``(row, col)`` has centre
    ``lat = bbox_north - (row + 0.5) * dy``,
    ``lon = bbox_west + (col + 0.5) * dx``.

    Semantics are identical to :func:`build_flare_mask` over those cell
    centres -- pixel-centre distance, inclusive boundary
    (``<= radius_km``), and fail-closed refusal of an empty
    ``flare_points`` unless ``allow_empty_flare_points=True`` -- but each
    flare only visits the row/column window its radius can reach, so the
    cost is O(flares x window) instead of O(pixels x flares).  The window
    is the exact spherical bounding box of the radius circle (padded by a
    hair against floating-point edge loss); membership is always decided
    by :func:`haversine_km` on the cell centre, never by the window
    approximation.  Flares outside the grid still mask edge cells within
    the radius, and windows wrap across the antimeridian.

    The whole grid must lie inside valid lat/lon range (south edge
    ``>= -90``, east edge ``<= 180``); a grid spilling past a pole or the
    antimeridian is a caller bug and raises rather than silently
    clipping.  Masked cells must be excluded from numerator **and**
    denominator of any aggregate, with the masked share reported -- see
    :func:`masked_share`.
    """
    for name, value in (("rows", rows), ("cols", cols)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{name} must be a non-negative int, got {value!r}")
    _validate_lat_lon(bbox_north, bbox_west)
    for name, value in (("dx", dx), ("dy", dy)):
        if not _is_finite_number(value) or float(value) <= 0:
            raise ValueError(f"{name} must be finite and > 0, got {value!r}")
    if bbox_west + cols * dx > 180.0 + 1e-9:
        raise ValueError(
            f"grid east edge {bbox_west + cols * dx!r} exceeds longitude 180"
        )
    if bbox_north - rows * dy < -90.0 - 1e-9:
        raise ValueError(
            f"grid south edge {bbox_north - rows * dy!r} exceeds latitude -90"
        )
    if not _is_finite_number(radius_km) or float(radius_km) < 0:
        raise ValueError(f"radius_km must be finite and >= 0, got {radius_km!r}")
    if not flare_points and not allow_empty_flare_points:
        raise ValueError(
            "flare_points is empty; refusing to build an unmasked flare mask "
            "(pass allow_empty_flare_points=True only for a verified flare-free scope)"
        )
    for lat, lon in flare_points:
        _validate_lat_lon(lat, lon)

    masked: set[tuple[int, int]] = set()
    if rows == 0 or cols == 0 or not flare_points:
        return masked
    radius = float(radius_km)
    if radius >= math.pi * _EARTH_RADIUS_KM:
        # The circle covers the whole sphere; every centre qualifies.
        return {(row, col) for row in range(rows) for col in range(cols)}

    delta_rad = radius / _EARTH_RADIUS_KM
    delta_lat = math.degrees(delta_rad)
    # Padding only widens the candidate window; haversine decides.
    pad = 1e-9
    for f_lat, f_lon in flare_points:
        lat_min = max(-90.0, f_lat - delta_lat - pad)
        lat_max = min(90.0, f_lat + delta_lat + pad)
        # Centre lat = north - (row + 0.5) * dy must lie in [lat_min, lat_max].
        row_lo = max(0, math.ceil((bbox_north - lat_max) / dy - 0.5 - pad))
        row_hi = min(rows - 1, math.floor((bbox_north - lat_min) / dy - 0.5 + pad))
        if row_lo > row_hi:
            continue
        if f_lat - delta_lat <= -90.0 or f_lat + delta_lat >= 90.0:
            delta_lon = 180.0  # circle reaches a pole: every longitude
        else:
            # Exact spherical bound: max longitude offset on the circle.
            ratio = math.sin(delta_rad) / math.cos(math.radians(f_lat))
            delta_lon = math.degrees(math.asin(min(1.0, ratio))) + pad
        # The same longitude interval shifted by +-360 lets a flare just
        # across the antimeridian mask edge cells of this grid.
        for shift in (-360.0, 0.0, 360.0):
            lon_min = f_lon - delta_lon + shift
            lon_max = f_lon + delta_lon + shift
            if lon_max < bbox_west or lon_min > bbox_west + cols * dx:
                continue
            col_lo = max(0, math.ceil((lon_min - bbox_west) / dx - 0.5 - pad))
            col_hi = min(
                cols - 1, math.floor((lon_max - bbox_west) / dx - 0.5 + pad)
            )
            if col_lo > col_hi:
                continue
            for row in range(row_lo, row_hi + 1):
                centre_lat = bbox_north - (row + 0.5) * dy
                for col in range(col_lo, col_hi + 1):
                    if (row, col) in masked:
                        continue
                    centre_lon = bbox_west + (col + 0.5) * dx
                    if haversine_km(centre_lat, centre_lon, f_lat, f_lon) <= radius:
                        masked.add((row, col))
    return masked


def apply_mask(
    values: Sequence[Optional[float]],
    mask: Sequence[bool],
    *,
    fill: Optional[float] = None,
) -> list[Optional[float]]:
    """Replace masked entries with ``fill`` (default ``None`` = excluded).

    Lengths must match exactly; a silent zip-truncation would drop pixels
    from the denominator and inflate coverage, so it is an error.
    """
    if len(values) != len(mask):
        raise ValueError(f"values/mask length mismatch: {len(values)} vs {len(mask)}")
    if any(not isinstance(m, bool) for m in mask):
        raise ValueError("mask entries must be bool")
    return [fill if masked else value for value, masked in zip(values, mask)]


def masked_share(
    values: Sequence[Optional[float]],
    mask: Sequence[bool],
) -> dict:
    """How much of the light the flare mask removes.

    Returns pixel share and radiance share.  Radiance share is ``None``
    when there is no positive total radiance to share out.  ``None``
    values are ignored in radiance sums but counted in pixel totals.
    Values must be finite and non-negative: a share computed over negative
    retrieval noise or NaN is meaningless (decide the negative-value rule
    upstream, see docs/calibration.md) and must not pass silently.
    """
    if len(values) != len(mask):
        raise ValueError(f"values/mask length mismatch: {len(values)} vs {len(mask)}")
    if any(not isinstance(m, bool) for m in mask):
        raise ValueError("mask entries must be bool")
    for value in values:
        if value is not None and (not _is_finite_number(value) or float(value) < 0):
            raise ValueError(f"values must be finite and >= 0 or None, got {value!r}")
    total_pixels = len(values)
    masked_pixels = sum(1 for m in mask if m)
    total_radiance = math.fsum(float(v) for v in values if v is not None)
    masked_radiance = math.fsum(
        float(v) for v, m in zip(values, mask) if m and v is not None
    )
    return {
        "total_pixels": total_pixels,
        "masked_pixels": masked_pixels,
        "masked_pixel_share": masked_pixels / total_pixels if total_pixels else None,
        "total_radiance": total_radiance,
        "masked_radiance": masked_radiance,
        "masked_radiance_share": (
            masked_radiance / total_radiance if total_radiance > 0 else None
        ),
        "retained_radiance": total_radiance - masked_radiance,
        "retained_radiance_share": (
            (total_radiance - masked_radiance) / total_radiance
            if total_radiance > 0 else None
        ),
    }


def flare_mask_sensitivity(
    pixel_coords: Sequence[tuple[float, float]],
    flare_points: Sequence[tuple[float, float]],
    values: Sequence[Optional[float]],
    *,
    radii_km: Sequence[float] = FLARE_RADIUS_SENSITIVITY_KM,
) -> list[dict]:
    """Masked/retained radiance at each candidate flare radius.

    One row per radius (ascending, duplicates rejected), each row carrying
    ``radius_km`` plus :func:`masked_share` fields.  Masked share is
    monotonically non-decreasing in radius by construction; the decision
    input is *how much* retained radiance moves between radii -- if the
    1.4 km and 5 km retained series differ materially, the radius choice
    is load-bearing and must be frozen from the radial profile, with the
    range published (docs/calibration.md).
    """
    if len(pixel_coords) != len(values):
        raise ValueError(
            f"pixel_coords/values length mismatch: {len(pixel_coords)} vs {len(values)}"
        )
    radii = [float(r) if _is_finite_number(r) else None for r in radii_km]
    if not radii or any(r is None or r < 0 for r in radii):
        raise ValueError(f"radii_km must be non-empty, finite and >= 0, got {radii_km!r}")
    if radii != sorted(radii) or len(set(radii)) != len(radii):
        raise ValueError(f"radii_km must be strictly ascending, got {radii_km!r}")
    rows: list[dict] = []
    for radius in radii:
        mask = build_flare_mask(pixel_coords, flare_points, radius_km=radius)
        rows.append({"radius_km": radius, **masked_share(values, mask)})
    return rows


# ---------------------------------------------------------------------------
# Outliers and missing months
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Anomaly:
    index: int
    value: float
    robust_z: Optional[float]  # None when MAD == 0 (z undefined)
    reason: str


def detect_outliers(
    values: Sequence[Optional[float]],
    *,
    threshold: float = 3.5,
) -> list[Anomaly]:
    """Flag outliers by modified z-score (median / MAD), Iglewicz-Hoaglin.

    ``None`` entries are skipped (they are missing, not outliers).  When
    MAD is 0 (more than half the values identical -- common for dark
    governorates), no z-score is fabricated: the detector falls back to a
    1.5*IQR fence, and with MAD == IQR == 0 any deviation from a constant
    series is reported for human review rather than auto-removed.
    Flagging is advisory: callers must not drop flagged months silently.
    Do not run this on a raw seasonal monthly series and treat flags as
    errors: seasonality alone can flag ordinary summer/winter months.
    Apply it to year-over-year changes or same-month residuals, with at
    least ~24 months, and investigate flags against coverage, flare and
    event records (docs/calibration.md).
    """
    if not _is_finite_number(threshold) or float(threshold) <= 0:
        raise ValueError(f"threshold must be finite and > 0, got {threshold!r}")
    for value in values:
        if value is not None and not _is_finite_number(value):
            raise ValueError(f"values must be finite numbers or None, got {value!r}")
    present = [(i, float(v)) for i, v in enumerate(values) if v is not None]
    if len(present) < 4:
        return []  # too few points to judge; absence of flags != clean
    nums = [v for _, v in present]
    median = statistics.median(nums)
    mad = statistics.median([abs(v - median) for v in nums])
    anomalies: list[Anomaly] = []
    if mad > 0:
        for i, v in present:
            z = 0.6745 * (v - median) / mad
            if abs(z) > threshold:
                anomalies.append(Anomaly(i, v, z, f"|modified z|={abs(z):.2f} > {threshold}"))
    else:
        q1, _, q3 = statistics.quantiles(nums, n=4, method="inclusive")
        iqr = q3 - q1
        for i, v in present:
            if iqr > 0:
                if v < q1 - 1.5 * iqr or v > q3 + 1.5 * iqr:
                    anomalies.append(Anomaly(i, v, None, "outside 1.5*IQR fence (MAD=0)"))
            elif v != median:
                anomalies.append(
                    Anomaly(
                        i, v, None,
                        "deviates from constant series (MAD=IQR=0); review manually",
                    )
                )
    return anomalies


def _parse_month(month: str) -> tuple[int, int]:
    # Strict YYYY-MM, matching indicators.py: "2024-1" must not validate
    # here and then fail to match the canonical "2024-01" label, which
    # would fabricate a missing month.
    if not isinstance(month, str) or not _MONTH_RE.match(month):
        raise ValueError(f"month must be YYYY-MM with MM in 01..12, got {month!r}")
    year, mon = int(month[:4]), int(month[5:7])
    return year, mon


def _format_month(year: int, mon: int) -> str:
    return f"{year:04d}-{mon:02d}"


def find_missing_months(
    present_months: Iterable[str],
    start: str,
    end: str,
) -> list[str]:
    """Months in the inclusive ``[start, end]`` range absent from the input.

    Months are ``YYYY-MM`` strings.  A month present with a ``None`` value
    upstream is still "present" here -- combine with coverage assessment
    to catch present-but-unusable months.
    """
    start_y, start_m = _parse_month(start)
    end_y, end_m = _parse_month(end)
    if (start_y, start_m) > (end_y, end_m):
        raise ValueError(f"start {start!r} is after end {end!r}")
    present = set()
    for month in present_months:
        _parse_month(month)  # validate format loudly
        present.add(month)
    missing: list[str] = []
    year, mon = start_y, start_m
    while (year, mon) <= (end_y, end_m):
        label = _format_month(year, mon)
        if label not in present:
            missing.append(label)
        mon += 1
        if mon == 13:
            year, mon = year + 1, 1
    return missing


def detect_temporal_anomalies(
    series: Mapping[str, Optional[float]],
    *,
    threshold: float = 3.5,
) -> dict[str, Anomaly]:
    """Outlier months in a ``{YYYY-MM: value}`` series, keyed by month.

    Months are sorted chronologically before detection; ``None`` months are
    skipped by the detector but keep their place in the timeline (use
    :func:`find_missing_months` for gaps).  Advisory only -- a real shock
    (blackout, displacement, flare restart) looks exactly like an outlier,
    so flagged months are investigated, not deleted.
    """
    months = sorted(series, key=_parse_month)
    values = [series[m] for m in months]
    return {months[a.index]: a for a in detect_outliers(values, threshold=threshold)}


# ---------------------------------------------------------------------------
# Month acceptance
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MonthAcceptancePolicy:
    """Project-policy thresholds for accepting a governorate-month.

    Provisional defaults implement docs/methodology.md section 4.3 --
    they are NOT published constants and NOT yet calibrated on Syrian
    data (none ingested).  Synthetic missingness experiments
    (docs/calibration.md) show why both gates are needed: area coverage
    alone cannot bound SOL bias when missing pixels concentrate on lit
    areas, and the reference-radiance gate alone cannot see newly lit
    areas absent from the reference.

    * accept (headline): good-quality area share >= 0.90, reference-lit
      radiance coverage >= 0.95, gap-filled share <= 0.05, unknown
      share <= 0.01;
    * warn (publish flagged "low quality", exclude from headline change
      calculations and rankings): good area 0.80-0.90, or reference-lit
      coverage 0.90-0.95, or gap-filled > 0.05, or unknown > 0.01, or
      reference-lit coverage not supplied (headline cannot be verified);
    * reject (value is missing -- a gap, never a zero): good area < 0.80,
      or reference-lit coverage < 0.90, or gap-filled > 0.20, or unknown
      > 0.05, or empty scope.

    The gap-filled reject bound is redundant given the good-area floor
    (shares sum to 1) and is kept as an explicit integrity check.  The
    unknown-share gates exist because unknown flags mean fill values or
    an unrecognised product/collection -- a parsing integrity problem,
    not ordinary cloud.  Revisit once, after the first real winter and
    summer months, by the pre-registered rule in docs/calibration.md:
    judge thresholds by how many months are lost and by measured bias
    proxies, never by which trend they produce.
    """

    min_good_share_accept: float = 0.90
    max_gap_filled_share_accept: float = 0.05
    max_unknown_share_accept: float = 0.01
    min_lit_coverage_accept: float = 0.95
    min_good_share_reject_below: float = 0.80
    max_gap_filled_share_reject_above: float = 0.20
    max_unknown_share_reject_above: float = 0.05
    min_lit_coverage_reject_below: float = 0.90

    def __post_init__(self) -> None:
        for name in (
            "min_good_share_accept", "max_gap_filled_share_accept",
            "max_unknown_share_accept", "min_lit_coverage_accept",
            "min_good_share_reject_below", "max_gap_filled_share_reject_above",
            "max_unknown_share_reject_above", "min_lit_coverage_reject_below",
        ):
            value = getattr(self, name)
            if not _is_finite_number(value) or not 0.0 <= float(value) <= 1.0:
                raise ValueError(f"{name} must be a share in [0, 1], got {value!r}")
        if self.min_good_share_reject_below > self.min_good_share_accept:
            raise ValueError("good-share reject floor must be <= accept threshold")
        if self.min_lit_coverage_reject_below > self.min_lit_coverage_accept:
            raise ValueError("lit-coverage reject floor must be <= accept threshold")
        if self.max_gap_filled_share_accept > self.max_gap_filled_share_reject_above:
            raise ValueError("gap-filled accept bound must be <= reject bound")
        if self.max_unknown_share_accept > self.max_unknown_share_reject_above:
            raise ValueError("unknown accept bound must be <= reject bound")


@dataclass(frozen=True)
class MonthDecision:
    status: str  # "accept" | "warn" | "reject"
    reasons: list[str] = field(default_factory=list)


def assess_month(
    coverage: Union[CoverageReport, WeightedCoverageReport],
    policy: MonthAcceptancePolicy = MonthAcceptancePolicy(),
    *,
    lit_coverage_share: Optional[float] = None,
) -> MonthDecision:
    """Accept / warn / reject one governorate-month from its coverage.

    ``coverage`` should be area-weighted
    (:class:`WeightedCoverageReport`) over assessable land -- for the
    flare-free series, land outside the flare mask, with the flare-masked
    area/radiance shares reported separately.  ``lit_coverage_share`` is
    :func:`reference_radiance_coverage` against the frozen reference;
    without it a month can at best "warn", because the headline gate in
    methodology 4.3 cannot be verified from area coverage alone.

    An empty scope (no pixels / zero area) is always a reject: there is
    nothing to publish and a share would be undefined.  Every non-accept
    decision carries human-readable reasons for the audit log.  Boundary
    values are inclusive on the accept side (exactly 0.90 good area and
    exactly 0.95 lit coverage can accept; exactly 0.80 / 0.90 warn
    rather than reject).
    """
    if lit_coverage_share is not None and (
        not _is_finite_number(lit_coverage_share)
        or not 0.0 <= float(lit_coverage_share) <= 1.0
    ):
        raise ValueError(
            f"lit_coverage_share must be a share in [0, 1] or None, got {lit_coverage_share!r}"
        )
    if not coverage.total:
        return MonthDecision("reject", ["no pixels/area in scope (empty governorate-month)"])
    good = coverage.good_share or 0.0
    gap = coverage.gap_filled_share or 0.0
    unknown = coverage.unknown_share or 0.0

    reject_reasons: list[str] = []
    if good < policy.min_good_share_reject_below:
        reject_reasons.append(
            f"good_share {good:.3f} < {policy.min_good_share_reject_below:.3f}"
        )
    if gap > policy.max_gap_filled_share_reject_above:
        reject_reasons.append(
            f"gap_filled_share {gap:.3f} > {policy.max_gap_filled_share_reject_above:.3f}"
        )
    if unknown > policy.max_unknown_share_reject_above:
        reject_reasons.append(
            f"unknown_share {unknown:.3f} > {policy.max_unknown_share_reject_above:.3f}"
        )
    if (
        lit_coverage_share is not None
        and lit_coverage_share < policy.min_lit_coverage_reject_below
    ):
        reject_reasons.append(
            f"lit_coverage_share {lit_coverage_share:.3f} < "
            f"{policy.min_lit_coverage_reject_below:.3f}"
        )
    if reject_reasons:
        return MonthDecision("reject", reject_reasons)

    warn_reasons: list[str] = []
    if good < policy.min_good_share_accept:
        warn_reasons.append(
            f"good_share {good:.3f} < accept threshold {policy.min_good_share_accept:.3f}"
        )
    if gap > policy.max_gap_filled_share_accept:
        warn_reasons.append(
            f"gap_filled_share {gap:.3f} > accept threshold "
            f"{policy.max_gap_filled_share_accept:.3f}"
        )
    if unknown > policy.max_unknown_share_accept:
        warn_reasons.append(
            f"unknown_share {unknown:.3f} > accept threshold "
            f"{policy.max_unknown_share_accept:.3f}"
        )
    if lit_coverage_share is None:
        warn_reasons.append(
            "lit_coverage_share not supplied; headline gate unverified"
        )
    elif lit_coverage_share < policy.min_lit_coverage_accept:
        warn_reasons.append(
            f"lit_coverage_share {lit_coverage_share:.3f} < accept threshold "
            f"{policy.min_lit_coverage_accept:.3f}"
        )
    if warn_reasons:
        return MonthDecision("warn", warn_reasons)
    return MonthDecision("accept", [])
