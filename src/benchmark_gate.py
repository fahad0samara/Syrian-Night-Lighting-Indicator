"""Frozen benchmark gates A/B/D for the night-lighting indicator.

Thresholds are frozen in docs/benchmark-gates.md (benchmark-gates-v1)
BEFORE any correlation is computed on real data. This module only
evaluates small JSON inputs; it downloads nothing and never promotes
headline eligibility by itself. Missing required input is
``insufficient_data`` (fail-closed), never an implicit pass.
Stdlib only. CLI: ``python src/benchmark_gate.py input.json``
(exit 0 only if every evaluated gate is pass/conditional).
"""
import json
import math
import random
import sys

THRESHOLDS_VERSION = "benchmark-gates-v1"
# Gate A
MIN_NATIONAL_COVERAGE = 0.98
MIN_GOVERNORATE_COVERAGE = 0.95
MAX_MASK_SENSITIVITY_NATIONAL = 0.02   # strict <
MAX_MASK_SENSITIVITY_GOVERNORATE = 0.05  # strict <
MASK_BASE_RADIUS_KM = "5"
MASK_RADII_KM = {"1.4", "2.5", "5", "10"}  # frozen set, no cherry-picking
EXPECTED_GOVERNORATES = 14
CONCENTRATION_WARN_SHARE = 0.50        # > => conditional, not fail
# Gate B
MIN_MONTHS_OVERLAP = 24
MIN_SPEARMAN_GOVERNORATES = 0.85
MIN_SIGN_AGREEMENT_SENSORS = 0.75
MIN_SPEARMAN_ANNUAL = 0.85
MIN_SIGN_AGREEMENT_NADIR = 0.70
# Gate D
MAX_RERUN_RELATIVE_DIFFERENCE = 0.001
DEFAULT_BOOTSTRAP_SEED = 20261224
DEFAULT_BOOTSTRAP_ITERATIONS = 2000


def _check(name, status, value=None, threshold=None, detail=None):
    return {"name": name, "status": status, "value": value,
            "threshold": threshold, "detail": detail}


def _aggregate(checks):
    statuses = {c["status"] for c in checks}
    if "fail" in statuses:
        return "fail"
    if "insufficient_data" in statuses:
        return "insufficient_data"
    if "indeterminate" in statuses:
        return "indeterminate"
    if "warn" in statuses:
        return "conditional"
    return "pass"


def _is_number(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) \
        and math.isfinite(x)


def _mask_sensitivity(by_radius):
    """(max-min)/SOL@base-radius, or None if not computable."""
    if not isinstance(by_radius, dict) or set(by_radius) != MASK_RADII_KM:
        return None
    base = by_radius.get(MASK_BASE_RADIUS_KM)
    values = [v for v in by_radius.values() if _is_number(v)]
    if not _is_number(base) or base == 0 or len(values) != len(by_radius):
        return None
    return (max(values) - min(values)) / abs(base)


def evaluate_gate_a(data):
    data = data if isinstance(data, dict) else {}
    checks = []
    cov = data.get("national_coverage")
    if _is_number(cov) and not 0.0 <= cov <= 1.0:
        cov = None  # impossible coverage is unusable input, not a pass
    checks.append(_check(
        "national_coverage",
        "insufficient_data" if not _is_number(cov)
        else "pass" if cov >= MIN_NATIONAL_COVERAGE else "fail",
        cov if _is_number(cov) else None, MIN_NATIONAL_COVERAGE))
    gov_cov = data.get("governorate_coverage")
    if not isinstance(gov_cov, dict) or \
            len(gov_cov) != EXPECTED_GOVERNORATES or \
            not all(_is_number(v) and 0.0 <= v <= 1.0
                    for v in gov_cov.values()):
        checks.append(_check("governorate_coverage", "insufficient_data",
                             None, MIN_GOVERNORATE_COVERAGE))
    else:
        worst = min(gov_cov.values())
        checks.append(_check(
            "governorate_coverage",
            "pass" if worst >= MIN_GOVERNORATE_COVERAGE else "fail",
            worst, MIN_GOVERNORATE_COVERAGE,
            {"below_threshold": sorted(
                k for k, v in gov_cov.items()
                if v < MIN_GOVERNORATE_COVERAGE)}))
    sens = _mask_sensitivity(data.get("mask_sol_by_radius_km"))
    checks.append(_check(
        "mask_sensitivity_national",
        "insufficient_data" if sens is None
        else "pass" if sens < MAX_MASK_SENSITIVITY_NATIONAL else "fail",
        sens, MAX_MASK_SENSITIVITY_NATIONAL))
    gov_mask = data.get("mask_sol_by_radius_km_by_governorate")
    if not isinstance(gov_mask, dict) or \
            len(gov_mask) != EXPECTED_GOVERNORATES:
        checks.append(_check("mask_sensitivity_governorates",
                             "insufficient_data", None,
                             MAX_MASK_SENSITIVITY_GOVERNORATE))
    else:
        per_gov = {k: _mask_sensitivity(v) for k, v in gov_mask.items()}
        if any(v is None for v in per_gov.values()):
            checks.append(_check("mask_sensitivity_governorates",
                                 "insufficient_data", None,
                                 MAX_MASK_SENSITIVITY_GOVERNORATE,
                                 {"not_computable": sorted(
                                     k for k, v in per_gov.items()
                                     if v is None)}))
        else:
            worst = max(per_gov.values())
            checks.append(_check(
                "mask_sensitivity_governorates",
                "pass" if worst < MAX_MASK_SENSITIVITY_GOVERNORATE
                else "fail",
                worst, MAX_MASK_SENSITIVITY_GOVERNORATE,
                {"above_threshold": sorted(
                    k for k, v in per_gov.items()
                    if v >= MAX_MASK_SENSITIVITY_GOVERNORATE)}))
    top = data.get("top1pct_share")
    if _is_number(top) and not 0.0 <= top <= 1.0:
        top = None
    checks.append(_check(
        "top1pct_concentration",
        "insufficient_data" if not _is_number(top)
        else "warn" if top > CONCENTRATION_WARN_SHARE else "pass",
        top if _is_number(top) else None, CONCENTRATION_WARN_SHARE,
        "companion without-Damascus/Aleppo analysis required"
        if _is_number(top) and top > CONCENTRATION_WARN_SHARE else None))
    return {"verdict": _aggregate(checks), "checks": checks}


def _ranks(values):
    """Average ranks (1-based), ties share the mean rank."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        mean_rank = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = mean_rank
        i = j + 1
    return ranks


def spearman(xs, ys):
    """Spearman rho, or None if undefined (n<3 or constant series)."""
    if len(xs) != len(ys) or len(xs) < 3:
        return None
    rx, ry = _ranks(xs), _ranks(ys)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = math.sqrt(sum((a - mx) ** 2 for a in rx)
                    * sum((b - my) ** 2 for b in ry))
    return None if den == 0 else num / den


def _paired_dicts(a, b):
    if not isinstance(a, dict) or not isinstance(b, dict):
        return None
    keys = sorted(set(a) & set(b))
    if len(keys) != EXPECTED_GOVERNORATES or \
            len(a) != EXPECTED_GOVERNORATES or \
            len(b) != EXPECTED_GOVERNORATES or \
            not all(_is_number(a[k]) and _is_number(b[k]) for k in keys):
        return None
    return [a[k] for k in keys], [b[k] for k in keys]


def sign_agreement(series_a, series_b):
    """Share of months where month-on-month changes share a sign.

    Zero-change months (in either series) are excluded from the
    denominator and reported; returns (share_or_None, n_used, n_zero).
    """
    if not isinstance(series_a, list) or not isinstance(series_b, list) \
            or len(series_a) != len(series_b) or len(series_a) < 2 \
            or not all(_is_number(v) for v in series_a + series_b):
        return None, 0, 0
    agree = used = zero = 0
    for i in range(1, len(series_a)):
        da = series_a[i] - series_a[i - 1]
        db = series_b[i] - series_b[i - 1]
        if da == 0 or db == 0:
            zero += 1
            continue
        used += 1
        agree += (da > 0) == (db > 0)
    return (agree / used if used else None), used, zero


def _spearman_check(name, a, b, threshold, optional=False):
    paired = _paired_dicts(a, b)
    rho = spearman(*paired) if paired else None
    if rho is None:
        # Optional check is skipped only when the *reference* (b) is
        # absent; a present-but-unusable reference is insufficient.
        status = "not_evaluated" if optional and b is None \
            else "insufficient_data"
        return _check(name, status, None, threshold)
    return _check(name, "pass" if rho >= threshold else "fail",
                  rho, threshold)


def _sign_check(name, a, b, threshold, optional=False):
    share, used, zero = sign_agreement(a, b)
    if share is None:
        status = "not_evaluated" if optional and a is None \
            else "insufficient_data"
        return _check(name, status, None, threshold,
                      {"months_used": used, "zero_change_months": zero})
    return _check(name, "pass" if share >= threshold else "fail",
                  share, threshold,
                  {"months_used": used, "zero_change_months": zero})


def evaluate_gate_b(data):
    data = data if isinstance(data, dict) else {}
    months = data.get("months_overlap")
    checks = [_check(
        "months_overlap",
        "insufficient_data" if not _is_number(months)
        else "pass" if months >= MIN_MONTHS_OVERLAP else "fail",
        months if _is_number(months) else None, MIN_MONTHS_OVERLAP)]
    checks.append(_spearman_check(
        "spearman_governorates_sensors",
        data.get("governorate_sol_primary"),
        data.get("governorate_sol_secondary"),
        MIN_SPEARMAN_GOVERNORATES))
    _prim, _sec = (data.get("national_monthly_primary"),
                   data.get("national_monthly_secondary"))
    if not (isinstance(_prim, list) and isinstance(_sec, list)
            and len(_prim) >= MIN_MONTHS_OVERLAP
            and len(_sec) >= MIN_MONTHS_OVERLAP):
        # A claimed 24-month overlap backed by a shorter series is
        # insufficient data, never a pass on a handful of changes.
        _prim = _sec = None
    checks.append(_sign_check(
        "sign_agreement_sensors", _prim, _sec,
        MIN_SIGN_AGREEMENT_SENSORS))
    checks.append(_spearman_check(
        "spearman_governorates_annual_reference",
        data.get("governorate_sol_primary"),
        data.get("annual_governorate_sol_reference"),
        MIN_SPEARMAN_ANNUAL, optional=True))
    checks.append(_sign_check(
        "sign_agreement_allangle_nearnadir",
        data.get("allangle_monthly"),
        data.get("nearnadir_monthly_intersection"),
        MIN_SIGN_AGREEMENT_NADIR, optional=True))
    evaluated = [c for c in checks if c["status"] != "not_evaluated"]
    return {"verdict": _aggregate(evaluated), "checks": checks}


def block_bootstrap_ci(block_changes, seed=DEFAULT_BOOTSTRAP_SEED,
                       iterations=DEFAULT_BOOTSTRAP_ITERATIONS):
    """95% percentile CI for the summed change, resampling whole blocks.

    Fixed seed => reproducible. Returns (low, high, point) or None.
    """
    if not isinstance(block_changes, list) or len(block_changes) < 2 \
            or not all(_is_number(v) for v in block_changes) \
            or not isinstance(iterations, int) or iterations < 100:
        return None
    rng = random.Random(seed)
    n = len(block_changes)
    totals = sorted(
        sum(block_changes[rng.randrange(n)] for _ in range(n))
        for _ in range(iterations))
    low = totals[int(0.025 * iterations)]
    high = totals[min(iterations - 1, int(0.975 * iterations))]
    return low, high, sum(block_changes)


def evaluate_gate_d(data):
    data = data if isinstance(data, dict) else {}
    ci = block_bootstrap_ci(
        data.get("block_changes"),
        seed=data.get("bootstrap_seed", DEFAULT_BOOTSTRAP_SEED),
        iterations=data.get("bootstrap_iterations",
                            DEFAULT_BOOTSTRAP_ITERATIONS))
    if ci is None:
        checks = [_check("block_bootstrap_ci", "insufficient_data")]
    else:
        low, high, point = ci
        excludes_zero = low > 0 or high < 0
        checks = [_check(
            "block_bootstrap_ci",
            "pass" if excludes_zero else "indeterminate",
            point, None,
            {"ci95_low": low, "ci95_high": high,
             "seed": data.get("bootstrap_seed", DEFAULT_BOOTSTRAP_SEED),
             "iterations": data.get("bootstrap_iterations",
                                    DEFAULT_BOOTSTRAP_ITERATIONS),
             "claim": "directional" if excludes_zero
                      else "no_distinguishable_change"})]
    rerun = data.get("rerun_relative_difference")
    if rerun is None:
        checks.append(_check("rerun_reproducibility", "not_evaluated",
                             None, MAX_RERUN_RELATIVE_DIFFERENCE))
    else:
        checks.append(_check(
            "rerun_reproducibility",
            "insufficient_data" if not _is_number(rerun) or rerun < 0
            else "pass" if rerun <= MAX_RERUN_RELATIVE_DIFFERENCE
            else "fail",
            rerun if _is_number(rerun) else None,
            MAX_RERUN_RELATIVE_DIFFERENCE))
    evaluated = [c for c in checks if c["status"] != "not_evaluated"]
    return {"verdict": _aggregate(evaluated), "checks": checks}


def evaluate(payload):
    payload = payload if isinstance(payload, dict) else {}
    gates = {"gate_a": evaluate_gate_a(payload.get("gate_a")),
             "gate_b": evaluate_gate_b(payload.get("gate_b")),
             "gate_d": evaluate_gate_d(payload.get("gate_d"))}
    verdicts = {g["verdict"] for g in gates.values()}
    # A+B+D pass/conditional => headline *brightness* claim only.
    # Gate C (external reference) is not computed in v1, so an
    # electrification claim is never licensed by this script.
    brightness = verdicts <= {"pass", "conditional"}
    return {"thresholds_version": THRESHOLDS_VERSION, "gates": gates,
            "headline_brightness_eligible": brightness,
            "headline_electrification_eligible": False,
            "gate_c": "not_evaluated_in_v1"}


def main(argv):
    if len(argv) != 2:
        print("usage: benchmark_gate.py <input.json>", file=sys.stderr)
        return 2
    with open(argv[1], encoding="utf-8") as fh:
        result = evaluate(json.load(fh))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["headline_brightness_eligible"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
