"""SHA-256 manifest, offline verification, and shrink / date-regression guard.

Syrian Night Lighting Indicator -- data engineering / DevOps component.

Design constraints (see docs/runbook.md):

* Standard library only, and *no network access anywhere in this module*.
  Building, verifying, and guarding a manifest must work fully offline, so
  the same checks run on a laptop, in CI, and during incident recovery.
* Free GitHub only: the manifest is a small JSON file committed next to the
  monthly aggregates.  Raw NASA granules (~200 MB/month) are fingerprinted
  with :func:`sha256_file` / the ``fingerprint`` CLI command and then
  deleted; only their hashes, sizes, and provenance metadata survive.
* Fail loudly, never mask: a shrinking dataset, a disappearing month, or a
  latest-period that moves backwards is an error, not a warning.  Overrides
  exist for legitimate reprocessing but require an explicit reason that is
  recorded in the guard report.

Manifest schema (version 1)::

    {
      "schema_version": 1,
      "dataset": "syrian-night-lighting-indicator",
      "derived_data_license": "Project aggregates/documentation: CC BY 4.0 ...",
      "generated_at": "2026-12-23T00:00:00+00:00",
      "file_count": 2,
      "total_bytes": 12345,
      "total_records": 28,
      "periods": ["2026-10", "2026-11"],
      "latest_period": "2026-11",
      "files": [
        {
          "path": "monthly/2026-11_governorates.csv",
          "sha256": "<64 hex chars>",
          "size_bytes": 1234,
          "record_count": 14,
          "period": "2026-11"
        }
      ]
    }

Paths are always relative to a manifest root, POSIX-style, sorted, and may
not escape the root.  Symlinks are rejected: a manifest must describe real
bytes, not whatever a link happens to point at today.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Iterable, Mapping, Optional, Sequence

SCHEMA_VERSION = 1
DATASET = "syrian-night-lighting-indicator"
# Series identity: the manifest archives every layer on disk, but only
# the main layer is the published series. NearNadir is the sensitivity
# series: its files stay in the manifest (hashes, guard) yet must
# never be counted as main-series records/periods -- aggregating by
# `period` alone over total_records double-counts a month that has
# both layers. total_records also counts CSV+JSON copies of the
# same rows separately; unique_*_records deduplicate them.
# Duplicated from src/pipeline.py on purpose (standalone module).
MAIN_LAYER = "AllAngle_Composite_Snow_Free"
SENSITIVITY_LAYER = "NearNadir_Composite_Snow_Free"
# Must match src/pipeline.py DERIVED_DATA_LICENSE verbatim (standalone
# module, duplicated on purpose like the layer names above). The
# manifest is a published output, so the derived-data licence travels
# in it too, not only in latest.json.
DERIVED_DATA_LICENSE = (
    "Project aggregates/documentation: CC BY 4.0 (see "
    "LICENSE-DATA.md), covering only the project's own contribution; "
    "source data (NASA Black Marble with DOI in attribution, OGIM, "
    "OCHA) remains under its providers' terms and must be "
    "attributed alongside the project."
)


COVERAGE_SCOPE = (
    "Manifest covers only the files listed under its root "
    "(data/processed/monthly aggregates in the committed manifest). "
    "site/data outputs and data/reference inputs are not hash-pinned "
    "here; site/data is contract-checked by src/validate_outputs.py. "
    "total_records/main_series_records count CSV and JSON copies of "
    "the same rows separately; unique_*_records deduplicate them."
)


def _unique_record_counts(files) -> dict:
    """Record counts deduplicating CSV/JSON copies of the same rows.

    The same governorate rows are archived as both .csv and .json;
    summing record_count over files double-counts them (90 file
    entries for 45 unique rows in the 2026-10/11 tree). Group by
    (period, layer, stem) and count each group once.
    """
    groups: dict = {}
    for e in files:
        if e.get("record_count") is None:
            continue
        stem = e["path"].rsplit(".", 1)[0]
        key = (e.get("period"), e.get("layer"), stem)
        role = e.get("layer_role") or series_role_for_path(e["path"])[1]
        if key not in groups or e["record_count"] > groups[key][1]:
            groups[key] = (role, e["record_count"])
    by_role = {role: sum(c for r, c in groups.values() if r == role)
               for role in ("main", "sensitivity", "other", "unknown")}
    return {"unique_total_records": sum(c for _, c in groups.values()),
            "unique_records_by_layer_role": by_role,
            "unique_main_series_records": by_role["main"]}


def series_role_for_path(rel_path: str) -> tuple[Optional[str], str]:
    """(layer, role) for a manifest path: main/sensitivity/other/unknown."""
    if MAIN_LAYER in rel_path:
        return MAIN_LAYER, "main"
    if SENSITIVITY_LAYER in rel_path:
        return SENSITIVITY_LAYER, "sensitivity"
    if "_Composite_" in rel_path:
        return None, "other"
    return None, "unknown"

_CHUNK_BYTES = 1024 * 1024
_PERIOD_RE = re.compile(r"(?<!\d)(20\d{2})[-_](0[1-9]|1[0-2])(?!\d)")
_PERIOD_VALUE_RE = re.compile(r"^20\d{2}-(0[1-9]|1[0-2])$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
# Metadata must never become a place where a credential is committed.
_SECRET_KEY_RE = re.compile(
    r"(token|secret|password|passwd|authorization|api[_-]?key|credential|bearer)",
    re.IGNORECASE,
)
_SKIP_DIR_NAMES = {".git", "__pycache__", ".pytest_cache"}


class ManifestError(ValueError):
    """Invalid manifest, unsafe path, or unusable input."""


class ManifestGuardError(ManifestError):
    """The shrink / date-regression guard rejected a new manifest."""

    def __init__(self, report: "GuardReport") -> None:
        self.report = report
        super().__init__(
            "manifest guard failed:\n" + "\n".join(f"  - {e}" for e in report.errors)
        )


@dataclass
class VerifyReport:
    checked_files: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict:
        return {"ok": self.ok, "checked_files": self.checked_files,
                "errors": list(self.errors)}


@dataclass
class GuardReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    overrides: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def raise_if_failed(self) -> "GuardReport":
        if self.errors:
            raise ManifestGuardError(self)
        return self

    def to_dict(self) -> dict:
        return {"ok": self.ok, "errors": list(self.errors),
                "warnings": list(self.warnings),
                "overrides": list(self.overrides)}


# --------------------------------------------------------------------------
# Fingerprinting
# --------------------------------------------------------------------------

def sha256_file(path: os.PathLike | str) -> str:
    """Stream a file's SHA-256.  Rejects symlinks and non-regular files."""
    p = Path(path)
    if p.is_symlink():
        raise ManifestError(f"refusing to fingerprint symlink: {p}")
    if not p.is_file():
        raise ManifestError(f"not a regular file: {p}")
    digest = hashlib.sha256()
    with p.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def extract_period(name: str) -> Optional[str]:
    """Extract a ``YYYY-MM`` period from a file name, or ``None``.

    Matches ``2026-11`` and ``2026_11``.  Deliberately does *not* parse NASA
    granule day-of-year stamps (``A2025244``): guessing a month from those
    would silently mislabel data.  Granule provenance belongs in explicit
    metadata instead.
    """
    match = _PERIOD_RE.search(name)
    if not match:
        return None
    return f"{match.group(1)}-{match.group(2)}"


def _record_count(path: Path) -> Optional[int]:
    """Best-effort record count for aggregate files; ``None`` if unknown.

    CSV: data rows excluding the header.  JSON: length of a top-level list,
    or of a ``records``/``rows``/``data`` list.  JSONL: non-empty lines.
    Unparseable files return ``None`` -- the hash still protects them, and
    the guard only compares counts it actually knows.
    """
    suffix = path.suffix.lower()
    try:
        if suffix == ".csv":
            with path.open("r", encoding="utf-8-sig", newline="") as handle:
                rows = [row for row in csv.reader(handle) if row]
            return max(len(rows) - 1, 0)
        if suffix == ".jsonl":
            with path.open("r", encoding="utf-8-sig") as handle:
                return sum(1 for line in handle if line.strip())
        if suffix == ".json":
            with path.open("r", encoding="utf-8-sig") as handle:
                payload = json.load(handle)
            if isinstance(payload, list):
                return len(payload)
            if isinstance(payload, dict):
                for key in ("records", "rows", "data"):
                    if isinstance(payload.get(key), list):
                        return len(payload[key])
            return None
    except (OSError, UnicodeDecodeError, csv.Error, json.JSONDecodeError):
        return None
    return None


# --------------------------------------------------------------------------
# Building
# --------------------------------------------------------------------------

def _validate_metadata(metadata: Mapping, rel_path: str) -> dict:
    clean: dict = {}
    for key, value in metadata.items():
        if not isinstance(key, str) or not key:
            raise ManifestError(f"{rel_path}: metadata key must be a non-empty string")
        if _SECRET_KEY_RE.search(key):
            raise ManifestError(
                f"{rel_path}: refusing metadata key {key!r}; credentials must "
                "never be written into a manifest"
            )
        if value is not None and not isinstance(value, (str, int, float, bool)):
            raise ManifestError(
                f"{rel_path}: metadata {key!r} must be a scalar, got "
                f"{type(value).__name__}"
            )
        if key == "period" and value is not None:
            if not isinstance(value, str) or not _PERIOD_VALUE_RE.match(value):
                raise ManifestError(
                    f"{rel_path}: period metadata must be YYYY-MM, got {value!r}"
                )
        clean[key] = value
    return clean


def _resolve_inside_root(root: Path, candidate: Path) -> tuple[Path, str]:
    """Return (absolute path, POSIX relative path) or raise if unsafe."""
    joined = candidate if candidate.is_absolute() else root / candidate
    if joined.is_symlink():
        raise ManifestError(f"refusing symlink inside manifest root: {candidate}")
    resolved = joined.resolve()
    try:
        rel = resolved.relative_to(root)
    except ValueError:
        raise ManifestError(f"path escapes manifest root: {candidate}") from None
    if not resolved.is_file():
        raise ManifestError(f"not a regular file: {candidate}")
    return resolved, rel.as_posix()


def _walk_root(root: Path) -> list[Path]:
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIR_NAMES)
        for name in sorted(filenames):
            found.append(Path(dirpath) / name)
    return found


def build_manifest(
    root: os.PathLike | str,
    paths: Optional[Iterable[os.PathLike | str]] = None,
    *,
    dataset: str = DATASET,
    generated_at: Optional[str] = None,
    metadata_by_path: Optional[Mapping[str, Mapping]] = None,
    exclude: Iterable[str] = (),
) -> dict:
    """Build a manifest dict for ``paths`` under ``root`` (default: all files).

    ``metadata_by_path`` maps a POSIX relative path to scalar provenance
    metadata (e.g. ``product``, ``tile``, ``period``, ``source_granule``).
    A ``period`` in metadata wins over the period extracted from the name.
    ``exclude`` holds POSIX relative paths to skip (e.g. the manifest file
    itself when it lives under the root).
    """
    root_path = Path(root).resolve()
    if not root_path.is_dir():
        raise ManifestError(f"manifest root is not a directory: {root}")
    excluded = {PurePosixPath(p).as_posix() for p in exclude}
    metadata_by_path = metadata_by_path or {}

    candidates = _walk_root(root_path) if paths is None else [Path(p) for p in paths]
    entries: dict[str, dict] = {}
    for candidate in candidates:
        resolved, rel = _resolve_inside_root(root_path, candidate)
        if rel in excluded:
            continue
        if rel in entries:
            raise ManifestError(f"duplicate path in manifest: {rel}")
        entry: dict = {
            "path": rel,
            "sha256": sha256_file(resolved),
            "size_bytes": resolved.stat().st_size,
        }
        record_count = _record_count(resolved)
        if record_count is not None:
            entry["record_count"] = record_count
        layer, role = series_role_for_path(rel)
        if layer is not None:
            entry["layer"] = layer
        entry["layer_role"] = role
        entry["in_main_series"] = role == "main"
        metadata = _validate_metadata(metadata_by_path.get(rel, {}), rel)
        period = metadata.pop("period", None) or extract_period(rel)
        if period:
            entry["period"] = period
        if metadata:
            entry["metadata"] = metadata
        entries[rel] = entry

    files = [entries[rel] for rel in sorted(entries)]
    periods = sorted({e["period"] for e in files if "period" in e})
    known_counts = [e["record_count"] for e in files if "record_count" in e]
    main_files = [e for e in files if e["layer_role"] == "main"]
    main_periods = sorted({e["period"] for e in main_files if "period" in e})
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "dataset": dataset,
        "derived_data_license": DERIVED_DATA_LICENSE,
        "generated_at": generated_at
        or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "file_count": len(files),
        "total_bytes": sum(e["size_bytes"] for e in files),
        # total_records counts every archived layer; the per-role
        # counts below are the ones a series consumer must use.
        "total_records": sum(known_counts) if known_counts else None,
        "records_by_layer_role": {
            role: sum(e["record_count"] for e in files
                      if e["layer_role"] == role and "record_count" in e)
            for role in ("main", "sensitivity", "other", "unknown")
        },
        "main_series_records": sum(
            e["record_count"] for e in main_files if "record_count" in e),
        "periods": periods,
        "latest_period": periods[-1] if periods else None,
        "main_series_periods": main_periods,
        "main_series_latest_period": (
            main_periods[-1] if main_periods else None),
        **_unique_record_counts(files),
        "coverage_scope": COVERAGE_SCOPE,
        "files": files,
    }
    _validate_manifest(manifest)
    return manifest


# --------------------------------------------------------------------------
# Validation / IO
# --------------------------------------------------------------------------

def _validate_manifest(manifest: object) -> dict:
    """Validate structure and internal consistency; return the dict."""
    if not isinstance(manifest, dict):
        raise ManifestError("manifest must be a JSON object")
    if manifest.get("schema_version") != SCHEMA_VERSION:
        raise ManifestError(
            f"unsupported schema_version: {manifest.get('schema_version')!r} "
            f"(expected {SCHEMA_VERSION})"
        )
    # Fail closed: a published manifest without the derived-data
    # licence (or with a different/truncated one) is rejected, so the
    # licence cannot silently stop travelling with the aggregates.
    if manifest.get("derived_data_license") != DERIVED_DATA_LICENSE:
        raise ManifestError(
            "manifest derived_data_license is missing or does not match "
            "the project licence statement (LICENSE-DATA.md); rebuild "
            "the manifest so the licence travels with the aggregates"
        )
    files = manifest.get("files")
    if not isinstance(files, list):
        raise ManifestError("manifest 'files' must be a list")

    seen: set[str] = set()
    for entry in files:
        if not isinstance(entry, dict):
            raise ManifestError("each manifest file entry must be an object")
        rel = entry.get("path")
        if not isinstance(rel, str) or not rel:
            raise ManifestError("file entry missing a path")
        pure = PurePosixPath(rel)
        if pure.is_absolute() or ".." in pure.parts or "\\" in rel:
            raise ManifestError(f"unsafe path in manifest: {rel!r}")
        if rel in seen:
            raise ManifestError(f"duplicate path in manifest: {rel}")
        seen.add(rel)
        sha = entry.get("sha256")
        if not isinstance(sha, str) or not _SHA256_RE.match(sha):
            raise ManifestError(f"{rel}: sha256 must be 64 lowercase hex chars")
        size = entry.get("size_bytes")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise ManifestError(f"{rel}: size_bytes must be a non-negative integer")
        count = entry.get("record_count")
        if count is not None and (not isinstance(count, int) or count < 0):
            raise ManifestError(f"{rel}: record_count must be a non-negative integer")
        period = entry.get("period")
        if period is not None and (
            not isinstance(period, str) or not _PERIOD_VALUE_RE.match(period)
        ):
            raise ManifestError(f"{rel}: period must be YYYY-MM, got {period!r}")
        layer, role = series_role_for_path(rel)
        if "layer_role" in entry and entry["layer_role"] != role:
            raise ManifestError(
                f"{rel}: layer_role {entry['layer_role']!r} != {role!r} "
                "implied by its path; sensitivity files must not be "
                "labelled as the main series")
        if "layer" in entry and entry["layer"] != layer:
            raise ManifestError(
                f"{rel}: layer {entry['layer']!r} != {layer!r} "
                "implied by its path")
        if "in_main_series" in entry and entry["in_main_series"] is not (
                role == "main"):
            raise ManifestError(
                f"{rel}: in_main_series {entry['in_main_series']!r} "
                f"disagrees with layer_role {role!r}")
        metadata = entry.get("metadata")
        if metadata is not None:
            if not isinstance(metadata, dict):
                raise ManifestError(f"{rel}: metadata must be an object")
            _validate_metadata(metadata, rel)

    # Totals, when present, must agree with the entries.  A manifest whose
    # summary disagrees with its own file list has been tampered with or
    # truncated; either way it must not be trusted silently.
    periods = sorted({e["period"] for e in files if e.get("period")})
    expected = {
        "file_count": len(files),
        "total_bytes": sum(e["size_bytes"] for e in files),
        "periods": periods,
        "latest_period": periods[-1] if periods else None,
    }
    known = [e["record_count"] for e in files if e.get("record_count") is not None]
    expected["total_records"] = sum(known) if known else None
    # Role is derived from the path, so even a pre-role manifest's
    # summary (when present) is checked against the true split.
    roles = {e["path"]: series_role_for_path(e["path"])[1] for e in files}
    expected["records_by_layer_role"] = {
        role: sum(e["record_count"] for e in files
                  if roles[e["path"]] == role
                  and e.get("record_count") is not None)
        for role in ("main", "sensitivity", "other", "unknown")
    }
    expected["main_series_records"] = expected["records_by_layer_role"]["main"]
    main_periods = sorted({e["period"] for e in files
                           if e.get("period") and roles[e["path"]] == "main"})
    expected["main_series_periods"] = main_periods
    expected["main_series_latest_period"] = (
        main_periods[-1] if main_periods else None)
    # Unique (deduplicated) counts, when present, must agree too; a
    # pre-unique manifest without them still validates (guard compares
    # it against a rebuilt candidate), but a wrong unique count fails.
    expected.update(_unique_record_counts(files))
    if "coverage_scope" in manifest and \
            manifest["coverage_scope"] != COVERAGE_SCOPE:
        raise ManifestError(
            "manifest coverage_scope does not match the documented "
            "scope; rebuild the manifest")
    for key, want in expected.items():
        if key in manifest and manifest[key] != want:
            raise ManifestError(
                f"manifest summary mismatch: {key}={manifest[key]!r}, "
                f"entries imply {want!r}"
            )
    return manifest


def write_manifest(manifest: Mapping, out_path: os.PathLike | str) -> Path:
    """Validate and atomically write a manifest (temp file + rename)."""
    _validate_manifest(dict(manifest))
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=out.parent, prefix=out.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_name, out)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return out


def load_manifest(path: os.PathLike | str) -> dict:
    """Load and validate a manifest from disk.  Offline, read-only."""
    try:
        with Path(path).open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except json.JSONDecodeError as exc:
        raise ManifestError(f"manifest is not valid JSON: {path}: {exc}") from exc
    return _validate_manifest(payload)


# --------------------------------------------------------------------------
# Offline verification
# --------------------------------------------------------------------------

def verify_manifest(
    root: os.PathLike | str,
    manifest: Mapping,
    *,
    check_extra: bool = False,
    extra_exclude: Iterable[str] = (),
) -> VerifyReport:
    """Check every manifest entry against the bytes under ``root``.

    Detects missing files, size changes, and hash mismatches (corruption or
    silent edits).  With ``check_extra``, files present under the root but
    absent from the manifest are also errors -- useful to catch aggregates
    that were produced but never recorded.  No network is used.
    """
    _validate_manifest(dict(manifest))
    root_path = Path(root).resolve()
    if not root_path.is_dir():
        raise ManifestError(f"manifest root is not a directory: {root}")
    report = VerifyReport()
    listed: set[str] = set()
    for entry in manifest["files"]:
        rel = entry["path"]
        listed.add(rel)
        target = root_path / rel
        if target.is_symlink():
            report.errors.append(f"{rel}: is a symlink, expected a regular file")
            continue
        if not target.is_file():
            report.errors.append(f"{rel}: missing")
            continue
        report.checked_files += 1
        actual_size = target.stat().st_size
        if actual_size != entry["size_bytes"]:
            report.errors.append(
                f"{rel}: size mismatch (manifest {entry['size_bytes']}, "
                f"actual {actual_size})"
            )
            continue
        actual_sha = sha256_file(target)
        if actual_sha != entry["sha256"]:
            report.errors.append(
                f"{rel}: sha256 mismatch (manifest {entry['sha256']}, "
                f"actual {actual_sha})"
            )
    if check_extra:
        excluded = {PurePosixPath(p).as_posix() for p in extra_exclude}
        for found in _walk_root(root_path):
            rel = found.relative_to(root_path).as_posix()
            if rel not in listed and rel not in excluded:
                report.errors.append(f"{rel}: present on disk but not in manifest")
    return report


# --------------------------------------------------------------------------
# Shrink / date-regression guard
# --------------------------------------------------------------------------

def _period_index(period: str) -> int:
    year, month = period.split("-")
    return int(year) * 12 + int(month) - 1


def _period_from_index(index: int) -> str:
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def compare_manifests(
    old: Mapping,
    new: Mapping,
    *,
    allow_shrink: bool = False,
    allow_date_regression: bool = False,
    max_total_shrink_fraction: float = 0.02,
    max_file_shrink_fraction: float = 0.5,
    override_reason: Optional[str] = None,
) -> GuardReport:
    """Guard a new manifest against shrinking or going back in time.

    Errors (each blocks publication):

    * latest period moves backwards, or a period present before disappears
      (``allow_date_regression`` overrides, with a reason);
    * a previously listed file disappears, the file count drops, total
      records drop, any single file loses records, total bytes shrink by
      more than ``max_total_shrink_fraction``, or a single file shrinks by
      more than ``max_file_shrink_fraction`` (``allow_shrink`` overrides,
      with a reason).

    Warnings (visible, non-blocking): a file's hash changed for the same
    path (reprocessing / NASA reissue -- must be explainable), a gap of
    missing months before the new latest period, or no new period at all.

    The small default byte tolerance absorbs legitimate reprocessing of a
    month; record counts get no tolerance, because losing rows is exactly
    the truncation this guard exists to catch.
    """
    _validate_manifest(dict(old))
    _validate_manifest(dict(new))
    if not 0.0 <= max_total_shrink_fraction < 1.0:
        raise ManifestError("max_total_shrink_fraction must be in [0, 1)")
    if not 0.0 <= max_file_shrink_fraction < 1.0:
        raise ManifestError("max_file_shrink_fraction must be in [0, 1)")

    report = GuardReport()
    if (allow_shrink or allow_date_regression) and not (override_reason or "").strip():
        report.errors.append(
            "guard override requested without a reason; pass override_reason "
            "so the decision is recorded"
        )
        return report
    if allow_shrink:
        report.overrides.append(f"allow_shrink: {override_reason}")
    if allow_date_regression:
        report.overrides.append(f"allow_date_regression: {override_reason}")

    old_files = {e["path"]: e for e in old["files"]}
    new_files = {e["path"]: e for e in new["files"]}
    old_periods = sorted({e["period"] for e in old["files"] if e.get("period")})
    new_periods = sorted({e["period"] for e in new["files"] if e.get("period")})
    old_latest = old_periods[-1] if old_periods else None
    new_latest = new_periods[-1] if new_periods else None

    def date_error(message: str) -> None:
        if allow_date_regression:
            report.warnings.append(message + " (overridden)")
        else:
            report.errors.append(message)

    def shrink_error(message: str) -> None:
        if allow_shrink:
            report.warnings.append(message + " (overridden)")
        else:
            report.errors.append(message)

    # --- date regression / period loss -----------------------------------
    if old_latest and not new_latest:
        date_error(
            f"date regression: previous latest period {old_latest}, "
            "new manifest has no periods at all"
        )
    elif old_latest and new_latest and _period_index(new_latest) < _period_index(old_latest):
        date_error(
            f"date regression: latest period moved backwards "
            f"{old_latest} -> {new_latest}"
        )
    lost_periods = [p for p in old_periods if p not in new_periods]
    if lost_periods:
        date_error(f"periods disappeared: {', '.join(lost_periods)}")

    if old_latest and new_latest:
        gap = _period_index(new_latest) - _period_index(old_latest)
        if gap == 0:
            report.warnings.append(
                f"no new period: latest is still {new_latest} "
                "(month not published yet, or discovery missed it)"
            )
        elif gap > 1:
            missing = [
                _period_from_index(_period_index(old_latest) + i)
                for i in range(1, gap)
            ]
            report.warnings.append(
                f"period gap before {new_latest}: missing {', '.join(missing)} "
                "(gap stays explicit; do not backfill with zeros)"
            )

    # --- shrinkage ---------------------------------------------------------
    removed = sorted(set(old_files) - set(new_files))
    if removed:
        shrink_error(f"files disappeared: {', '.join(removed)}")
    if len(new_files) < len(old_files):
        shrink_error(
            f"file count shrank: {len(old_files)} -> {len(new_files)}"
        )

    old_bytes = sum(e["size_bytes"] for e in old["files"])
    new_bytes = sum(e["size_bytes"] for e in new["files"])
    if old_bytes and new_bytes < old_bytes * (1.0 - max_total_shrink_fraction):
        shrink_error(
            f"total bytes shrank beyond tolerance: {old_bytes} -> {new_bytes} "
            f"({(old_bytes - new_bytes) / old_bytes:.1%} > "
            f"{max_total_shrink_fraction:.1%})"
        )

    old_records = [e["record_count"] for e in old["files"]
                   if e.get("record_count") is not None]
    new_records = [e["record_count"] for e in new["files"]
                   if e.get("record_count") is not None]
    if old_records and new_records and sum(new_records) < sum(old_records):
        shrink_error(
            f"total records shrank: {sum(old_records)} -> {sum(new_records)}"
        )

    for rel in sorted(set(old_files) & set(new_files)):
        before, after = old_files[rel], new_files[rel]
        if (
            before.get("record_count") is not None
            and after.get("record_count") is not None
            and after["record_count"] < before["record_count"]
        ):
            shrink_error(
                f"{rel}: record count shrank "
                f"{before['record_count']} -> {after['record_count']}"
            )
        if before["size_bytes"] and after["size_bytes"] < before["size_bytes"] * (
            1.0 - max_file_shrink_fraction
        ):
            shrink_error(
                f"{rel}: size shrank beyond tolerance "
                f"{before['size_bytes']} -> {after['size_bytes']} bytes"
            )
        if before["sha256"] != after["sha256"]:
            report.warnings.append(
                f"{rel}: content changed for the same path "
                "(reprocessing or upstream reissue; must be explainable)"
            )
    return report


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _print_report(report: VerifyReport | GuardReport) -> None:
    print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="manifest",
        description="SHA-256 manifest build / offline verify / shrink guard. "
        "Exit codes: 0 ok, 1 verification or guard failure, 2 usage/IO error.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build", help="build a manifest for a directory")
    p_build.add_argument("--root", required=True)
    p_build.add_argument("--out", required=True)
    p_build.add_argument("--dataset", default=DATASET)
    p_build.add_argument("paths", nargs="*",
                         help="files under --root (default: every file)")

    p_verify = sub.add_parser("verify", help="verify files against a manifest (offline)")
    p_verify.add_argument("--root", required=True)
    p_verify.add_argument("--manifest", required=True)
    p_verify.add_argument("--check-extra", action="store_true",
                          help="also fail on files absent from the manifest")

    p_guard = sub.add_parser("guard", help="compare old vs new manifest")
    p_guard.add_argument("--old", required=True)
    p_guard.add_argument("--new", required=True)
    p_guard.add_argument("--allow-shrink", action="store_true")
    p_guard.add_argument("--allow-date-regression", action="store_true")
    p_guard.add_argument("--reason", default=None,
                         help="required with any --allow-* override")
    p_guard.add_argument("--max-total-shrink-fraction", type=float, default=0.02)
    p_guard.add_argument("--max-file-shrink-fraction", type=float, default=0.5)

    p_fp = sub.add_parser(
        "fingerprint",
        help="print '<sha256>  <path>' lines (e.g. for raw granules before deletion)",
    )
    p_fp.add_argument("files", nargs="+")

    args = parser.parse_args(argv)
    try:
        if args.command == "build":
            root = Path(args.root).resolve()
            out = Path(args.out).resolve()
            exclude: list[str] = []
            try:
                exclude.append(out.relative_to(root).as_posix())
            except ValueError:
                pass
            manifest = build_manifest(
                root,
                args.paths or None,
                dataset=args.dataset,
                exclude=exclude,
            )
            write_manifest(manifest, out)
            print(json.dumps(
                {k: manifest[k] for k in
                 ("file_count", "total_bytes", "total_records", "latest_period")},
                ensure_ascii=False,
            ))
            return 0
        if args.command == "verify":
            manifest = load_manifest(args.manifest)
            root = Path(args.root).resolve()
            extra_exclude: list[str] = []
            try:
                extra_exclude.append(
                    Path(args.manifest).resolve().relative_to(root).as_posix()
                )
            except ValueError:
                pass
            report = verify_manifest(
                root, manifest,
                check_extra=args.check_extra, extra_exclude=extra_exclude,
            )
            _print_report(report)
            return 0 if report.ok else 1
        if args.command == "guard":
            report = compare_manifests(
                load_manifest(args.old),
                load_manifest(args.new),
                allow_shrink=args.allow_shrink,
                allow_date_regression=args.allow_date_regression,
                max_total_shrink_fraction=args.max_total_shrink_fraction,
                max_file_shrink_fraction=args.max_file_shrink_fraction,
                override_reason=args.reason,
            )
            _print_report(report)
            return 0 if report.ok else 1
        if args.command == "fingerprint":
            for name in args.files:
                print(f"{sha256_file(name)}  {name}")
            return 0
    except ManifestError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
