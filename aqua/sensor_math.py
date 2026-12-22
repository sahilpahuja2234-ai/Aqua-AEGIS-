"""Sensor conversions (report section V-G), shared by calibration and pages.

These mirror firmware/aqua_node/lib/NodeMath exactly; tests in
tests/test_sensor_math.py use the same numbers as the C++ tests, so the
node and the server cannot silently disagree.

    (4) V25  = V / (1 + 0.02 (T - 25))
    (5) EC25 = g (133.42 V25^3 - 255.86 V25^2 + 857.39 V25)     [uS/cm]
    (6) TDS  = k_e EC25, k_e = 0.5                               [mg/L]
    (7) TI   = 100 (Vclear - V) / Vclear                         [%]

TDS from (6) is a Derived value for display only. It is never used to judge
the 500 mg/L limit (report V-G).
"""

from __future__ import annotations

import math

TEMP_COEFF = 0.02           # eq. (4), per degree C
EC_POLY = (133.42, -255.86, 857.39)   # eq. (5): V^3, V^2, V coefficients
TDS_KE = 0.5                # eq. (6)
TURB_DIVIDER_RATIO = 22.0 / (10.0 + 22.0)   # 0.6875 (report V-F)


def temp_is_fault(t_c: float | None) -> bool:
    """DS18B20 gives -127 C when disconnected and exactly 85 C at power-on."""
    if t_c is None or (isinstance(t_c, float) and math.isnan(t_c)):
        return True
    return t_c <= -127.0 or t_c == 85.0


def v25(v: float, t_c: float) -> float:
    """Eq. (4): voltage referred to 25 C."""
    return v / (1.0 + TEMP_COEFF * (t_c - 25.0))


def ec_poly(v_25: float) -> float:
    """The vendor polynomial in eq. (5) without the gain."""
    a, b, c = EC_POLY
    return a * v_25 ** 3 + b * v_25 ** 2 + c * v_25


def ec25(v: float, t_c: float, gain: float) -> float:
    """Eq. (5): EC at 25 C in uS/cm."""
    return gain * ec_poly(v25(v, t_c))


def tds_derived(ec_25: float) -> float:
    """Eq. (6): derived TDS in mg/L (display only)."""
    return TDS_KE * ec_25


def ph_from_voltage(v: float, m: float, c: float) -> float:
    """Two-point linear pH: pH = m V + c."""
    return m * v + c


def turbidity_index(v: float, v_clear: float) -> float:
    """Eq. (7): relative turbidity index in percent (NaN if v_clear <= 0)."""
    if v_clear is None or not v_clear > 0:
        return math.nan
    return 100.0 * (v_clear - v) / v_clear
