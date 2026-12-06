"""Column maps, unit conversions, validation rules and the issue log used by etl.load.

Owner: Member 1 (data/DB)
Every conversion and every limit the loader applies is written here, once.
"""
import csv
import math
from collections import Counter

# The nine measured columns of table `sample`.
PARAMS = ("temp_c", "ph", "ec_us_cm", "do_mg_l", "bod_mg_l", "nitrate_mg_l",
          "fecal_coliform", "tds_mg_l", "turbidity_ntu")

# sample column -> (source column, source unit, factor). None = the source has no such column.
CPCB_PARAMS = {
    "temp_c": None,                                   # no temperature column in the event files
    "ph": ("ph", "pH", 1.0),
    "ec_us_cm": ("ec_uScm", "uS/cm", 1.0),            # TODO: referenced to 25 C?
    "do_mg_l": ("do_mgL", "mg/L", 1.0),
    "bod_mg_l": ("bod_mgL", "mg/L", 1.0),
    "nitrate_mg_l": ("nitrate_n_mgL", "mg/L as N", 1.0),  # stored AS N, see docs/data_cards.md
    "fecal_coliform": ("fecal_coliform_mpn", "MPN (per 100 mL assumed)", 1.0),
    "tds_mg_l": ("tds_mgL", "mg/L", 1.0),
    "turbidity_ntu": ("turbidity_ntu", "NTU", 1.0),
}

# Hard limits: a value outside them is blanked and logged, never corrected.
# (low, high); None = no limit. TODO: team to approve upper limits after reading the
# min/median/max table in the load report.
RANGES = {
    "temp_c": (0.0, 50.0),       # report section 7.3 plausible range
    "ph": (0.0, 14.0),           # pH scale
    "ec_us_cm": (0.0, None),     # the rest: a negative amount is impossible
    "do_mg_l": (0.0, None),
    "bod_mg_l": (0.0, None),
    "nitrate_mg_l": (0.0, None),
    "fecal_coliform": (0.0, None),
    "tds_mg_l": (0.0, None),
    "turbidity_ntu": (0.0, None),
    "rain_7d": (0.0, None),
    "rain_30d": (0.0, None),
    "rain_90d": (0.0, None),
}

# sample_context column -> (source column, completeness flag column). Unit assumed mm.
RAIN = {
    "rain_7d": ("rainfall_7d", "complete_7d"),
    "rain_30d": ("rainfall_30d", "complete_30d"),
    "rain_90d": ("rainfall_90d", "complete_90d"),
}

# Source columns counted by the file's own n_numeric_params field.
CPCB_NUMERIC_COLUMNS = (
    "ec_uScm", "turbidity_ntu", "tds_mgL", "ph", "do_mgL", "bod_mgL", "ammonia_n_mgL",
    "nitrate_n_mgL", "chloride_mgL", "alkalinity_caco3_mgL", "total_hardness_caco3_mgL",
    "hardness_ca_caco3_mgL", "hardness_mg_caco3_mgL", "sar", "fecal_coliform_mpn",
    "total_coliform_mpn", "arsenic_mgL", "cadmium_mgL", "chromium_mgL", "lead_mgL",
    "mercury_mgL", "nickel_mgL", "iron_mgL", "manganese_mgL", "zinc_mgL")


class IssueLog:
    """Every rejected row, blanked value and warning, so nothing disappears silently."""

    FIELDS = ("file", "row", "key", "rule", "column", "raw_value", "action")

    def __init__(self):
        self.entries = []

    def add(self, file, row, key, rule, action, column="", raw=""):
        assert action in ("row_rejected", "value_blanked", "warning", "not_loaded")
        self.entries.append((file, row, key, rule, column, raw, action))

    def counts(self):
        return Counter((e[0], e[3], e[6]) for e in self.entries)

    def write_csv(self, path):
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(self.FIELDS)
            w.writerows(self.entries)


def to_float(text):
    """'' -> (None, True). A finite number -> (x, True). Anything else -> (None, False)."""
    text = (text or "").strip()
    if not text:
        return None, True
    try:
        value = float(text)
    except ValueError:
        return None, False
    return (value, True) if math.isfinite(value) else (None, False)


def clean_value(raw, column, factor, log, file, row, key):
    """Parse, convert and range-check one value. Missing stays missing."""
    value, ok = to_float(raw)
    if not ok:
        log.add(file, row, key, "NOT_NUMERIC", "value_blanked", column, raw)
        return None
    if value is None:
        return None
    value *= factor
    low, high = RANGES[column]
    if (low is not None and value < low) or (high is not None and value > high):
        log.add(file, row, key, f"RANGE_{column.upper()}", "value_blanked", column, raw)
        return None
    return value
