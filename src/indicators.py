"""Pure indicator functions for the Syrian Night Lighting Indicator.

Design rules (see ``docs/indicators.md`` for the full methodology):

* Pure functions only: no I/O, no network, no global state, stdlib only.
* Missing data is ``None`` and is never silently treated as zero.  A result
  that cannot be computed from the available observations is ``None``,
  which is distinct from a genuine observed zero.
* Radiance / level values must be finite and non-negative.  ``NaN``,
  infinities, booleans, strings and negative values raise ``ValueError``
  (or ``TypeError`` for non-numeric types) instead of propagating quietly.
* Every threshold is an explicit, required argument and is echoed back in
  the result object, so a published lit-area figure always carries the
  threshold that produced it.
* Monthly series are keyed by strict ``"YYYY-MM"`` period strings.  Gaps
  (a calendar month absent from the series, or present with value
  ``None``) break month-over-month changes and moving averages: the
  affected results are ``None``, never computed across the gap.
* Percent changes are returned in percent units: ``10.0`` means +10%,
  not a 0.10 fraction.  Shares are returned as fractions in ``[0, 1]``.

There is deliberately no per-capita function in this module.  See
``docs/indicators.md`` ("لماذا لا نصيب فرد") for why a per-capita figure
must not be published without a reliable, up-to-date population
denominator.
"""

from __future__ import annotations

import math
import re
import statistics
from dataclasses import dataclass
from typing import Iterable, Mapping, Optional, Sequence, Union

__all__ = [
    "AggregateResult",
    "LitAreaResult",
    "total_radiance",
    "mean_radiance",
    "median_radiance",
    "lit_area",
    "lit_area_by_thresholds",
    "governorate_share",
    "governorate_shares",
    "absolute_change",
    "percent_change",
    "month_over_month_change",
    "year_over_year_change",
    "moving_average",
    "moving_average_3m",
    "moving_average_12m",
    "base_index",
]

# A monthly series: mapping "YYYY-MM" -> level value or None (missing),
# or an iterable of (period, value) pairs (duplicates are rejected).
SeriesInput = Union[
    Mapping[str, Optional[float]],
    Iterable[tuple[str, Optional[float]]],
]

_PERIOD_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AggregateResult:
    """An aggregate over pixel/observation values.

    ``value`` is ``None`` when there were no valid observations; it is a
    genuine ``0.0`` only when valid observations actually sum/average to
    zero.  ``n_valid`` / ``n_missing`` make the coverage behind the number
    explicit so callers can apply their own minimum-coverage rule before
    publishing.
    """

    value: Optional[float]
    n_valid: int
    n_missing: int


@dataclass(frozen=True)
class LitAreaResult:
    """Lit area at one declared radiance threshold.

    A pixel counts as lit when ``radiance > threshold`` (strictly,
    per docs/methodology.md 3.2: lit means L > 1 / > 5 / > 10).  ``area_km2``
    is ``None`` (unknown, not zero) when there were no valid pixels.
    ``lit_fraction_of_valid`` is the lit share of the *valid* pixel area,
    also ``None`` when there were no valid pixels.
    """

    area_km2: Optional[float]
    lit_pixel_count: int
    n_valid: int
    n_missing: int
    threshold: float
    pixel_area_km2: float
    lit_fraction_of_valid: Optional[float]


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def _validate_level(value: object, *, name: str) -> Optional[float]:
    """Return ``value`` as a float, ``None`` for missing, else raise."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a number or None, got {type(value).__name__}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite, got {number!r}")
    if number < 0:
        raise ValueError(f"{name} must be non-negative, got {number!r}")
    return number


def _clean_values(values: Iterable[Optional[float]]) -> tuple[list[float], int]:
    """Split an iterable into (valid values, missing count), validating each."""
    if isinstance(values, (str, bytes, Mapping)):
        raise TypeError("values must be an iterable of numbers/None, not a string or mapping")
    valid: list[float] = []
    n_missing = 0
    for raw in values:
        number = _validate_level(raw, name="value")
        if number is None:
            n_missing += 1
        else:
            valid.append(number)
    return valid, n_missing


def _period_to_index(period: object) -> int:
    """Convert a strict ``YYYY-MM`` period to a monotonic month index."""
    if not isinstance(period, str):
        raise TypeError(f"period must be a 'YYYY-MM' string, got {type(period).__name__}")
    match = _PERIOD_RE.match(period)
    if match is None:
        raise ValueError(f"period must match 'YYYY-MM' with month 01-12, got {period!r}")
    year, month = int(match.group(1)), int(match.group(2))
    return year * 12 + (month - 1)


def _index_to_period(index: int) -> str:
    year, month = divmod(index, 12)
    return f"{year:04d}-{month + 1:02d}"


def _clean_series(series: SeriesInput) -> dict[int, Optional[float]]:
    """Normalise a series to ``{month_index: value|None}``, rejecting dupes."""
    if isinstance(series, Mapping):
        items = list(series.items())
    else:
        items = list(series)  # iterable of (period, value) pairs
    cleaned: dict[int, Optional[float]] = {}
    for period, raw in items:
        index = _period_to_index(period)
        if index in cleaned:
            raise ValueError(f"duplicate period in series: {period!r}")
        cleaned[index] = _validate_level(raw, name=f"value[{period!r}]")
    return cleaned


# ---------------------------------------------------------------------------
# Pixel-level aggregates: total / mean / median radiance, lit area
# ---------------------------------------------------------------------------


def total_radiance(values: Iterable[Optional[float]]) -> AggregateResult:
    """Sum of radiance over valid pixels (``None`` entries are missing).

    The caller is responsible for passing only the pixels that belong to
    the region/period and for deciding, from ``n_valid``/``n_missing``,
    whether coverage is sufficient to publish the total.  Missing pixels
    are excluded from the sum, so a total over partial coverage is a
    lower bound, not a complete total — it is never rescaled silently.
    """
    valid, n_missing = _clean_values(values)
    if not valid:
        return AggregateResult(value=None, n_valid=0, n_missing=n_missing)
    return AggregateResult(value=math.fsum(valid), n_valid=len(valid), n_missing=n_missing)


def mean_radiance(values: Iterable[Optional[float]]) -> AggregateResult:
    """Arithmetic mean radiance over valid pixels; ``None`` if none valid."""
    valid, n_missing = _clean_values(values)
    if not valid:
        return AggregateResult(value=None, n_valid=0, n_missing=n_missing)
    return AggregateResult(
        value=math.fsum(valid) / len(valid), n_valid=len(valid), n_missing=n_missing
    )


def median_radiance(values: Iterable[Optional[float]]) -> AggregateResult:
    """Median radiance over valid pixels; ``None`` if none valid.

    The median is reported alongside the mean because radiance
    distributions are typically highly skewed by a small number of very
    bright pixels.
    """
    valid, n_missing = _clean_values(values)
    if not valid:
        return AggregateResult(value=None, n_valid=0, n_missing=n_missing)
    return AggregateResult(
        value=float(statistics.median(valid)), n_valid=len(valid), n_missing=n_missing
    )


def _validate_threshold(threshold: object) -> float:
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
        raise TypeError("threshold must be a number")
    number = float(threshold)
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"threshold must be finite and non-negative, got {number!r}")
    return number


def _validate_pixel_area(pixel_area_km2: object) -> float:
    if isinstance(pixel_area_km2, bool) or not isinstance(pixel_area_km2, (int, float)):
        raise TypeError("pixel_area_km2 must be a number")
    number = float(pixel_area_km2)
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"pixel_area_km2 must be finite and > 0, got {number!r}")
    return number


def lit_area(
    values: Iterable[Optional[float]],
    *,
    pixel_area_km2: float,
    threshold: float,
) -> LitAreaResult:
    """Area of pixels with ``radiance > threshold`` (strict).

    Both ``pixel_area_km2`` and ``threshold`` are required keyword
    arguments with no defaults: a lit-area figure is meaningless unless
    the threshold (in the same radiance units as ``values``) and the
    assumed pixel area are declared alongside it.  A single constant
    pixel area is an approximation — true pixel ground area varies with
    latitude and with the product grid — so the caller must state how
    ``pixel_area_km2`` was derived (see ``docs/indicators.md``).
    """
    area_per_pixel = _validate_pixel_area(pixel_area_km2)
    declared_threshold = _validate_threshold(threshold)
    valid, n_missing = _clean_values(values)
    lit_count = sum(1 for v in valid if v > declared_threshold)
    if not valid:
        return LitAreaResult(
            area_km2=None,
            lit_pixel_count=0,
            n_valid=0,
            n_missing=n_missing,
            threshold=declared_threshold,
            pixel_area_km2=area_per_pixel,
            lit_fraction_of_valid=None,
        )
    return LitAreaResult(
        area_km2=lit_count * area_per_pixel,
        lit_pixel_count=lit_count,
        n_valid=len(valid),
        n_missing=n_missing,
        threshold=declared_threshold,
        pixel_area_km2=area_per_pixel,
        lit_fraction_of_valid=lit_count / len(valid),
    )


def lit_area_by_thresholds(
    values: Iterable[Optional[float]],
    *,
    pixel_area_km2: float,
    thresholds: Sequence[float],
) -> tuple[LitAreaResult, ...]:
    """Lit area at several declared thresholds, for sensitivity analysis.

    Results are returned in the caller's threshold order.  Lit area is
    monotonically non-increasing as the threshold rises; publishing this
    curve (rather than a single threshold) shows how much of a headline
    change is an artefact of threshold choice.  ``values`` is consumed
    once and materialised, so generators are safe here.
    """
    if not thresholds:
        raise ValueError("thresholds must contain at least one declared threshold")
    declared = [_validate_threshold(t) for t in thresholds]
    if len(set(declared)) != len(declared):
        raise ValueError("thresholds must not contain duplicates")
    materialised = list(values)
    return tuple(
        lit_area(materialised, pixel_area_km2=pixel_area_km2, threshold=t) for t in declared
    )


# ---------------------------------------------------------------------------
# Governorate shares
# ---------------------------------------------------------------------------


def governorate_share(
    value: Optional[float], national_total: Optional[float]
) -> Optional[float]:
    """One governorate's share of a national total, as a fraction in [0, 1].

    Returns ``None`` when either input is missing or the national total
    is zero (share undefined, not 0).  Raises ``ValueError`` if the part
    exceeds the total, which indicates inconsistent inputs (e.g. part and
    total computed over different coverage) rather than a real share.
    """
    part = _validate_level(value, name="value")
    total = _validate_level(national_total, name="national_total")
    if part is None or total is None or total == 0:
        return None
    if part > total:
        raise ValueError(f"governorate value {part!r} exceeds national total {total!r}")
    return part / total


def governorate_shares(
    values_by_governorate: Mapping[str, Optional[float]],
) -> dict[str, Optional[float]]:
    """Shares of the summed total for every governorate, as fractions.

    All-or-nothing: if any governorate is missing (``None``) the national
    denominator is incomplete, so every share is ``None`` rather than
    silently renormalising over the observed governorates only.  The
    same applies when the summed total is zero.  When shares are
    computed they sum to 1 (up to floating-point rounding).
    """
    if not isinstance(values_by_governorate, Mapping):
        raise TypeError("values_by_governorate must be a mapping of name -> value/None")
    cleaned: dict[str, Optional[float]] = {}
    for name, raw in values_by_governorate.items():
        if not isinstance(name, str) or not name:
            raise ValueError(f"governorate name must be a non-empty string, got {name!r}")
        cleaned[name] = _validate_level(raw, name=f"value[{name!r}]")
    if any(v is None for v in cleaned.values()):
        return {name: None for name in cleaned}
    total = math.fsum(v for v in cleaned.values() if v is not None)
    if total == 0:
        return {name: None for name in cleaned}
    return {name: (v / total if v is not None else None) for name, v in cleaned.items()}


# ---------------------------------------------------------------------------
# Changes: absolute, percent, month-over-month, year-over-year
# ---------------------------------------------------------------------------


def absolute_change(
    current: Optional[float], previous: Optional[float]
) -> Optional[float]:
    """``current - previous``; ``None`` if either side is missing."""
    cur = _validate_level(current, name="current")
    prev = _validate_level(previous, name="previous")
    if cur is None or prev is None:
        return None
    return cur - prev


def percent_change(
    current: Optional[float], previous: Optional[float]
) -> Optional[float]:
    """Percent change from ``previous`` to ``current``, in percent units.

    ``10.0`` means +10%.  Returns ``None`` when either side is missing
    or ``previous`` is zero — including 0 -> 0, where the percent change
    is undefined, not 0%.  Callers should report the absolute change
    alongside, especially when the base is small and percents explode.
    """
    cur = _validate_level(current, name="current")
    prev = _validate_level(previous, name="previous")
    if cur is None or prev is None or prev == 0:
        return None
    return (cur - prev) / prev * 100.0


def _lagged_percent_change(series: SeriesInput, *, lag_months: int) -> dict[str, Optional[float]]:
    cleaned = _clean_series(series)
    result: dict[str, Optional[float]] = {}
    for index in sorted(cleaned):
        # The comparison month must be the exact calendar lag.  If it is
        # absent from the series (a gap) or present-but-missing, the
        # change is None; we never fall back to "the last available
        # month", which would silently change the comparison span.
        previous = cleaned.get(index - lag_months)
        result[_index_to_period(index)] = percent_change(cleaned[index], previous)
    return result


def month_over_month_change(series: SeriesInput) -> dict[str, Optional[float]]:
    """Percent change vs the immediately preceding calendar month.

    One entry per period present in ``series`` (sorted by period).  The
    first period, any period whose previous calendar month is absent or
    ``None``, and any period whose previous month is zero get ``None``.
    """
    return _lagged_percent_change(series, lag_months=1)


def year_over_year_change(series: SeriesInput) -> dict[str, Optional[float]]:
    """Percent change vs the same calendar month one year earlier.

    Same gap/zero rules as :func:`month_over_month_change`, with a
    12-month lag.  Year-over-year comparison is the safer headline for
    night lights because it holds seasonality roughly constant.
    """
    return _lagged_percent_change(series, lag_months=12)


# ---------------------------------------------------------------------------
# Moving averages (gap-aware) and base=100 index
# ---------------------------------------------------------------------------


def moving_average(series: SeriesInput, window: int) -> dict[str, Optional[float]]:
    """Trailing moving average over ``window`` consecutive calendar months.

    The value at month *t* is the mean of months ``t-window+1 .. t`` and
    is computed only when **all** of those calendar months are present
    in the series with non-missing values.  A single gap or ``None``
    inside the window makes the result ``None`` — the average never
    silently spans a gap or averages over fewer months than declared.
    """
    if isinstance(window, bool) or not isinstance(window, int):
        raise TypeError("window must be an integer number of months")
    if window < 1:
        raise ValueError(f"window must be >= 1, got {window}")
    cleaned = _clean_series(series)
    result: dict[str, Optional[float]] = {}
    for index in sorted(cleaned):
        window_values = [cleaned.get(index - offset) for offset in range(window)]
        if any(v is None for v in window_values):
            result[_index_to_period(index)] = None
        else:
            result[_index_to_period(index)] = math.fsum(
                v for v in window_values if v is not None
            ) / window
    return result


def moving_average_3m(series: SeriesInput) -> dict[str, Optional[float]]:
    """Trailing 3-month moving average; see :func:`moving_average`."""
    return moving_average(series, 3)


def moving_average_12m(series: SeriesInput) -> dict[str, Optional[float]]:
    """Trailing 12-month moving average; see :func:`moving_average`."""
    return moving_average(series, 12)


def base_index(
    series: SeriesInput, base_periods: Union[str, Sequence[str]]
) -> dict[str, Optional[float]]:
    """Rebase a series so the mean of ``base_periods`` equals 100.

    ``base_periods`` is one ``"YYYY-MM"`` period or a sequence of them
    (e.g. the 12 months of a base year, which is preferable to a single
    month because it averages out seasonality and one-off noise).

    Rules:
    * Empty ``base_periods`` or a base period absent from the series
      raises ``ValueError`` — a declared base that does not exist is a
      configuration error (often a typo), not missing data.
    * If any base period is present but ``None``, or the base mean is
      zero, every index value is ``None`` (the base is undefined).
    * A missing month in the series maps to ``None``; other months are
      ``value / base_mean * 100``.
    """
    cleaned = _clean_series(series)
    if isinstance(base_periods, str):
        declared = [base_periods]
    else:
        declared = list(base_periods)
    if not declared:
        raise ValueError("base_periods must declare at least one base period")
    base_indices = [_period_to_index(p) for p in declared]
    if len(set(base_indices)) != len(base_indices):
        raise ValueError("base_periods must not contain duplicates")
    absent = [p for p, i in zip(declared, base_indices) if i not in cleaned]
    if absent:
        raise ValueError(f"base period(s) absent from series: {absent!r}")
    base_values = [cleaned[i] for i in base_indices]
    if any(v is None for v in base_values):
        return {_index_to_period(i): None for i in sorted(cleaned)}
    base_mean = math.fsum(v for v in base_values if v is not None) / len(base_values)
    if base_mean == 0:
        return {_index_to_period(i): None for i in sorted(cleaned)}
    return {
        _index_to_period(i): (cleaned[i] / base_mean * 100.0 if cleaned[i] is not None else None)
        for i in sorted(cleaned)
    }
