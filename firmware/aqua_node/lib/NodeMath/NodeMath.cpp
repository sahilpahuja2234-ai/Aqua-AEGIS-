#include "NodeMath.h"

#include <math.h>

namespace nodemath {

static void insertionSort(float* v, size_t n) {
  // n is 30 per channel: insertion sort is small, simple and allocation-free.
  for (size_t i = 1; i < n; ++i) {
    float key = v[i];
    size_t j = i;
    while (j > 0 && v[j - 1] > key) {
      v[j] = v[j - 1];
      --j;
    }
    v[j] = key;
  }
}

float middleHalfMean(float* v, size_t n) {
  if (n == 0) return NAN;
  insertionSort(v, n);
  size_t lo = n / 4;
  size_t hi = n - n / 4;  // exclusive
  if (hi <= lo) {          // n < 2: nothing to trim
    lo = 0;
    hi = n;
  }
  double sum = 0.0;
  for (size_t i = lo; i < hi; ++i) sum += v[i];
  return (float)(sum / (double)(hi - lo));
}

bool tempIsFault(float t_c) {
  return isnan(t_c) || t_c <= -127.0f || t_c == 85.0f;
}

float v25(float v, float t_c) { return v / (1.0f + 0.02f * (t_c - 25.0f)); }

float ec25(float v, float t_c, float gain) {
  const float x = v25(v, t_c);
  return gain * (133.42f * x * x * x - 255.86f * x * x + 857.39f * x);
}

float phFromVoltage(float v, float m, float c) { return m * v + c; }

float turbidityIndex(float v, float vclear) {
  if (!(vclear > 0.0f)) return NAN;
  return 100.0f * (vclear - v) / vclear;
}

}  // namespace nodemath
