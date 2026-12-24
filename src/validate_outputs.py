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

Masked-zero rule: flare_masked_sol_observed == 0.0 with valid masked
area > 0 is exact-zero radiance data and must carry
flare_masked_sol_zero_valid=true; no valid masked area must be null,
never 0.0.
"""
from __future__ import annotations
import csv, json, re, sys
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
            if g.get("index_total") != r.get("sol") or g.get("index_mean") != r.get("mean_radiance"):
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
            errors.append(f"{name} product {doc.get('product')!r} != latest product {latest.get('product')!r}")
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
