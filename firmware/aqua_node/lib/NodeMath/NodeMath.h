// NodeMath: sensor conversions used by the node firmware.
// Plain C++ with no Arduino dependency, so it is unit-tested on a PC
// (tests/firmware/test_node.cpp) and compiled unchanged for the ESP32.
//
// Every formula here is from the project report (18 Oct 2026), section V-G:
//   (4) V25  = V / (1 + 0.02 (T - 25))
//   (5) EC25 = g (133.42 V25^3 - 255.86 V25^2 + 857.39 V25)   [uS/cm]
//   (7) TI   = 100 (Vclear - V) / Vclear                      [%]
// pH uses a two-point linear fit pH = m V + c (section V-H: 6.86 and 4.01
// buffers). m, c, g and Vclear come from calibration (aqua/calibration.py)
// and are stored in NVS; the firmware has no built-in defaults for them.
#pragma once

#include <stddef.h>

namespace nodemath {

// Sorts v in place, drops the lowest and highest quarter and returns the mean
// of the middle half (report V-F: "throws away the extremes and averages the
// middle half"). Returns NAN when n == 0.
float middleHalfMean(float* v, size_t n);

// DS18B20 returns -127 C when disconnected and exactly 85.0 C on a power-on
// reset (report Table VIII). Either value is a fault, never a reading.
bool tempIsFault(float t_c);

// Eq. (4): temperature-compensated voltage at 25 C.
float v25(float v, float t_c);

// Eq. (5): EC at 25 C in uS/cm, from the raw board voltage and temperature.
float ec25(float v, float t_c, float gain);

// Two-point linear pH.
float phFromVoltage(float v, float m, float c);

// Eq. (7): relative turbidity index in percent. NAN if vclear <= 0.
float turbidityIndex(float v, float vclear);

}  // namespace nodemath
