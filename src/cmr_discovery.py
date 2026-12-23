#!/usr/bin/env python3
"""Keyless NASA CMR granule discovery for the Syrian Night Lighting Indicator.

Discovers monthly Black Marble granules (VNP46A3 / Suomi-NPP and
VJ146A3 / NOAA-20) covering Syria via NASA's Common Metadata Repository
(CMR) Search API.

Scope and guarantees
--------------------
* **Discovery only.** This module queries CMR *metadata* and parses the
  links CMR returns. It never downloads radiance files (no ``.h5``
  payload is ever fetched) and never sends any credential, token or
  Authorization header. CMR search is public and needs no API key;
  downloading the data files later is a separate, authenticated step
  that lives outside this module.
* **Free only.** Standard library only; no third-party dependency and
  no paid service.
* **Gaps are gaps.** A month/tile with no granule is reported as
  ``"missing"`` in the coverage matrix. Nothing here converts a
  missing granule into a zero radiance value.
* **Server filter + client filter.** CMR is queried with a Syria
  bounding box and a temporal window, then every returned granule is
  re-checked client-side (product, tile, month). This matters because
  CMR temporal search is overlap-based: querying Jan-Mar 2025 also
  returns the Dec 2024 granule whose ``time_end`` touches
  2025-01-01T00:00:00Z (verified live, see docs/cmr-discovery.md).

Syria tiles
-----------
Black Marble uses 10x10 degree lat/lon tiles named ``hXXvYY`` where
``h = floor((lon + 180) / 10)`` and ``v = floor((90 - lat) / 10)``.
Syria (approx. 35.7-42.4E, 32.0-37.3N) spans exactly two tiles:
``h21v05`` (30-40E, 30-40N) and ``h22v05`` (40-50E, 30-40N), confirmed
against live CMR granule polygons.

CLI
---
    python3 src/cmr_discovery.py --start 2025-01 --end 2025-03
    python3 src/cmr_discovery.py --product VJ146A3 --start 2024-01 --end 2024-12

Prints one JSON document to stdout. Exit code 0 on success (gaps are
data, not an error), 2 on usage or CMR failure (JSON error on stderr).
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Callable, Iterable, Optional, Sequence

CMR_GRANULES_URL = "https://cmr.earthdata.nasa.gov/search/granules.json"
USER_AGENT = "Syrian-Night-Lighting-Indicator/cmr-discovery (metadata only; no auth)"

# Syria bounding box: (west, south, east, north) in degrees. Deliberately
# a little generous; the authoritative filter is the tile check below.
SYRIA_BBOX = (35.7, 32.0, 42.4, 37.3)
SYRIA_TILES = ("h21v05", "h22v05")

# CMR collection version. NOTE: CMR wants "2"; the filename embeds "002"
# and querying version=002 returns zero hits (verified live).
DEFAULT_VERSION = "2"

MAX_PAGE_SIZE = 2000  # documented CMR cap
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


@dataclass(frozen=True)
class Product:
    short_name: str
    platform: str
    record_start: str  # first month "YYYY-MM" in the CMR collection
    role: str


PRODUCTS = {
    "VNP46A3": Product(
        short_name="VNP46A3",
        platform="Suomi-NPP",
        record_start="2012-01",
        role="long record / historical baseline",
    ),
    "VJ146A3": Product(
        short_name="VJ146A3",
        platform="NOAA-20 (JPSS-1)",
        record_start="2018-01",
        role="forward-looking primary sensor",
    ),
}
# Forward-looking first: NOAA-20 is the primary going forward, SNPP is
# the long historical record. Both are discovered; neither is silently
# substituted for the other.
DEFAULT_PRODUCTS = ("VJ146A3", "VNP46A3")


class CMRError(RuntimeError):
    """CMR request failed after retries, or returned an unusable payload."""

    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


# --------------------------------------------------------------------------
# Tiles and months
# --------------------------------------------------------------------------

_TILE_RE = re.compile(r"^h(\d{2})v(\d{2})$")


def tile_for_lonlat(lon: float, lat: float) -> str:
    """Black Marble 10-degree tile id containing a lon/lat point."""
    if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
        raise ValueError(f"lon/lat out of range: {lon}, {lat}")
    h = min(35, int(math.floor((lon + 180.0) / 10.0)))
    v = min(17, int(math.floor((90.0 - lat) / 10.0)))
    return f"h{h:02d}v{v:02d}"


def tile_bounds(tile: str) -> tuple[float, float, float, float]:
    """(west, south, east, north) covered by a tile id."""
    m = _TILE_RE.match(tile)
    if not m:
        raise ValueError(f"invalid tile id: {tile!r} (expected e.g. 'h21v05')")
    h, v = int(m.group(1)), int(m.group(2))
    if h > 35 or v > 17:
        raise ValueError(f"tile id out of grid range: {tile!r}")
    west = -180.0 + 10.0 * h
    north = 90.0 - 10.0 * v
    return (west, north - 10.0, west + 10.0, north)


def tiles_for_bbox(bbox: Sequence[float]) -> tuple[str, ...]:
    """All 10-degree tiles intersecting a (west, south, east, north) box.

    An edge lying exactly on a tile boundary does not pull in the
    neighbouring tile.
    """
    west, south, east, north = (float(x) for x in bbox)
    if west > east or south > north:
        raise ValueError(f"invalid bbox (west,south,east,north): {bbox!r}")
    eps = 1e-9
    h_min = int(math.floor((west + 180.0) / 10.0))
    h_max = int(math.floor((east - eps + 180.0) / 10.0))
    v_min = int(math.floor((90.0 - north) / 10.0))
    v_max = int(math.floor((90.0 - (south + eps)) / 10.0))
    return tuple(
        f"h{h:02d}v{v:02d}"
        for v in range(max(0, v_min), min(17, v_max) + 1)
        for h in range(max(0, h_min), min(35, h_max) + 1)
    )


_MONTH_RE = re.compile(r"^(\d{4})-(\d{2})(?:-(\d{2}))?$")


def parse_month(value: str) -> tuple[int, int]:
    """Parse 'YYYY-MM' (or 'YYYY-MM-DD', day ignored after validation)."""
    m = _MONTH_RE.match(value.strip())
    if not m:
        raise ValueError(f"invalid month {value!r}; expected YYYY-MM")
    year, month = int(m.group(1)), int(m.group(2))
    day = int(m.group(3)) if m.group(3) else 1
    date(year, month, day)  # raises ValueError on impossible dates
    return year, month


def month_str(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}"


def month_range(start: str, end: str) -> list[str]:
    """Inclusive list of 'YYYY-MM' strings from start to end."""
    sy, sm = parse_month(start)
    ey, em = parse_month(end)
    if (sy, sm) > (ey, em):
        raise ValueError(f"start month {start} is after end month {end}")
    out, y, mo = [], sy, sm
    while (y, mo) <= (ey, em):
        out.append(month_str(y, mo))
        y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
    return out


def _month_window_utc(start: str, end: str) -> tuple[str, str]:
    """CMR temporal window covering whole months [start, end].

    End is the last second of the end month so the following month's
    granule (which starts exactly at end+1 month 00:00) is not pulled
    in by overlap semantics. The previous month can still appear; the
    client-side month filter removes it.
    """
    sy, sm = parse_month(start)
    ey, em = parse_month(end)
    first = datetime(sy, sm, 1, tzinfo=timezone.utc)
    nxt = datetime(ey + (em == 12), 1 if em == 12 else em + 1, 1,
                   tzinfo=timezone.utc)
    last = nxt - timedelta(seconds=1)
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    return first.strftime(fmt), last.strftime(fmt)


# --------------------------------------------------------------------------
# Granule parsing
# --------------------------------------------------------------------------

# VNP46A3.A2025001.h21v05.002.2026064124543.h5
_FILENAME_RE = re.compile(
    r"^(?P<product>[A-Z0-9]+)\.A(?P<year>\d{4})(?P<doy>\d{3})"
    r"\.(?P<tile>h\d{2}v\d{2})\.(?P<collection>\d{3})"
    r"\.(?P<production>\d{13})\.h5$"
)


def parse_producer_granule_id(name: str) -> Optional[dict]:
    """Parse a Black Marble filename; None if it does not match."""
    m = _FILENAME_RE.match(name or "")
    if not m:
        return None
    parts = m.groupdict()
    try:
        acq = date(int(parts["year"]), 1, 1) + timedelta(
            days=int(parts["doy"]) - 1)
    except ValueError:
        return None
    if acq.year != int(parts["year"]):
        return None
    parts["acquisition_date"] = acq.isoformat()
    parts["month"] = month_str(acq.year, acq.month)
    return parts


def classify_links(entry: dict) -> dict:
    """Split a CMR entry's links into data / s3 / opendap / browse / docs.

    Inherited (collection-level) links are excluded: live CMR responses
    include an inherited ``data#`` link pointing at a directory listing,
    which must never be mistaken for the granule file. A data link must
    additionally end in ``.h5``.
    """
    out = {"data_https": [], "data_s3": [], "opendap": [],
           "browse": [], "documentation": []}
    for link in entry.get("links") or []:
        if not isinstance(link, dict) or link.get("inherited"):
            continue
        href = link.get("href") or ""
        rel = link.get("rel") or ""
        if not href:
            continue
        if href.startswith("s3://"):
            if href.endswith(".h5"):
                out["data_s3"].append(href)
        elif rel.endswith("/data#") and href.endswith(".h5"):
            out["data_https"].append(href)
        elif rel.endswith("/service#") and "opendap" in href.lower():
            out["opendap"].append(href)
        elif rel.endswith("/browse#"):
            out["browse"].append(href)
        elif rel.endswith("/documentation#"):
            out["documentation"].append(href)
    return out


@dataclass(frozen=True)
class Granule:
    product: str
    month: str               # "YYYY-MM" from CMR time_start
    tile: str
    producer_granule_id: str
    concept_id: Optional[str]
    collection_concept_id: Optional[str]
    time_start: Optional[str]
    time_end: Optional[str]
    granule_size_mb: Optional[float]
    online_access: Optional[bool]
    data_https: tuple = ()
    data_s3: tuple = ()
    opendap: tuple = ()
    browse: tuple = ()
    documentation: tuple = ()
    warnings: tuple = ()

    def to_dict(self) -> dict:
        return {
            "product": self.product,
            "month": self.month,
            "tile": self.tile,
            "producer_granule_id": self.producer_granule_id,
            "concept_id": self.concept_id,
            "collection_concept_id": self.collection_concept_id,
            "time_start": self.time_start,
            "time_end": self.time_end,
            "granule_size_mb": self.granule_size_mb,
            "online_access": self.online_access,
            "links": {
                "data_https": list(self.data_https),
                "data_s3": list(self.data_s3),
                "opendap": list(self.opendap),
                "browse": list(self.browse),
                "documentation": list(self.documentation),
            },
            "warnings": list(self.warnings),
        }


def parse_entry(entry: dict) -> Optional[Granule]:
    """Parse one CMR feed entry. None if it is not a recognisable granule."""
    if not isinstance(entry, dict):
        return None
    name = entry.get("producer_granule_id") or entry.get("title") or ""
    parsed = parse_producer_granule_id(name)
    if parsed is None:
        return None
    warnings = []
    time_start = entry.get("time_start")
    month = parsed["month"]
    if time_start:
        # CMR time_start is authoritative for the composite month; the
        # filename date should agree (it is the 1st of the month).
        ts_month = str(time_start)[:7]
        if _MONTH_RE.match(ts_month):
            if ts_month != month:
                warnings.append(
                    f"filename month {month} != time_start month {ts_month}; "
                    "using time_start")
            month = ts_month
    else:
        warnings.append("missing time_start; month taken from filename")
    links = classify_links(entry)
    if not links["data_https"]:
        warnings.append("no non-inherited https .h5 data link in CMR entry")
    size = entry.get("granule_size")
    try:
        size_mb = float(size) if size is not None else None
    except (TypeError, ValueError):
        size_mb = None
    online = entry.get("online_access_flag")
    return Granule(
        product=parsed["product"],
        month=month,
        tile=parsed["tile"],
        producer_granule_id=name,
        concept_id=entry.get("id"),
        collection_concept_id=entry.get("collection_concept_id"),
        time_start=time_start,
        time_end=entry.get("time_end"),
        granule_size_mb=size_mb,
        online_access=bool(online) if online is not None else None,
        data_https=tuple(links["data_https"]),
        data_s3=tuple(links["data_s3"]),
        opendap=tuple(links["opendap"]),
        browse=tuple(links["browse"]),
        documentation=tuple(links["documentation"]),
        warnings=tuple(warnings),
    )


# --------------------------------------------------------------------------
# CMR client (transport injectable for offline tests)
# --------------------------------------------------------------------------

# transport(url, headers, timeout) -> (status, headers_lowercase_dict, body)
Transport = Callable[[str, dict, float], tuple]


def urllib_transport(url: str, headers: dict, timeout: float) -> tuple:
    """Default transport. Sends no credentials of any kind."""
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return (resp.status,
                    {k.lower(): v for k, v in resp.headers.items()},
                    resp.read())
    except urllib.error.HTTPError as exc:  # 4xx/5xx still carry a body
        return (exc.code,
                {k.lower(): v for k, v in (exc.headers or {}).items()},
                exc.read() if exc.fp else b"")


@dataclass
class SearchResult:
    product: str
    granules: list = field(default_factory=list)   # list[Granule], filtered
    cmr_hits: Optional[int] = None                 # CMR-Hits header
    pages: int = 0
    raw_entries: int = 0
    filtered_out: dict = field(default_factory=dict)  # reason -> count


class CMRClient:
    """Minimal keyless CMR granule-search client with retry/backoff."""

    def __init__(
        self,
        base_url: str = CMR_GRANULES_URL,
        transport: Optional[Transport] = None,
        timeout: float = 30.0,
        max_retries: int = 4,
        backoff_base: float = 1.0,
        backoff_max: float = 30.0,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] = lambda: random.uniform(0, 0.5),
    ):
        if max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        self.base_url = base_url
        self.transport = transport or urllib_transport
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.backoff_max = backoff_max
        self.sleep = sleep
        self.jitter = jitter

    # -- low level ------------------------------------------------------
    def _retry_delay(self, attempt: int, headers: dict) -> float:
        retry_after = headers.get("retry-after")
        if retry_after:
            try:
                return min(60.0, max(0.0, float(retry_after)))
            except ValueError:
                try:
                    when = parsedate_to_datetime(retry_after)
                    if when is not None:
                        if when.tzinfo is None:
                            when = when.replace(tzinfo=timezone.utc)
                        delta = (when - datetime.now(timezone.utc)).total_seconds()
                        return min(60.0, max(0.0, delta))
                except (TypeError, ValueError):
                    pass
        return min(self.backoff_max,
                   self.backoff_base * (2 ** attempt)) + self.jitter()

    def _get_json(self, params: dict, search_after: Optional[str]) -> tuple:
        """GET one page. Returns (payload_dict, response_headers)."""
        url = self.base_url + "?" + urllib.parse.urlencode(params)
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        if search_after:
            headers["CMR-Search-After"] = search_after
        last_error: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            try:
                status, resp_headers, body = self.transport(
                    url, headers, self.timeout)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = exc
                if attempt < self.max_retries:
                    self.sleep(self._retry_delay(attempt, {}))
                    continue
                raise CMRError(
                    f"CMR request failed after {attempt + 1} attempts: {exc}"
                ) from exc
            if status == 200:
                try:
                    return json.loads(body.decode("utf-8")), resp_headers
                except (ValueError, UnicodeDecodeError) as exc:
                    raise CMRError(
                        f"CMR returned non-JSON body: {exc}", status) from exc
            if status in RETRYABLE_STATUS and attempt < self.max_retries:
                self.sleep(self._retry_delay(attempt, resp_headers))
                continue
            snippet = body[:300].decode("utf-8", "replace") if body else ""
            raise CMRError(
                f"CMR HTTP {status} for {params.get('short_name')}: {snippet}",
                status)
        raise CMRError(f"CMR request failed: {last_error}")  # unreachable

    # -- search ---------------------------------------------------------
    def search_granules(
        self,
        product: str,
        start: str,
        end: str,
        bbox: Sequence[float] = SYRIA_BBOX,
        tiles: Optional[Iterable[str]] = SYRIA_TILES,
        version: Optional[str] = DEFAULT_VERSION,
        page_size: int = 200,
        max_pages: int = 100,
    ) -> SearchResult:
        """Discover granules for one product over whole months [start, end].

        ``tiles=None`` disables the client-side tile filter (bbox only).
        Results are de-duplicated by producer granule id and sorted by
        (month, tile, producer_granule_id).
        """
        if product not in PRODUCTS:
            raise ValueError(
                f"unknown product {product!r}; expected one of "
                f"{sorted(PRODUCTS)}")
        months = set(month_range(start, end))
        tile_set = None
        if tiles is not None:
            tile_set = set()
            for t in tiles:
                tile_bounds(t)  # validate
                tile_set.add(t)
        if not (1 <= page_size <= MAX_PAGE_SIZE):
            raise ValueError(f"page_size must be 1..{MAX_PAGE_SIZE}")
        t0, t1 = _month_window_utc(start, end)
        params = {
            "short_name": product,
            "bounding_box": ",".join(str(float(x)) for x in bbox),
            "temporal": f"{t0},{t1}",
            "page_size": page_size,
            "sort_key": "start_date",
        }
        if version:
            params["version"] = version

        result = SearchResult(product=product)
        seen_ids: set = set()
        search_after: Optional[str] = None
        seen_cursors: set = set()

        for _ in range(max_pages):
            payload, headers = self._get_json(params, search_after)
            result.pages += 1
            if result.cmr_hits is None and headers.get("cmr-hits"):
                try:
                    result.cmr_hits = int(headers["cmr-hits"])
                except ValueError:
                    pass
            entries = ((payload.get("feed") or {}).get("entry")) or []
            if not isinstance(entries, list):
                raise CMRError("unexpected CMR payload: feed.entry not a list")
            result.raw_entries += len(entries)
            for entry in entries:
                granule = parse_entry(entry)
                if granule is None:
                    self._bump(result, "unparseable_entry")
                    continue
                if granule.product != product:
                    self._bump(result, "wrong_product")
                elif granule.month not in months:
                    # e.g. previous month pulled in by overlap semantics
                    self._bump(result, "month_outside_range")
                elif tile_set is not None and granule.tile not in tile_set:
                    self._bump(result, "tile_outside_syria")
                elif granule.producer_granule_id in seen_ids:
                    self._bump(result, "duplicate_granule_id")
                else:
                    seen_ids.add(granule.producer_granule_id)
                    result.granules.append(granule)
            # CMR returns a CMR-Search-After cursor even when the whole
            # result set fits in one page (verified live), so the cursor
            # alone is NOT a stop condition. Stop on: empty page, all
            # hits collected, no cursor, or a repeated cursor.
            cursor = headers.get("cmr-search-after")
            if not entries:
                break
            if result.cmr_hits is not None and \
                    result.raw_entries >= result.cmr_hits:
                break
            if not cursor or cursor in seen_cursors:
                break
            seen_cursors.add(cursor)
            search_after = cursor
        else:
            raise CMRError(
                f"CMR pagination exceeded max_pages={max_pages} for {product}")

        result.granules.sort(
            key=lambda g: (g.month, g.tile, g.producer_granule_id))
        return result

    @staticmethod
    def _bump(result: SearchResult, reason: str) -> None:
        result.filtered_out[reason] = result.filtered_out.get(reason, 0) + 1


# --------------------------------------------------------------------------
# Coverage / gaps
# --------------------------------------------------------------------------

def coverage_report(
    product: str,
    granules: Sequence[Granule],
    start: str,
    end: str,
    tiles: Sequence[str] = SYRIA_TILES,
    today: Optional[date] = None,
) -> dict:
    """Month x tile coverage matrix. Missing cells stay missing (no zeros).

    Months before the product's record start are reported separately as
    not-applicable rather than as gaps (VJ146A3 cannot have 2015 data).
    The current, still-incomplete month and future months are flagged
    so an absent granule there is not misread as a data failure; a
    granule found for such a month is ``present_month_not_complete``,
    never plain ``present`` -- it may be a partial-month production
    and downstream must not ingest it as a complete month.  The
    coverage fraction is computed over complete, applicable months
    only, so an in-progress month cannot inflate or deflate it.
    """
    info = PRODUCTS[product]
    today = today or datetime.now(timezone.utc).date()
    current_month = month_str(today.year, today.month)
    present: dict = {}
    for g in granules:
        present.setdefault((g.month, g.tile), []).append(g)

    cells, gaps, not_applicable, duplicates = [], [], [], []
    for month in month_range(start, end):
        for tile in tiles:
            found = present.get((month, tile), [])
            if month < info.record_start:
                status = "not_applicable_before_record_start"
                not_applicable.append({"month": month, "tile": tile})
            elif found:
                status = ("present_month_not_complete"
                          if month >= current_month else "present")
                if len(found) > 1:
                    duplicates.append({
                        "month": month, "tile": tile,
                        "producer_granule_ids":
                            [g.producer_granule_id for g in found],
                        "note": "multiple productions; downstream must pick "
                                "explicitly (latest production timestamp), "
                                "never average silently",
                    })
            else:
                status = "missing"
                reason = ("month_not_complete_yet"
                          if month >= current_month else
                          "no_granule_in_cmr")
                gaps.append({"product": product, "month": month,
                             "tile": tile, "status": "missing",
                             "reason": reason})
            cells.append({
                "month": month, "tile": tile, "status": status,
                "producer_granule_ids":
                    [g.producer_granule_id for g in found],
            })
    incomplete_cells = sum(
        1 for c in cells
        if c["status"] in ("present_month_not_complete",)
        or (c["status"] == "missing" and c["month"] >= current_month)
    )
    expected = len(cells) - len(not_applicable) - incomplete_cells
    present_cells = sum(1 for c in cells if c["status"] == "present")
    return {
        "product": product,
        "platform": info.platform,
        "role": info.role,
        "record_start": info.record_start,
        "expected_cells": expected,
        "present_cells": present_cells,
        "missing_cells": sum(1 for g in gaps if g["reason"] == "no_granule_in_cmr"),
        "incomplete_month_cells": incomplete_cells,
        "not_applicable_cells": len(not_applicable),
        "coverage_fraction": (present_cells / expected) if expected else None,
        "cells": cells,
        "gaps": gaps,
        "duplicates": duplicates,
    }


def discover(
    client: CMRClient,
    start: str,
    end: str,
    products: Sequence[str] = DEFAULT_PRODUCTS,
    bbox: Sequence[float] = SYRIA_BBOX,
    tiles: Sequence[str] = SYRIA_TILES,
    version: Optional[str] = DEFAULT_VERSION,
    page_size: int = 200,
    today: Optional[date] = None,
) -> dict:
    """Run discovery for all requested products; return a JSON-ready dict."""
    month_range(start, end)  # validate early, before any network call
    per_product, all_gaps, total = {}, [], 0
    for product in products:
        search = client.search_granules(
            product, start, end, bbox=bbox, tiles=tiles,
            version=version, page_size=page_size)
        coverage = coverage_report(product, search.granules, start, end,
                                   tiles=tiles, today=today)
        total += len(search.granules)
        all_gaps.extend(coverage["gaps"])
        per_product[product] = {
            "cmr_hits": search.cmr_hits,
            "pages_fetched": search.pages,
            "raw_entries": search.raw_entries,
            "filtered_out": search.filtered_out,
            "granule_count": len(search.granules),
            "granules": [g.to_dict() for g in search.granules],
            "coverage": coverage,
        }
    return {
        "generated_at": datetime.now(timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"),
        "source": "NASA CMR Search API (metadata only, no auth, "
                  "no radiance files downloaded)",
        "endpoint": CMR_GRANULES_URL,
        "query": {
            "products": list(products),
            "version": version,
            "start_month": start,
            "end_month": end,
            "bounding_box_wsen": [float(x) for x in bbox],
            "tiles": list(tiles),
        },
        "products": per_product,
        "gaps": all_gaps,
        "summary": {
            "total_granules": total,
            "total_missing_cells": len(all_gaps),
            "note": "missing cells are gaps, not zero radiance; "
                    "do not fill them with 0 downstream",
        },
    }


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _default_window(today: Optional[date] = None) -> tuple[str, str]:
    """Last 12 complete months."""
    today = today or datetime.now(timezone.utc).date()
    y, m = (today.year - 1, 12) if today.month == 1 else (today.year, today.month - 1)
    end = month_str(y, m)
    sy, sm = y, m - 11
    while sm <= 0:
        sy, sm = sy - 1, sm + 12
    return month_str(sy, sm), end


def build_parser() -> argparse.ArgumentParser:
    d_start, d_end = _default_window()
    p = argparse.ArgumentParser(
        description="Discover Black Marble monthly granules for Syria "
                    "via NASA CMR (keyless, metadata only).")
    p.add_argument("--start", default=d_start,
                   help=f"first month YYYY-MM (default {d_start})")
    p.add_argument("--end", default=d_end,
                   help=f"last month YYYY-MM, inclusive (default {d_end})")
    p.add_argument("--product", action="append", choices=sorted(PRODUCTS),
                   dest="products",
                   help="repeatable; default both, NOAA-20 first")
    p.add_argument("--version", default=DEFAULT_VERSION,
                   help="CMR collection version (default '2'; note CMR "
                        "rejects the filename form '002' with 0 hits). "
                        "Pass '' to omit.")
    p.add_argument("--tiles", default=",".join(SYRIA_TILES),
                   help="comma-separated tile ids (default h21v05,h22v05)")
    p.add_argument("--bbox", default=",".join(str(x) for x in SYRIA_BBOX),
                   help="west,south,east,north (default Syria)")
    p.add_argument("--page-size", type=int, default=200)
    p.add_argument("--timeout", type=float, default=30.0)
    p.add_argument("--retries", type=int, default=4,
                   help="retries on 429/5xx/network errors (exponential "
                        "backoff, Retry-After honoured)")
    p.add_argument("--compact", action="store_true",
                   help="single-line JSON")
    return p


def main(argv: Optional[Sequence[str]] = None,
         client: Optional[CMRClient] = None,
         out=None, err=None) -> int:
    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr
    args = build_parser().parse_args(argv)
    try:
        tiles = tuple(t.strip() for t in args.tiles.split(",") if t.strip())
        if not tiles:
            raise ValueError("--tiles must name at least one tile")
        for t in tiles:
            tile_bounds(t)
        bbox = tuple(float(x) for x in args.bbox.split(","))
        if len(bbox) != 4:
            raise ValueError("--bbox must be west,south,east,north")
        month_range(args.start, args.end)
        client = client or CMRClient(timeout=args.timeout,
                                     max_retries=args.retries)
        report = discover(
            client, args.start, args.end,
            products=args.products or DEFAULT_PRODUCTS,
            bbox=bbox, tiles=tiles,
            version=args.version or None,
            page_size=args.page_size)
    except (ValueError, CMRError) as exc:
        json.dump({"error": str(exc),
                   "status": getattr(exc, "status", None)}, err)
        err.write("\n")
        return 2
    json.dump(report, out, ensure_ascii=False,
              indent=None if args.compact else 2)
    out.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
