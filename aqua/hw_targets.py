"""Hardware tests H1-H8: descriptions and acceptance targets.

From report Table X, shortened as agreed in the sprint plan (H6 over 3
days instead of 7; H8 not run because the DO probe is cut). Shared by the
Sensor Node page and aqua/hwtests.py so both show the same targets.
"""

# Report Table X, shortened as agreed in the sprint plan.
H_TESTS = [
    ("H1", "pH accuracy: independent buffer plus three real samples vs a lab pH meter",
     "MAE <= 0.2 pH"),
    ("H2", "EC accuracy: 84 uS/cm standard, two dilutions of 1,413 uS/cm and "
     "tap water vs a lab meter, plus real samples",
     "Within 10% of reading; bias and MAE reported"),
    ("H3", "Turbidity response: clear water to a strong soil suspension, 10 repeats per level",
     "Monotonic; CV <= 5% per level; NTU error only if calibrated"),
    ("H4", "Temperature: ice, about 25 C and about 40 C vs the reference",
     "Error <= 0.5 C"),
    ("H5", "Stability and interference: 72 h tap-water soak; pH with conductivity board on and off",
     "Drift per day <= 0.1 pH, 5% EC; pH shift from board <= 0.05"),
    ("H6", "Completeness: 3 days online (shortened from 7 days)",
     ">= 95% of 1,440 readings per day; every gap listed with its cause"),
    ("H7", "Latency: measurement to dashboard", "Median <= 30 s"),
    ("H8", "DO accuracy", "Not run: DO probe cut from the sprint scope"),
]
TARGET = {code: target for code, _, target in H_TESTS}
DESCRIPTION = {code: desc for code, desc, _ in H_TESTS}
