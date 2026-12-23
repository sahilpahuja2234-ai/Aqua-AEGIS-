"""Same numbers as tests/firmware/test_node.cpp, so node and server agree."""

import math

import pytest

from aqua import sensor_math as sm


def test_temp_fault_values():
    assert sm.temp_is_fault(-127.0)
    assert sm.temp_is_fault(85.0)
    assert sm.temp_is_fault(None)
    assert sm.temp_is_fault(float("nan"))
    assert not sm.temp_is_fault(25.0)
    assert not sm.temp_is_fault(84.9)


def test_v25_eq4():
    assert sm.v25(1.2, 25.0) == pytest.approx(1.2)
    assert sm.v25(1.2, 35.0) == pytest.approx(1.0)


def test_ec25_eq5():
    assert sm.ec25(1.0, 25.0, 1.0) == pytest.approx(734.95, abs=1e-9)
    assert sm.ec25(1.2, 35.0, 2.0) == pytest.approx(1469.90, abs=1e-9)
    assert sm.ec25(0.0, 25.0, 1.0) == 0.0


def test_tds_eq6():
    assert sm.tds_derived(1000.0) == pytest.approx(500.0)


def test_ph_line():
    assert sm.ph_from_voltage(1.5, -5.0, 14.5) == pytest.approx(7.0)


def test_turbidity_index_eq7():
    assert sm.turbidity_index(2.0, 4.0) == pytest.approx(50.0)
    assert sm.turbidity_index(4.0, 4.0) == 0.0
    assert math.isnan(sm.turbidity_index(2.0, 0.0))
    assert math.isnan(sm.turbidity_index(2.0, None))


def test_divider_ratio_brings_4v5_below_3v6():
    assert sm.TURB_DIVIDER_RATIO == pytest.approx(0.6875)
    assert 4.5 * sm.TURB_DIVIDER_RATIO == pytest.approx(3.09375)
    assert 4.5 * sm.TURB_DIVIDER_RATIO < 3.6
