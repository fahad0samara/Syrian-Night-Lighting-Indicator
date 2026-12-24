#!/usr/bin/env python3
"""Single output contract shared by pipeline, workflow, and tests.

Validates only what src/pipeline.py actually generates:
site/data/{latest.json,series.csv,governorates.geojson,cities.json}.
No national.index, valid_pixel_fraction, or aggregates.jsonl: those
were phantom fields from a stale live workflow and are not generated.

Series rules enforced here (mirroring src/pipeline.py write_site_data):
site/data is ONE series -- one product, the main layer
AllAngle_Composite_Snow_Free only (NearNadir is the sensitivity
layer, a separate series, never mixed in and never the site
headline) -- and latest.json/governorates.geojson/cities.json must
all carry the maximum period present in series.csv. A backfill run
of an older month must never move "latest" backwards; if it does,
this validator fails instead of letting the site regress silently.

Flare-mask rule: every month in the series must agree on
flare_masked (mixing masked and unmasked months would bake the mask
change into the trend), latest/rows/geojson must agree with it, and
a flare_masked=true latest must carry the flare_mask block with the
5 km primary radius and {1.4, 2.5, 5, 10} km sensitivity.

Headline-gate rule: publishing `index` (non-null) while the national
row is not headline_eligible is allowed ONLY as an explicitly
labelled provisional aggregate -- latest.headline_status must be
"provisional_not_headline_eligible" with the row's headline_blockers
carried at top level. An unlabelled non-eligible index, a
"headline_eligible" label on a non-eligible row, or blockers that
disagree with the row all fail. (2026-10/11 published index with
headline_eligible=false and no label: that is the regression this
rule exists to catch.)

Derived-licence rule: every published site output carries
``derived_data_license`` -- latest.json, governorates.geojson and
cities.json as a top-level field, series.csv as a column on every
row -- with the exact project licence statement. Absence (the old
latest.json-only propagation) or a different/truncated statement
fails, so the CC BY scope cannot detach from a downloaded file.

Headline-travel rule: the provisional label must travel with the
number into every downloadable output -- cities.json and
governorates.geojson (top level and per city/feature) and every
series.csv row carry headline_eligible/headline_blockers/
headline_status agreeing with latest.json / the row itself, plus
sol/mean units. status="ok" is coverage-only and never suffices.
When run inside the repo tree (site/data with ../../data/processed
present), the monthly processed aggregates and data/manifest.json
are checked too: layer_role in each file's own metadata (NearNadir
must identify itself as sensitivity), top-level headline fields on
governorates.json, derived_data_license everywhere, and manifest
unique-record counts/scope.

Masked-zero rule: flare_masked_sol_observed == 0.0 with valid masked
area > 0 is exact-zero radiance data and must carry
flare_masked_sol_zero_valid=true; no valid masked area must be null,
never 0.0.
"""
from __future__ import annotations

import csv
import json
import re
import sys
from pathlib import Path

SITE_FILES = ("latest.json", "series.csv", "governorates.geojson", "cities.json")
PERIOD_RE = re.compile(r"\d{4}-(0[1-9]|1[0-2])")
# Must match src/pipeline.py MAIN_LAYER / SENSITIVITY_LAYER. Duplicated
# on purpose: the validator is a standalone contract check and must
# not import the pipeline it is checking.
MAIN_LAYER = "AllAngle_Composite_Snow_Free"
SENSITIVITY_LAYER = "NearNadir_Composite_Snow_Free"
# Must match src/pipeline.py DERIVED_DATA_LICENSE verbatim. Duplicated
# on purpose, like the layer names: standalone contract check.
DERIVED_DATA_LICENSE = (
    "Project aggregates/documentation: CC BY 4.0 (see "
    "LICENSE-DATA.md), covering only the project's own contribution; "
    "source data (NASA Black Marble with DOI in attribution, OGIM, "
    "OCHA) remains under its providers' terms and must be "
    "attributed alongside the project."
)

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
    # --- derived-data licence on every published output ---
    for name, doc in (("latest.json", latest),
                      ("governorates.geojson", geo),
                      ("cities.json", cities)):
        if doc.get("derived_data_license") != DERIVED_DATA_LICENSE:
            errors.append(
                f"{name} derived_data_license is missing or does not "
                "match the project licence statement (LICENSE-DATA.md); "
                "the licence must travel with every published output, "
                "not latest.json alone")
    if series and any(
            r.get("derived_data_license") != DERIVED_DATA_LICENSE
            for r in series):
        errors.append(
            "series.csv derived_data_license column is missing or a "
            "row carries a different licence statement; every series "
            "row must carry the project licence (LICENSE-DATA.md)")
    # --- headline label + units travel to cities/geojson/series ---
    def _expected_status(sol, eligible):
        return ("withheld" if sol is None
                else "headline_eligible" if eligible is True
                else "provisional_not_headline_eligible")
    for name, doc in (("cities.json", cities),
                      ("governorates.geojson", geo)):
        for field in ("headline_eligible", "headline_blockers",
                      "headline_status"):
            if doc.get(field) != latest.get(field):
                errors.append(
                    f"{name} {field} {doc.get(field)!r} != latest.json "
                    f"{latest.get(field)!r}; the provisional/headline "
                    "label must travel with the number")
        if doc.get("sol_unit") != "nW cm-2 sr-1 * km2":
            errors.append(f"{name} sol_unit missing or wrong: "
                          f"{doc.get('sol_unit')!r}")
    if geo.get("mean_radiance_unit") != "nW cm-2 sr-1":
        errors.append("governorates.geojson mean_radiance_unit "
                      "missing or wrong")
    if latest.get("index_unit") != "nW cm-2 sr-1 * km2" or \
            latest.get("mean_radiance_unit") != "nW cm-2 sr-1":
        errors.append("latest.json index_unit/mean_radiance_unit "
                      "missing or wrong")
    for entry in cities.get("cities") or []:
        if entry.get("headline_status") != _expected_status(
                entry.get("sol"), entry.get("headline_eligible")) or \
                not isinstance(entry.get("headline_eligible"), bool) or \
                not isinstance(entry.get("headline_blockers"), list):
            errors.append(
                f"cities.json {entry.get('iso3166_2')} headline "
                "fields missing/inconsistent; status=ok alone must "
                "never carry the number")
            break
    for feature in geo.get("features") or []:
        props = feature.get("properties") or {}
        if props.get("headline_status") != _expected_status(
                props.get("sol"), props.get("headline_eligible")) or \
                not isinstance(props.get("headline_eligible"), bool) or \
                not isinstance(props.get("headline_blockers"), list):
            errors.append(
                f"governorates.geojson {props.get('iso3166_2')} "
                "headline fields missing/inconsistent")
            break
    for row in latest.get("rows") or []:
        if row.get("headline_status") != _expected_status(
                row.get("sol"), row.get("headline_eligible")):
            errors.append(
                f"latest.json row {row.get('iso3166_2')} "
                "headline_status missing/inconsistent")
            break
    if series:
        for r in series:
            sol = r.get("sol")
            eligible = r.get("headline_eligible") == "True"
            want = _expected_status(
                None if sol in (None, "") else sol, eligible)
            if r.get("headline_status") != want or \
                    r.get("sol_unit") != "nW cm-2 sr-1 * km2" or \
                    r.get("mean_radiance_unit") != "nW cm-2 sr-1":
                errors.append(
                    "series.csv headline_status/sol_unit/"
                    "mean_radiance_unit missing or inconsistent on "
                    f"row {r.get('period')}/{r.get('iso3166_2')}")
                break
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
    # --- headline gate: no unlabelled non-eligible index ---
    if national is not None:
        eligible = national.get("headline_eligible") is True
        blockers = national.get("headline_blockers") or []
        status = latest.get("headline_status")
        if latest.get("headline_eligible") is not eligible:
            errors.append(
                f"latest headline_eligible {latest.get('headline_eligible')!r} "
                f"!= national row headline_eligible {eligible!r}")
        if list(latest.get("headline_blockers") or []) != list(blockers) and not (
                not eligible and not blockers
                and latest.get("headline_blockers")):
            errors.append(
                "latest headline_blockers "
                f"{latest.get('headline_blockers')!r} != national row "
                f"headline_blockers {blockers!r}")
        if latest.get("index") is None:
            if status != "withheld":
                errors.append(
                    f"index is null but headline_status {status!r} "
                    "!= 'withheld'")
        elif eligible:
            if status != "headline_eligible" or blockers:
                errors.append(
                    "index published as headline_eligible but "
                    f"headline_status={status!r} blockers={blockers!r}")
        elif status != "provisional_not_headline_eligible":
            errors.append(
                "index published while national headline_eligible is "
                f"not true (blockers={blockers!r}) without "
                "headline_status='provisional_not_headline_eligible'; "
                "a non-eligible number must be withheld or labelled "
                "provisional, never presented as the headline")
        elif not (latest.get("headline_blockers") or blockers):
            errors.append(
                "provisional index without headline_blockers: the "
                "reason it is not headline-eligible must be stated")
    # --- masked-zero semantics on every latest row ---
    for row in rows:
        valid_masked = row.get("flare_masked_valid_area_km2")
        masked_sol = row.get("flare_masked_sol_observed")
        if valid_masked is None:
            continue
        if valid_masked > 0 and masked_sol == 0.0:
            if row.get("flare_masked_sol_zero_valid") is not True:
                errors.append(
                    f"{row.get('name_en')}: flare_masked_sol_observed "
                    "is exactly 0.0 with valid masked area "
                    f"{valid_masked} km2 but "
                    "flare_masked_sol_zero_valid is not true; exact "
                    "zero must be flagged as data, not read as missing")
                break
        if valid_masked == 0 and masked_sol is not None:
            errors.append(
                f"{row.get('name_en')}: no valid masked area but "
                f"flare_masked_sol_observed={masked_sol!r} (must be "
                "null, never 0.0)")
            break
    govs = latest.get("governorates")
    if not isinstance(govs, list) or len(govs) != 14:
        errors.append("governorates must list 14")
    else:
        for g, r in zip(govs, gov_rows):
            if g.get("adm1_pcode") != r.get("pcode_legacy"):
                errors.append(f"governorate adm1_pcode mismatch {g.get('adm1_pcode')!r}")
            if g.get("index_total") != r.get("sol") or \
                    g.get("index_mean") != r.get("mean_radiance"):
                errors.append(f"governorate {g.get('adm1_pcode')} index mismatch")
    if len(geo.get("features") or []) != 14:
        errors.append("governorates.geojson must have 14 features")
    if len(cities.get("cities") or []) != 14:
        errors.append("cities.json must have 14 label points")
    if cities.get("period") != period:
        errors.append("cities period != latest period")
    # --- one series, main layer only, latest == maximum period ---
    if latest.get("layer") != MAIN_LAYER:
        errors.append(
            f"latest layer {latest.get('layer')!r} != main layer "
            f"{MAIN_LAYER!r} (sensitivity/other layers are separate "
            "series and must never be the site headline)"
        )
    if latest.get("layer_role") not in (None, "main"):
        errors.append(f"latest layer_role {latest.get('layer_role')!r} != 'main'")
    for name, doc in (("governorates.geojson", geo), ("cities.json", cities)):
        if doc.get("period") not in (None, period):
            errors.append(f"{name} period {doc.get('period')!r} != latest period {period!r}")
        if doc.get("layer") not in (None, MAIN_LAYER):
            errors.append(f"{name} layer {doc.get('layer')!r} != main layer {MAIN_LAYER!r}")
        if doc.get("product") not in (None, latest.get("product")):
            errors.append(
                f"{name} product {doc.get('product')!r} != latest "
                f"product {latest.get('product')!r}")
    for feature in geo.get("features") or []:
        props = feature.get("properties") or {}
        if props.get("period") not in (None, period):
            errors.append(
                f"geojson feature period {props.get('period')!r} != latest period {period!r}"
            )
            break
    if not series:
        errors.append("series.csv has no rows")
    else:
        series_periods = [r.get("period") for r in series]
        bad = sorted({p for p in series_periods
                      if not (isinstance(p, str) and PERIOD_RE.fullmatch(p))},
                     key=str)
        if bad:
            errors.append(f"series.csv has invalid period(s): {bad}")
        valid_periods = [p for p in series_periods
                         if isinstance(p, str) and PERIOD_RE.fullmatch(p)]
        if valid_periods:
            max_period = max(valid_periods)
            if period != max_period:
                errors.append(
                    f"latest period {period!r} is not the maximum "
                    f"series period {max_period!r}; latest.json/"
                    "governorates.geojson/cities.json must come from "
                    "the maximum processed period, never from an "
                    "older backfill run"
                )
        series_layers = sorted({r.get("layer") for r in series}, key=str)
        if series_layers != [MAIN_LAYER]:
            errors.append(
                f"series.csv layers {series_layers} != [{MAIN_LAYER!r}]; "
                "series must never mix layers"
            )
        series_products = sorted({r.get("product") for r in series}, key=str)
        if len(series_products) != 1:
            errors.append(
                f"series.csv products {series_products} mix more than "
                "one product; series must never mix products"
            )
        elif latest.get("product") not in (None, series_products[0]):
            errors.append(
                f"latest product {latest.get('product')!r} != series "
                f"product {series_products[0]!r}"
            )
    # --- flare-mask consistency: one definition for the whole series ---
    latest_flare = latest.get("flare_masked")
    if latest_flare is not None and not isinstance(latest_flare, bool):
        errors.append(f"latest flare_masked {latest_flare!r} is not a bool")
    if isinstance(latest_flare, bool):
        for row in rows:
            if "flare_masked" in row and bool(row["flare_masked"]) != latest_flare:
                errors.append(
                    "latest row flare_masked disagrees with latest "
                    f"flare_masked={latest_flare}")
                break
        for feature in geo.get("features") or []:
            props = feature.get("properties") or {}
            if "flare_masked" in props and bool(props["flare_masked"]) != latest_flare:
                errors.append(
                    "governorates.geojson flare_masked disagrees with "
                    f"latest flare_masked={latest_flare}")
                break
        if series and "flare_masked" in series[0]:
            series_flare = sorted({r.get("flare_masked") for r in series}, key=str)
            if len(series_flare) != 1:
                errors.append(
                    f"series.csv flare_masked values {series_flare} mix "
                    "flare-masked and unmasked months; re-ingest the "
                    "unmasked month(s) before publishing")
            elif series_flare[0] != str(latest_flare):
                errors.append(
                    f"series.csv flare_masked {series_flare[0]!r} != "
                    f"latest flare_masked {latest_flare!r}")
        if latest_flare:
            block = latest.get("flare_mask") or {}
            if block.get("applied") is not True or block.get("radius_km") != 5.0:
                errors.append(
                    "flare_masked=true but flare_mask block missing or "
                    "primary radius != 5.0 km")
            radii = [e.get("radius_km") for e in block.get("sensitivity") or []]
            if radii != [1.4, 2.5, 5.0, 10.0]:
                errors.append(
                    f"flare sensitivity radii {radii} != [1.4, 2.5, 5.0, 10.0]")
            reference = block.get("reference") or {}
            if not reference.get("reference_sha256") or not reference.get("site_count"):
                errors.append(
                    "flare_masked=true but flare reference "
                    "sha256/site_count missing from flare_mask block")
    errors.extend(_validate_processed(site_dir))
    return errors


def _validate_processed(site_dir: Path) -> list[str]:
    """Monthly processed aggregates + manifest, when in the repo tree.

    site/data -> ../../data/processed/monthly + ../../data/manifest.json.
    Absent (temp fixture dirs, downloaded site/data alone) => no-op, so
    the site contract above still stands on its own.
    """
    errors: list[str] = []
    monthly = site_dir.parent.parent / "data" / "processed" / "monthly"
    if not monthly.is_dir():
        return errors
    role_of = {MAIN_LAYER: "main", SENSITIVITY_LAYER: "sensitivity"}
    for path in sorted(monthly.glob("*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{path.name} unreadable: {exc}")
            continue
        layer = doc.get("layer")
        if layer in role_of and doc.get("layer_role") != role_of[layer]:
            errors.append(
                f"{path.name} layer_role {doc.get('layer_role')!r} != "
                f"{role_of[layer]!r}; each file must identify its own "
                "series (NearNadir is sensitivity, never the headline)")
        if doc.get("derived_data_license") != DERIVED_DATA_LICENSE:
            errors.append(f"{path.name} derived_data_license missing "
                          "or mismatched")
        if path.name.endswith("_governorates.json"):
            rows = doc.get("rows") or []
            national = next((r for r in rows
                             if r.get("level") == "national"), None)
            if national is not None:
                want_status = (
                    "withheld" if doc.get("index") is None
                    else "headline_eligible"
                    if national.get("headline_eligible") is True
                    else "provisional_not_headline_eligible")
                if doc.get("headline_eligible") is not \
                        (national.get("headline_eligible") is True) or \
                        doc.get("headline_status") != want_status or \
                        list(doc.get("headline_blockers") or []) != \
                        list(national.get("headline_blockers") or []):
                    errors.append(
                        f"{path.name} top-level headline fields "
                        "missing/inconsistent with its national row; "
                        "the provisional label must travel with index")
            for r in rows:
                want = ("withheld" if r.get("sol") is None
                        else "headline_eligible"
                        if r.get("headline_eligible") is True
                        else "provisional_not_headline_eligible")
                if r.get("headline_status") != want or \
                        r.get("layer_role") != role_of.get(layer):
                    errors.append(
                        f"{path.name} row {r.get('iso3166_2')} "
                        "headline_status/layer_role missing or wrong")
                    break
    for path in sorted(monthly.glob("*.csv")):
        with path.open(newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        layer = rows[0].get("layer") if rows else None
        for r in rows:
            want = ("withheld" if r.get("sol") in (None, "")
                    else "headline_eligible"
                    if r.get("headline_eligible") == "True"
                    else "provisional_not_headline_eligible")
            if r.get("headline_status") != want or \
                    r.get("layer_role") != role_of.get(layer) or \
                    r.get("derived_data_license") != DERIVED_DATA_LICENSE:
                errors.append(
                    f"{path.name} headline_status/layer_role/"
                    "derived_data_license missing or wrong on a row")
                break
    manifest_path = site_dir.parent.parent / "data" / "manifest.json"
    if manifest_path.is_file():
        try:
            manifest = json.loads(
                manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"data/manifest.json unreadable: {exc}")
            return errors
        if manifest.get("derived_data_license") != DERIVED_DATA_LICENSE:
            errors.append("data/manifest.json derived_data_license "
                          "missing or mismatched")
        for field in ("unique_total_records",
                      "unique_main_series_records", "coverage_scope"):
            if field not in manifest:
                errors.append(
                    f"data/manifest.json {field} missing; total_records "
                    "counts CSV+JSON copies separately and must not be "
                    "read as the unique series size")
    return errors

def main(argv=None) -> int:
    site_dir = Path(argv[0]) if argv else Path("site/data")
    errors = validate(site_dir)
    if errors:
        for e in errors:
            print(f"::error::Validate outputs: {e}")
        return 1
    latest = json.loads((site_dir / "latest.json").read_text(encoding="utf-8"))
    print(f"outputs valid: period={latest['period']} "
          f"month={latest['month']} index={latest['index']}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
