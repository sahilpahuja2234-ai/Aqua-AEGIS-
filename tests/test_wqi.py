"""Tests for aqua/wqi.py. Run from the repo root:  python -m pytest tests/test_wqi.py -q

Ideals, limits and weights are the real ones (5 Oct report); DEFAULT_METHOD holds the team's
decisions on coliform and the minimum parameter set. TEST_METHOD below uses different, SYNTHETIC
policies so the formula can be tested in isolation; it is not the project's method.
"""
import dataclasses
import math

import pandas as pd
import pytest

from aqua.wqi import (
    DEFAULT_METHOD, IDEALS, LIMITS, PARAMS, WEIGHTS, Cap, InsufficientData, MissingRule,
    SuspiciousValue, WqiConfigError, band_for, compute_wqi, compute_wqi_frame, sub_index,
    weight_check,
)

# Fixture policies (not project decisions).
TEST_METHOD = dataclasses.replace(
    DEFAULT_METHOD, coliform_cap=Cap("q", 200.0), missing_rule=MissingRule(min_params=3))
# What the report's worked examples assume: coliform uncapped, all six parameters present.
REPORT_METHOD = dataclasses.replace(
    DEFAULT_METHOD, coliform_cap=Cap("none"), missing_rule=MissingRule(min_params=6))


# ---- constants from the 5 Oct report -----------------------------------------------
def test_ideals_limits_weights_match_report():
    assert IDEALS == {"ph": 7.0, "do": 14.6, "bod": 0.0, "tds": 0.0, "nitrate": 0.0, "coliform": 0.0}
    assert LIMITS == {"ph": 8.5, "do": 5.0, "bod": 3.0, "tds": 500.0, "nitrate": 45.0, "coliform": 500.0}
    assert sum(WEIGHTS.values()) == pytest.approx(1.0, abs=1e-9)
    assert weight_check()["k"] == pytest.approx(1.4767, abs=5e-5)     # report: K = 1.4767


def test_weights_match_limits_to_4dp():
    chk = weight_check()
    assert all(r["match"] for r in chk["rows"]), chk
    implied = {r["param"]: r["implied_limit"] for r in chk["rows"]}
    for p in ("ph", "do", "bod", "nitrate"):
        assert implied[p] == pytest.approx(LIMITS[p], rel=1e-3)
    # TDS and coliform weights (0.0030) are too coarse to pin the limit: 492 vs 500
    assert implied["tds"] == pytest.approx(500.0, rel=0.02)
    assert implied["coliform"] == pytest.approx(500.0, rel=0.02)


# ---- the decided method (DEFAULT_METHOD) ---------------------------------------------------
OPEN_METHOD = dataclasses.replace(DEFAULT_METHOD, coliform_cap=None, missing_rule=None)


def test_default_method_is_fully_decided():
    assert DEFAULT_METHOD.unresolved() == []
    assert DEFAULT_METHOD.coliform_cap == Cap("q", 1000.0)
    assert DEFAULT_METHOD.missing_rule.min_params == 4


def test_a_method_with_open_policies_refuses_to_run():
    assert OPEN_METHOD.unresolved() == ["coliform cap", "missing-value rule"]
    with pytest.raises(WqiConfigError) as e:
        compute_wqi({"ph": 7.0, "do": 8.0, "bod": 2.0}, OPEN_METHOD)
    assert "coliform cap" in str(e.value) and "missing-value rule" in str(e.value)


def test_default_scores_a_cpcb_event_like_row():
    # CPCB events: pH, DO, BOD, coliform filled; no TDS; nitrate sometimes
    r = compute_wqi({"ph": 7.5, "do": 6.0, "bod": 4.0, "coliform": 100.0})
    assert r.params_used == ("ph", "do", "bod", "coliform")


def test_default_gives_no_score_to_nwmp_like_rows():
    with pytest.raises(InsufficientData):                                   # physico: pH, DO, BOD, TDS
        compute_wqi({"ph": 7.2, "do": 7.0, "bod": 2.0, "tds": 300.0})
    with pytest.raises(InsufficientData):                                   # bacterio: coliform only
        compute_wqi({"coliform": 2.0})


def test_default_coliform_cap_stops_one_huge_count_deciding_the_class():
    clean = {"ph": 7.0, "do": 14.6, "bod": 0.0, "coliform": 1.6e9}          # NWMP-scale maximum
    capped = compute_wqi(clean)
    assert capped.sub_indices["coliform"] == pytest.approx(1000.0)
    assert capped.wqi == pytest.approx(3.0 / 0.9642, abs=1e-3)               # 0.003*1000 / sum(w present)
    assert capped.band == "Excellent"
    uncapped = compute_wqi(clean, dataclasses.replace(DEFAULT_METHOD, coliform_cap=Cap("none")))
    assert uncapped.band == "Unfit"                                          # why the cap exists


# ---- at-limit and at-ideal --------------------------------------------------------------
@pytest.mark.parametrize("p", PARAMS)
def test_each_parameter_at_its_limit_gives_q_100(p):
    assert sub_index(p, LIMITS[p], TEST_METHOD) == pytest.approx(100.0)


def test_all_at_limit_gives_wqi_100_very_poor():
    r = compute_wqi(dict(LIMITS), REPORT_METHOD)
    assert r.wqi == pytest.approx(100.0)
    assert r.band == "Very Poor"          # report 2.3: meeting every limit is 100, Very Poor


def test_all_at_ideal_gives_wqi_0_excellent():
    r = compute_wqi(dict(IDEALS), REPORT_METHOD)
    assert r.wqi == pytest.approx(0.0, abs=1e-9) and r.band == "Excellent"


# ---- the 5 Oct report's worked examples (section 2.3) ---------------------------------------
def test_report_worked_example_sample_a():
    r = compute_wqi({"ph": 7.8, "do": 5.6, "bod": 4.5, "tds": 320.0, "nitrate": 12.0,
                     "coliform": 900.0}, REPORT_METHOD)
    q = r.sub_indices
    assert [round(q[p], 1) for p in PARAMS] == [53.3, 93.8, 150.0, 64.0, 26.7, 180.0]
    assert r.wqi == pytest.approx(112.4, abs=0.05) and r.band == "Unfit"


def test_report_worked_example_sample_b():
    r = compute_wqi({"ph": 7.5, "do": 7.0, "bod": 2.0, "tds": 300.0, "nitrate": 10.0,
                     "coliform": 200.0}, REPORT_METHOD)
    q = r.sub_indices
    assert [round(q[p], 1) for p in PARAMS] == [33.3, 79.2, 66.7, 60.0, 22.2, 40.0]
    assert r.wqi == pytest.approx(63.0, abs=0.05) and r.band == "Poor"


# ---- pH absolute deviation (documented consequences) ------------------------------------------
def test_ph_is_symmetric_around_7_not_around_the_bis_range():
    assert sub_index("ph", 5.5, TEST_METHOD) == pytest.approx(100.0)
    assert sub_index("ph", 8.5, TEST_METHOD) == pytest.approx(100.0)
    assert sub_index("ph", 6.5, TEST_METHOD) == pytest.approx(100 * 0.5 / 1.5)   # BIS lower limit, q ~ 33


# ---- DO above the 14.6 reference value: flagged and excluded (report 3.3) ---------------------
def test_do_at_reference_is_zero_and_above_is_suspicious():
    assert sub_index("do", 14.6, TEST_METHOD) == pytest.approx(0.0)
    with pytest.raises(SuspiciousValue):
        sub_index("do", 14.7, TEST_METHOD)
    with pytest.raises(SuspiciousValue):
        compute_wqi({"ph": 7.0, "do": 26.0, "bod": 1.0}, TEST_METHOD)


# ---- hand-checked examples -------------------------------------------------------------------
def test_worked_example_all_six_parameters():
    r = compute_wqi({"ph": 7.5, "do": 6.0, "bod": 4.0, "tds": 300.0, "nitrate": 20.0,
                     "coliform": 100.0}, TEST_METHOD)
    assert r.wqi == pytest.approx(99.5684, abs=1e-3)   # sum(w*q) by hand, sum(w) = 1
    assert r.band == "Very Poor" and r.params_used == PARAMS


def test_missing_parameters_renormalise_weights():
    # only pH, DO, BOD present: sum(w)=0.9612, sum(w*q)=97.8706 -> 101.82 -> Unfit
    r = compute_wqi({"ph": 7.5, "do": 6.0, "bod": 4.0, "tds": None, "nitrate": float("nan")}, TEST_METHOD)
    assert r.params_used == ("ph", "do", "bod")
    assert r.wqi == pytest.approx(101.821, abs=0.01) and r.band == "Unfit"


# ---- missing-value rule, coliform policy, bad input ----------------------------------------------
def test_too_few_parameters_raises():
    with pytest.raises(InsufficientData):
        compute_wqi({"ph": 7.0, "do": 8.0}, TEST_METHOD)


def test_required_and_any_of_rules():
    # the report's example policy: DO, BOD and pH plus at least one of nitrate or fecal coliform
    rule = MissingRule(min_params=4, required=frozenset({"ph", "do", "bod"}),
                       any_of=frozenset({"nitrate", "coliform"}))
    m = dataclasses.replace(TEST_METHOD, missing_rule=rule)
    assert compute_wqi({"ph": 7.0, "do": 8.0, "bod": 2.0, "coliform": 50.0}, m).params_used == \
        ("ph", "do", "bod", "coliform")
    with pytest.raises(InsufficientData):
        compute_wqi({"ph": 7.0, "do": 8.0, "bod": 2.0, "tds": 100.0}, m)       # neither nitrate nor coliform
    with pytest.raises(InsufficientData):
        compute_wqi({"ph": 7.0, "do": 8.0, "tds": 100.0, "coliform": 5.0}, m)  # BOD missing


def test_coliform_policies():
    assert sub_index("coliform", 5000.0, TEST_METHOD) == pytest.approx(200.0)                      # q capped
    by_value = dataclasses.replace(TEST_METHOD, coliform_cap=Cap("value", 1000.0))
    assert sub_index("coliform", 5000.0, by_value) == pytest.approx(200.0)                         # 1000/500*100
    assert sub_index("coliform", 5000.0, REPORT_METHOD) == pytest.approx(1000.0)                   # uncapped
    with pytest.raises(ValueError):
        Cap("q")            # a cap needs a maximum


@pytest.mark.parametrize("p,v", [("ph", 15.0), ("ph", -1.0), ("bod", -0.1), ("bod", float("inf"))])
def test_invalid_values_raise(p, v):
    with pytest.raises(ValueError):
        sub_index(p, v, TEST_METHOD)


def test_unknown_key_raises():
    with pytest.raises(ValueError):
        compute_wqi({"ph": 7.0, "do": 8.0, "bod": 2.0, "ammonia": 1.0}, TEST_METHOD)


# ---- bands and versioning ---------------------------------------------------------------------------
@pytest.mark.parametrize("x,b", [(0, "Excellent"), (25, "Excellent"), (25.0001, "Good"), (50, "Good"),
                                 (50.0001, "Poor"), (75, "Poor"), (75.0001, "Very Poor"),
                                 (100, "Very Poor"), (100.0001, "Unfit")])
def test_band_edges(x, b):
    assert band_for(x) == b


def test_method_version_stable_and_sensitive():
    assert TEST_METHOD.version == TEST_METHOD.version and TEST_METHOD.version.startswith("brown6-")
    assert dataclasses.replace(TEST_METHOD, limits={**LIMITS, "bod": 4.0}).version != TEST_METHOD.version
    assert dataclasses.replace(TEST_METHOD, nitrate_n_to_no3=1.0).version != TEST_METHOD.version
    assert dataclasses.replace(TEST_METHOD, coliform_cap=Cap("none")).version != TEST_METHOD.version


# ---- DataFrame wrapper --------------------------------------------------------------------------------
def frame(rows):
    cols = ["sample_id", "ph", "do_mg_l", "bod_mg_l", "tds_mg_l", "nitrate_mg_l", "fecal_coliform"]
    return pd.DataFrame(rows, columns=cols)


def test_frame_statuses_and_no_row_dropped():
    df = frame([
        [1, 7.5, 6.0, 4.0, 300.0, 20.0 / 4.4268, 100.0],   # nitrate stored AS N: 20 mg/L NO3
        [2, 7.0, 8.0, None, None, None, None],            # too few parameters
        [3, 7.0, 8.0, -2.0, 100.0, 5.0, 10.0],            # negative BOD
        [4, 7.0, 26.0, 1.0, None, None, None],            # DO above 14.6
    ])
    out = compute_wqi_frame(df, TEST_METHOD)
    assert list(out["status"]) == ["ok", "insufficient_params", "invalid_value", "suspicious_value"]
    assert len(out) == 4
    assert out.loc[0, "wqi"] == pytest.approx(99.5684, abs=1e-3)
    assert out.loc[0, "params_used"] == list(PARAMS)
    assert all(out.loc[i, "wqi"] is None or math.isnan(out.loc[i, "wqi"]) for i in (1, 2, 3))


def test_frame_converts_nitrate_n_to_no3():
    row = [1, 7.0, 14.6, 0.0, None, 10.0, None]              # 10 mg/L as N
    as_n = compute_wqi_frame(frame([row]), TEST_METHOD)
    as_no3 = compute_wqi({"ph": 7.0, "do": 14.6, "bod": 0.0, "nitrate": 44.268}, TEST_METHOD)
    assert as_n.loc[0, "wqi"] == pytest.approx(as_no3.wqi)
    # 10 mg/L as N = 44.3 as NO3, almost exactly the 45 mg/L limit (q = 98.4), not q = 22
    assert as_no3.sub_indices["nitrate"] == pytest.approx(98.373, abs=1e-3)


def test_frame_missing_column_raises():
    with pytest.raises(KeyError):
        compute_wqi_frame(pd.DataFrame({"sample_id": [1], "ph": [7.0]}), TEST_METHOD)


def test_frame_propagates_config_error():
    with pytest.raises(WqiConfigError):
        compute_wqi_frame(frame([[1, 7.0, 8.0, 2.0, 100.0, 5.0, 10.0]]), OPEN_METHOD)
