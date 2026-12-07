"""Shared settings, including the one place that maps payload names to column names.

Owner: Member 1 (data/DB)
Every number below comes from report section 7.3 or Appendix B unless a comment says
otherwise. Secrets are read from the environment when needed, never at import time.
"""
import os

DEVICE_ID = "node-01"            # the report's example payload writes "node01": that fails auth

# ---- the ONLY mapping from payload (JSON) names to sensor_reading column names ----
PAYLOAD_TO_COLUMN = {
    "device_id": "device_id",
    "ts": "ts_device",           # epoch seconds in, timestamptz stored
    "temp_c": "temp_c",
    "ph": "ph",
    "ec_us_cm": "ec_us_cm_25c",  # the node already compensates to 25 C
    "turb_ntu": "turbidity_ntu",
    "v_ph": "v_ph",
    "v_tds": "v_tds",
    "v_turb": "v_turb",
    "rssi": "rssi",
    "uptime_s": "uptime_s",
    "fw": "fw_version",
}

# ---- report 7.3: plausible range -> RANGE_<tag>; missing -> NO_CAL_<tag> ----
# payload field: (low, high, flag tag)
RANGES = {
    "temp_c": (0.0, 50.0, "TEMP"),
    "ph": (3.0, 11.0, "PH"),
    "ec_us_cm": (0.0, 2000.0, "EC"),
    "turb_ntu": (0.0, 1000.0, "TURB"),
}
# A missing value is NO_CAL_<tag>, except where listed here. Appendix B flags a missing
# temperature as FAULT_TEMP (temperature needs no calibration), while 7.3 says NO_CAL_*.
MISSING_FLAG = {"temp_c": "FAULT_TEMP"}

# ---- report 7.3: sensor fault ----
TEMP_FAULT_VALUES = (-127.0, 85.0)        # disconnected probe, DS18B20 power-on value
VOLTAGE_CHANNELS = {"v_ph": "PH", "v_tds": "EC", "v_turb": "TURB"}   # v_tds feeds EC
FAULT_MARGIN_V = 0.020                    # "within 20 mV of 0 V or of full scale"
# TODO(question for the team): Appendix B uses the 3.3 V supply rail as full scale, but the
# ADS1115 is set to +/-4.096 V (section 4.1). Confirm which one the firmware flag uses.
FULL_SCALE_V = 3.3

# ---- report 7.3: timestamp window ----
MAX_FUTURE_MINUTES = 5
MAX_AGE_DAYS = 7

# ---- storage type limits (not physical limits) ----
SMALLINT = (-32768, 32767)
INTEGER = (-2147483648, 2147483647)

# ---- simulator marker, so synthetic rows are never mistaken for node data ----
SIM_FW_PREFIX = "sim"


def database_url():
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    return url


def device_keys():
    """{device_id: api key}. One key per device. An empty key is refused, never accepted."""
    key = os.environ.get("NODE01_KEY", "")
    if not key:
        raise RuntimeError("NODE01_KEY is not set or empty (see .env.example)")
    return {DEVICE_ID: key}
