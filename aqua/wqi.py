"""Water Quality Index calculation (weighted arithmetic, Horton 1965 / Brown 1972 family).

Owner: Member 2 (ML). Replaces the stub in the repo. Input columns are the `sample`
table's (db/schema.sql); output rows match `wqi_result` (sample_id, wqi, band,
params_used TEXT[], method_version; primary key (sample_id, method_version)).

The method in one place (so it can be defended in a viva):

    q_i  = 100 * (V_i - Videal_i) / (S_i - Videal_i)       sub-index of parameter i
           (pH uses the ABSOLUTE deviation: q = 100 * |V - Videal| / (S - Videal))
    w_i  = K / S_i,   K = 1 / sum(1 / S_i)                 unit weights, sum to 1
    WQI  = sum(w_i * q_i) / sum(w_i)   over parameters that are present

V = observed value, S = limit (standard), Videal = value in perfectly clean water.
A parameter exactly at its limit has q = 100; at its ideal value q = 0.

Settled by the 5 Oct report (section 2.3, 3.3, 3.5): ideal values (pH 7.0, DO 14.6 mg/L, all
others 0), limits, absolute pH deviation, weights renormalised over the parameters present
(params_used stored per row), and DO above 14.6 mg/L flagged and excluded from the WQI.

Left open by that report ("fix in weeks 3-4") and DECIDED by the team's data, see DEFAULT_METHOD:
    * coliform: sub-index capped at q = 1000 (= 5,000 MPN/100 mL, ten times the limit)
    * minimum set: pH, DO and BOD required, plus at least one of nitrate or fecal coliform
Log-scaling of coliform (the report's third option) is not implemented.

Run `python -m aqua.wqi` to print the weight/limit consistency check and the TODO list.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Mapping, Optional

# Canonical short keys, in a fixed order (this order is also the params_used order).
PARAMS = ("ph", "do", "bod", "tds", "nitrate", "coliform")

# Column of the `sample` table that holds each parameter (FIXED NAMES from the brief).
SAMPLE_COLUMNS = {
    "ph": "ph",
    "do": "do_mg_l",
    "bod": "bod_mg_l",
    "tds": "tds_mg_l",
    "nitrate": "nitrate_mg_l",
    "coliform": "fecal_coliform",
}

# Unit weights, exactly as given in the brief (they sum to 1.0000).
WEIGHTS = {
    "ph": 0.1737,
    "do": 0.2953,
    "bod": 0.4922,
    "tds": 0.0030,
    "nitrate": 0.0328,
    "coliform": 0.0030,
}

# Limits S_i. pH 8.5 and TDS 500 mg/L are cited by the 5 Oct report (per the 18 Oct
# report, Appendix E). DO 5, BOD 3, nitrate 45, coliform 500 are the values stated in the
# project brief as implied by the weights.
# TODO: confirm DO, BOD, nitrate and coliform limits (and their units) against the 5 Oct report.
# The nitrate limit 45 mg/L is expressed AS NO3 (docs/data_cards.md item 1: verify in IS 10500),
# but sample.nitrate_mg_l is stored AS N, so compute_wqi_frame converts N -> NO3 (see below).
LIMITS = {
    "ph": 8.5,
    "do": 5.0,
    "bod": 3.0,
    "tds": 500.0,
    "nitrate": 45.0,
    "coliform": 500.0,
}

# Bands: upper edge inclusive. Anything above the last edge is "Unfit".
BANDS = ((25.0, "Excellent"), (50.0, "Good"), (75.0, "Poor"), (100.0, "Very Poor"))
UNFIT = "Unfit"


class WqiConfigError(RuntimeError):
    """The method still has unresolved TODOs; refusing to produce numbers."""


class SuspiciousValue(ValueError):
    """Value is physically odd rather than malformed (DO above the 14.6 mg/L reference).
    5 Oct report 3.3: flag it and exclude the sample from the WQI until resolved."""


class InsufficientData(ValueError):
    """Too few parameters (or a required one is missing) under the missing-value rule."""


@dataclass(frozen=True)
class Cap:
    """Coliform policy. on='none' = uncapped (an explicit choice), 'value' caps the
    concentration, 'q' caps the sub-index."""
    on: str
    maximum: Optional[float] = None

    def __post_init__(self):
        if self.on not in ("none", "value", "q"):
            raise ValueError("Cap.on must be 'none', 'value' or 'q'")
        if self.on != "none" and self.maximum is None:
            raise ValueError("Cap needs a maximum unless on='none'")


@dataclass(frozen=True)
class MissingRule:
    """WQI is computed only if at least min_params are present, all `required` are present,
    and (when any_of is not empty) at least one of `any_of` is present."""
    min_params: int
    required: frozenset = frozenset()
    any_of: frozenset = frozenset()


@dataclass(frozen=True)
class WqiMethod:
    weights: Mapping[str, float]
    limits: Mapping[str, float]
    ideals: Mapping[str, Optional[float]]
    coliform_cap: Optional[Cap]
    missing_rule: Optional[MissingRule]
    nitrate_n_to_no3: float = 4.4268          # NO3 = N x 4.4268, from docs/data_cards.md

    def unresolved(self) -> list[str]:
        todo = [f"ideal value for {p}" for p in PARAMS if self.ideals.get(p) is None]
        if self.coliform_cap is None:
            todo.append("coliform cap")
        if self.missing_rule is None:
            todo.append("missing-value rule")
        return todo

    @property
    def version(self) -> str:
        """method_version: changes automatically whenever any constant changes."""
        cap = None if self.coliform_cap is None else [self.coliform_cap.on, self.coliform_cap.maximum]
        rule = None if self.missing_rule is None else [
            self.missing_rule.min_params, sorted(self.missing_rule.required),
            sorted(self.missing_rule.any_of)]
        blob = json.dumps(
            {"formula": "brown6-abs-ph", "weights": dict(self.weights), "limits": dict(self.limits),
             "ideals": dict(self.ideals), "cap": cap, "rule": rule,
             "no3": self.nitrate_n_to_no3},
            sort_keys=True,
        )
        return "brown6-" + hashlib.sha256(blob.encode()).hexdigest()[:8]


# Production method. Ideals are from the 5 Oct report (section 2.3: pH 7.0, DO 14.6, all others 0).
IDEALS = {"ph": 7.0, "do": 14.6, "bod": 0.0, "tds": 0.0, "nitrate": 0.0, "coliform": 0.0}

# DECISIONS (data cards, 5 Dec 2026; the 5 Oct report left both open):
#
# coliform_cap = Cap("q", 1000): the NWMP-2024 bacteriological file spans 2 to 1.6 billion MPN/100 mL,
#   so uncapped, one coliform value (weight only 0.003) could alone push a sample to "Unfit". Past
#   ten times the limit (5,000 MPN/100 mL) the sample is already grossly contaminated and the exact
#   count says little. The cap limits coliform's push on the WQI to 0.003 x 1000 = 3 points.
#   The audit (ml/wqi_pipeline.py audit) shows the band counts for q caps of 1000 / 100 / uncapped.
#
# missing_rule: pH, DO and BOD are filled in about 100% of CPCB event rows and NWMP physico rows,
#   and carry 96% of the weight. Nitrate is blank in some CPCB rows (none in 2019); TDS is blank in
#   all CPCB event rows. "At least one of nitrate or coliform" is the report's own example; CPCB
#   event rows all have coliform, so they pass. NWMP physico rows (annual min/max, no nitrate or
#   coliform in the same row) and NWMP bacterio rows (coliform only) get NO WQI. That is intended:
#   a "min" row is not a real water sample (data cards, section 3), and a score from pH/DO/BOD/TDS
#   alone would not be comparable with the CPCB scores. params_used records what each score used.
DEFAULT_METHOD = WqiMethod(
    weights=WEIGHTS,
    limits=LIMITS,
    ideals=IDEALS,
    coliform_cap=Cap("q", 1000.0),
    missing_rule=MissingRule(
        min_params=4,
        required=frozenset({"ph", "do", "bod"}),
        any_of=frozenset({"nitrate", "coliform"}),
    ),
)


@dataclass(frozen=True)
class WqiResult:
    wqi: float
    band: str
    params_used: tuple
    sub_indices: Mapping[str, float]
    method_version: str


def band_for(wqi: float) -> str:
    for upper, name in BANDS:
        if wqi <= upper:
            return name
    return UNFIT


def _is_missing(v) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v))


def _check_value(param: str, v: float) -> None:
    if not math.isfinite(v):
        raise ValueError(f"{param}: value is not finite ({v})")
    if param == "ph" and not 0.0 <= v <= 14.0:
        raise ValueError(f"ph: {v} is outside 0-14")
    if v < 0:
        raise ValueError(f"{param}: negative value {v}")


def sub_index(param: str, value: float, method: WqiMethod) -> float:
    """Sub-index q for one parameter. Needs the ideal value to be filled in."""
    vi, s = method.ideals[param], method.limits[param]
    if vi is None:
        raise WqiConfigError(f"ideal value for {param} is not set")
    _check_value(param, value)
    cap = method.coliform_cap if param == "coliform" else None
    if cap is not None and cap.on == "value":
        value = min(value, cap.maximum)
    deviation = abs(value - vi) if param == "ph" else (value - vi)
    q = 100.0 * deviation / (s - vi)
    if q < 0:   # only DO can: above its 14.6 reference value
        raise SuspiciousValue(f"{param}: {value} is above the reference value {vi}")
    if cap is not None and cap.on == "q":
        q = min(q, cap.maximum)
    return q


def compute_wqi(values: Mapping[str, Optional[float]], method: WqiMethod = DEFAULT_METHOD) -> WqiResult:
    """values: canonical keys (PARAMS) -> number or None/NaN for missing."""
    todo = method.unresolved()
    if todo:
        raise WqiConfigError("WQI method has unresolved TODOs: " + "; ".join(todo))
    unknown = set(values) - set(PARAMS)
    if unknown:
        raise ValueError(f"unknown parameter keys: {sorted(unknown)}")

    present = [p for p in PARAMS if not _is_missing(values.get(p))]
    rule = method.missing_rule
    if (len(present) < rule.min_params or not rule.required <= set(present)
            or (rule.any_of and not rule.any_of & set(present))):
        raise InsufficientData(f"present={present}, rule={rule}")

    q = {p: sub_index(p, float(values[p]), method) for p in present}
    w_sum = sum(method.weights[p] for p in present)
    # round to 6 dp so float noise (100.00000000000001) cannot flip an exact band edge
    wqi = round(sum(method.weights[p] * q[p] for p in present) / w_sum, 6)
    return WqiResult(wqi=wqi, band=band_for(wqi), params_used=tuple(present),
                     sub_indices=q, method_version=method.version)


def compute_wqi_frame(df, method: WqiMethod = DEFAULT_METHOD):
    """Row-wise WQI for a DataFrame with `sample` columns + sample_id.

    Returns sample_id, wqi, band, params_used, method_version, status where status is
    ok | insufficient_params | invalid_value | suspicious_value (DO above 14.6). Bad rows are
    kept with wqi=None and a status (never silently dropped) so the audit can count them. Only
    status == "ok" rows are written to wqi_result (wqi NOT NULL, CHECK wqi >= 0). Config errors
    are NOT caught.

    sample.nitrate_mg_l is nitrate-N; it is multiplied by method.nitrate_n_to_no3 here because
    the nitrate limit (45 mg/L) is expressed as NO3.
    """
    import pandas as pd

    missing_cols = [c for c in ["sample_id", *SAMPLE_COLUMNS.values()] if c not in df.columns]
    if missing_cols:
        raise KeyError(f"columns missing from frame: {missing_cols}")

    out = []
    for rec in df.to_dict("records"):
        vals = {p: (None if pd.isna(rec[c]) else float(rec[c])) for p, c in SAMPLE_COLUMNS.items()}
        if vals["nitrate"] is not None:
            vals["nitrate"] *= method.nitrate_n_to_no3
        row = {"sample_id": rec["sample_id"], "wqi": None, "band": None,
               "params_used": [], "method_version": method.version}
        try:
            r = compute_wqi(vals, method)
            row.update(wqi=r.wqi, band=r.band, params_used=list(r.params_used), status="ok")
        except InsufficientData:
            row["status"] = "insufficient_params"
        except SuspiciousValue:
            row["status"] = "suspicious_value"
        except WqiConfigError:
            raise
        except ValueError:
            row["status"] = "invalid_value"
        out.append(row)
    return pd.DataFrame(out, columns=["sample_id", "wqi", "band", "params_used",
                                      "method_version", "status"])


def weight_check(weights: Mapping[str, float] = WEIGHTS, limits: Mapping[str, float] = LIMITS) -> dict:
    """Do the unit weights match w_i = K / S_i for the stated limits (weights rounded to 4 dp)?"""
    k = 1.0 / sum(1.0 / limits[p] for p in PARAMS)
    rows = []
    for p in PARAMS:
        exact = k / limits[p]
        rows.append({
            "param": p,
            "given": weights[p],
            "exact": exact,
            "match": abs(round(exact, 4) - weights[p]) < 1e-12,
            "implied_limit": k / weights[p],   # the limit this given weight would imply
            "stated_limit": limits[p],
        })
    return {"k": k, "sum_given": sum(weights.values()), "rows": rows}


if __name__ == "__main__":
    chk = weight_check()
    print(f"K = {chk['k']:.5f}   sum of given weights = {chk['sum_given']:.4f}")
    print(f"{'param':9}{'given':>8}{'exact':>10}{'match(4dp)':>12}{'implied S':>11}{'stated S':>10}")
    for r in chk["rows"]:
        print(f"{r['param']:9}{r['given']:8.4f}{r['exact']:10.6f}{str(r['match']):>12}"
              f"{r['implied_limit']:11.1f}{r['stated_limit']:10.1f}")
    todo = DEFAULT_METHOD.unresolved()
    print("\nUnresolved TODOs:", todo if todo else "none")
    print("method_version:", DEFAULT_METHOD.version)
