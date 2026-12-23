#!/usr/bin/env python3
"""Single output contract shared by pipeline, workflow, and tests.

Validates only what src/pipeline.py actually generates:
site/data/{latest.json,series.csv,governorates.geojson,cities.json}.
No national.index, valid_pixel_fraction, or aggregates.jsonl: those
were phantom fields from a stale live workflow and are not generated.
"""
from __future__ import annotations
import csv, json, re, sys
from pathlib import Path

SITE_FILES = ("latest.json", "series.csv", "governorates.geojson", "cities.json")
PERIOD_RE = re.compile(r"\d{4}-(0[1-9]|1[0-2])")

def validate(site_dir: Path) -> list[str]:
    errors: list[str] = []
    for name in SITE_FILES:
        p = site_dir / name
        if not p.is_file() or p.stat().st_size == 0:
            errors.append(f"missing or empty site/data/{name}")
    if errors:
        return errors
    try:
        latest = json.loads((site_dir / "latest.json").read_text(encoding="utf-8"))
        geo = json.loads((site_dir / "governorates.geojson").read_text(encoding="utf-8"))
        cities = json.loads((site_dir / "cities.json").read_text(encoding="utf-8"))
        with (site_dir / "series.csv").open(newline="", encoding="utf-8") as fh:
            series = list(csv.DictReader(fh))
    except Exception as exc:  # noqa: BLE001 - report as validation error
        return [f"unreadable output: {exc}"]
    period = latest.get("period")
    if not (isinstance(period, str) and PERIOD_RE.fullmatch(period)):
        errors.append(f"period must be YYYY-MM, got {period!r}")
    if latest.get("month") != period:
        errors.append(f"month {latest.get('month')!r} != period {period!r}")
    rows = latest.get("rows") or []
    national = next((r for r in rows if r.get("level") == "national"), None)
    gov_rows = [r for r in rows if r.get("level") == "governorate"]
    if national is None:
        errors.append("no national row")
    if len(gov_rows) != 14:
        errors.append(f"governorate rows must be 14, got {len(gov_rows)}")
    if "index" not in latest:
        errors.append("index missing")
    elif latest["index"] is not None and not isinstance(latest["index"], (int, float)):
        errors.append("index must be number or null")
    elif national is not None and latest["index"] != national.get("sol"):
        errors.append("index != national sol")
    nat = latest.get("national") or {}
    if national is not None:
        if nat.get("index_total") != national.get("sol"):
            errors.append("national.index_total != national sol")
        if nat.get("index_mean") != national.get("mean_radiance"):
            errors.append("national.index_mean != national mean_radiance")
    govs = latest.get("governorates")
    if not isinstance(govs, list) or len(govs) != 14:
        errors.append("governorates must list 14")
    else:
        for g, r in zip(govs, gov_rows):
            if g.get("adm1_pcode") != r.get("pcode_legacy"):
                errors.append(f"governorate adm1_pcode mismatch {g.get('adm1_pcode')!r}")
            if g.get("index_total") != r.get("sol") or g.get("index_mean") != r.get("mean_radiance"):
                errors.append(f"governorate {g.get('adm1_pcode')} index mismatch")
    if len(geo.get("features") or []) != 14:
        errors.append("governorates.geojson must have 14 features")
    if len(cities.get("cities") or []) != 14:
        errors.append("cities.json must have 14 label points")
    if cities.get("period") != period:
        errors.append("cities period != latest period")
    if not series or not any(r.get("period") == period for r in series):
        errors.append("series.csv has no rows for latest period")
    return errors

def main(argv=None) -> int:
    site_dir = Path(argv[0]) if argv else Path("site/data")
    errors = validate(site_dir)
    if errors:
        for e in errors:
            print(f"::error::Validate outputs: {e}")
        return 1
    latest = json.loads((site_dir / "latest.json").read_text(encoding="utf-8"))
    print(f"outputs valid: period={latest['period']} month={latest['month']} index={latest['index']}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
