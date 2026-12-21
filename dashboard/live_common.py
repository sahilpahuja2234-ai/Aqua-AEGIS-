"""Queries and display rules for Member 4's live pages (prompt 4D).

Pages: 7_Live_Monitoring.py, 8_Sensor_Node.py and 9_TV_View.py. They read
only from PostgreSQL through this module. Member 3's shared query and label
helper (prompt 3D) covers the laboratory pages; this file holds only the
sensor-side queries, so the two do not clash. Merge them later if the team
prefers one file.

Tables and columns are Member 1's db/schema.sql (report 7.2). The queries
rename a few columns for the pages (ts_device AS ts, ts_server AS
received_at, fw_version AS fw) and turn quality_flags into two booleans:
fault_flag (any FAULT_* flag) and range_flag (any RANGE_* flag).

Check a database against what these pages need:
    python -m dashboard.live_common --check-schema
"""

from __future__ import annotations

import argparse
import html
import math
import os
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from aqua import sensor_math as sm  # noqa: E402
from aqua.config import SIM_FW_PREFIX  # noqa: E402
from aqua.hw_targets import H_TESTS as _H_TESTS  # noqa: E402

# ---------------------------------------------------------------------------
# Display rules
# ---------------------------------------------------------------------------
DEFAULT_DEVICE = "node-01"
DISPLAY_TZ = ZoneInfo("Asia/Kolkata")
# Report V-F and Table XI: offline after 5 min without a reading.
STALE_AFTER = timedelta(minutes=5)
REFRESH_SECONDS = 15            # report V-K: live page refreshes every 10-15 s
SCREENING_LINE = "Screening only, not a drinking-water safety certificate"
# IS 10500:2012 acceptable pH range, as quoted in report section II-B.
PH_RANGE = (6.5, 8.5)
# Turbidity is a change indicator (report V-G): the latest 15 min are
# compared with the median of the previous 24 h. Display setting, not a
# water-quality limit. TODO(Member 4): set it from the H3 bench data (a
# value comfortably above the per-level CV you measure).
TURB_CHANGE_BAND_PCT = 5.0
RECENT_WINDOW = timedelta(minutes=15)
BASELINE_WINDOW = timedelta(hours=24)

# The five labels from the shared contract.
MEASURED_LAB = "Measured (lab)"
MEASURED_SENSOR = "Measured (sensor)"
DERIVED = "Derived"
PREDICTED = "Predicted"
ASSOCIATION = "Association"
# Rows from sim/simulate.py (fw_version "sim-...") are never "Measured (sensor)".
SYNTHETIC = "Synthetic (simulator)"

# H1-H8 descriptions and targets (report Table X, shortened in the sprint
# plan) live in aqua/hw_targets.py so the page and aqua/hwtests.py agree.
H_TESTS = _H_TESTS

# Columns each page reads from db/schema.sql.
REQUIRED_COLUMNS = {
    "device": ["device_id", "name", "location_desc", "water_source_type",
               "station_id", "lat", "lon", "installed_at"],
    "device_maintenance": ["device_id", "ts_start", "ts_end", "note"],
    "sensor_reading": ["reading_id", "device_id", "ts_device", "ts_server",
                       "temp_c", "ph", "ec_us_cm_25c", "turbidity_ntu", "v_ph",
                       "v_tds", "v_turb", "rssi", "uptime_s", "fw_version",
                       "quality_flags"],
    "sensor_event": ["event_id", "device_id", "ts_start", "ts_end", "kind",
                     "parameter", "score", "method", "details"],
    "device_calibration": ["cal_id", "device_id", "parameter", "points_json",
                           "coeffs_json", "performed_at", "performed_by",
                           "validation_mae", "valid_until"],
    "live_prediction": ["reading_id", "run_id", "pred_class", "pred_proba",
                        "ood_flag", "shap_json"],
    "test_event_log": ["test_id", "device_id", "ts_start", "ts_end", "kind",
                       "note"],
    "device_spatial_features": ["device_id"],
}
# Member 4's proposed table (docs/member4/hardware_test_table.sql). The pages
# work without it; --check-schema only reports whether it exists.
OPTIONAL_COLUMNS = {
    "hardware_test": ["device_id", "test_code", "run_at", "description",
                      "target", "measured", "n", "passed", "metrics", "notes"],
}
# Calibration parameter names used in device_calibration.parameter
# (aqua/config.py CALIBRATION_NAMES), in display order.
CAL_PARAMETERS = ("temp", "ph", "ec", "turbidity")
# Local log of every calibration run, accepted or not, and of drift checks
# (written by aqua/calibration.py; data/ is never committed).
CAL_LOG_DIR = ROOT / "data" / "calibration_log"


# ---------------------------------------------------------------------------
# Database access
# ---------------------------------------------------------------------------
class NoDatabase(RuntimeError):
    pass


def _url() -> str:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")          # same .env as the workers; never overrides
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise NoDatabase("DATABASE_URL is not set (copy .env.example to .env)")
    return url


def query(sql: str, params: tuple | dict = ()) -> pd.DataFrame:
    import psycopg

    with psycopg.connect(_url()) as conn:
        cur = conn.execute(sql, params)
        cols = [d.name for d in cur.description] if cur.description else []
        return pd.DataFrame(cur.fetchall(), columns=cols)


def execute(sql: str, params: tuple | dict = ()) -> None:
    import psycopg

    with psycopg.connect(_url()) as conn:
        conn.execute(sql, params)
        conn.commit()


def table_exists(name: str) -> bool:
    df = query("SELECT to_regclass(%s) IS NOT NULL AS ok", (name,))
    return bool(df.iloc[0]["ok"])


def _columns(table: str) -> set[str]:
    """Columns of `table` as the current search_path resolves it."""
    df = query("SELECT attname FROM pg_attribute WHERE attrelid = to_regclass(%s) "
               "AND attnum > 0 AND NOT attisdropped", (table,))
    return set(df["attname"])


def check_schema(required: dict[str, list[str]] = REQUIRED_COLUMNS) -> list[str]:
    """Problems between `required` and the database."""
    problems = []
    for table, cols in required.items():
        if not table_exists(table):
            problems.append(f"missing table {table}")
            continue
        have = _columns(table)
        problems += [f"missing column {table}.{c}" for c in cols if c not in have]
    return problems


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def devices() -> pd.DataFrame:
    return query("SELECT device_id, name, location_desc, water_source_type, "
                 "station_id, lat, lon, installed_at FROM device ORDER BY device_id")


def maintenance_on(device_id: str) -> bool:
    """True while device_maintenance has an open window (ts_end NULL)."""
    if not table_exists("device_maintenance"):
        return False
    df = query("SELECT 1 FROM device_maintenance WHERE device_id = %s "
               "AND ts_end IS NULL", (device_id,))
    return not df.empty


def set_maintenance(device_id: str, on: bool, note: str | None = None) -> None:
    """The interface written in db/schema.sql. Safe to repeat either way."""
    if on:
        execute("INSERT INTO device_maintenance (device_id, note) "
                "SELECT %s, %s WHERE NOT EXISTS (SELECT 1 FROM device_maintenance "
                "WHERE device_id = %s AND ts_end IS NULL)",
                (device_id, note, device_id))
    else:
        execute("UPDATE device_maintenance SET ts_end = now() "
                "WHERE device_id = %s AND ts_end IS NULL", (device_id,))


# sensor_reading columns under the names the pages use.
_READING = ("reading_id, device_id, ts_device AS ts, ts_server AS received_at, "
            "temp_c, ph, ec_us_cm_25c, turbidity_ntu, v_ph, v_tds, v_turb, rssi, "
            "uptime_s, fw_version AS fw, quality_flags, "
            "EXISTS (SELECT 1 FROM unnest(quality_flags) f WHERE f LIKE 'FAULT%%') "
            "AS fault_flag, "
            "EXISTS (SELECT 1 FROM unnest(quality_flags) f WHERE f LIKE 'RANGE%%') "
            "AS range_flag")


def latest_reading(device_id: str) -> dict | None:
    df = query(f"SELECT {_READING} FROM sensor_reading WHERE device_id = %s "
               "ORDER BY ts_device DESC LIMIT 1", (device_id,))
    return None if df.empty else df.iloc[0].to_dict()


def readings(device_id: str, since: datetime) -> pd.DataFrame:
    return query(f"SELECT {_READING} FROM sensor_reading WHERE device_id = %s "
                 "AND ts_device >= %s ORDER BY ts_device", (device_id, since))


def is_synthetic(fw) -> bool:
    return isinstance(fw, str) and fw.startswith(SIM_FW_PREFIX)


def events(device_id: str, since: datetime) -> pd.DataFrame:
    """sensor_event rows (written by workers/monitor.py and workers/inference.py)."""
    df = query("SELECT event_id, ts_start AS start_ts, ts_end AS end_ts, kind, "
               "parameter, score, method, details, "
               "coalesce(details->>'suppressed', '') = 'true' AS suppressed "
               "FROM sensor_event WHERE device_id = %s AND "
               "coalesce(ts_end, ts_start) >= %s ORDER BY ts_start DESC",
               (device_id, since))
    if df.empty:
        return pd.DataFrame(columns=list(df.columns) or [
            "event_id", "start_ts", "end_ts", "kind", "parameter", "score",
            "method", "details", "suppressed"])
    return df


def calibrations(device_id: str) -> pd.DataFrame:
    """Accepted calibrations, newest first (aqua/calibration.py saves only those)."""
    return query("SELECT cal_id, parameter, performed_at, performed_by, "
                 "points_json, coeffs_json, validation_mae, valid_until "
                 "FROM device_calibration WHERE device_id = %s "
                 "ORDER BY performed_at DESC, cal_id DESC", (device_id,))


def latest_v_clear(device_id: str) -> float | None:
    df = query("SELECT (coeffs_json->>'v_clear')::float AS v FROM "
               "device_calibration WHERE device_id = %s AND parameter = "
               "'turbidity' ORDER BY performed_at DESC, cal_id DESC LIMIT 1",
               (device_id,))
    if df.empty or df.iloc[0]["v"] is None or pd.isna(df.iloc[0]["v"]):
        return None
    return float(df.iloc[0]["v"])


def latest_prediction(device_id: str) -> dict | None:
    """Newest live_prediction; window_end is the time of the reading it is stored on."""
    df = query("SELECT p.reading_id, p.run_id, p.pred_class, p.pred_proba, "
               "p.ood_flag, p.shap_json, r.ts_device AS window_end, "
               "r.fw_version AS fw FROM live_prediction p "
               "JOIN sensor_reading r USING (reading_id) WHERE r.device_id = %s "
               "ORDER BY r.ts_device DESC LIMIT 1", (device_id,))
    return None if df.empty else df.iloc[0].to_dict()


def calibration_log(device_id: str, kind: str | None = None) -> list[dict]:
    """Entries of the local calibration log (data/calibration_log/*.json)."""
    import json

    out = []
    if not CAL_LOG_DIR.is_dir():
        return out
    for f in sorted(CAL_LOG_DIR.glob("*.json"), reverse=True):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if d.get("device_id") == device_id and (kind is None or d.get("kind") == kind):
            out.append(d)
    return out


# ---------------------------------------------------------------------------
# Derived display values
# ---------------------------------------------------------------------------
def age_of(ts, now: datetime) -> timedelta | None:
    if ts is None or (isinstance(ts, float) and math.isnan(ts)) or pd.isna(ts):
        return None
    ts = pd.Timestamp(ts).to_pydatetime()
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return now - ts


def fmt_age(age: timedelta | None) -> str:
    if age is None:
        return "no reading yet"
    s = max(0, int(age.total_seconds()))
    if s < 90:
        return f"{s} s ago"
    if s < 90 * 60:
        return f"{s // 60} min ago"
    if s < 48 * 3600:
        return f"{s // 3600} h {s % 3600 // 60} min ago"
    return f"{s // 86400} days ago"


def fmt_local(ts) -> str:
    if ts is None or pd.isna(ts):
        return "-"
    return pd.Timestamp(ts).tz_convert(DISPLAY_TZ).strftime("%d %b %H:%M")


def is_stale(latest: dict | None, now: datetime) -> bool:
    age = age_of(latest["ts"], now) if latest else None
    return age is None or age > STALE_AFTER


def _num(v) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


def turbidity_change(recent: pd.DataFrame, now: datetime,
                     v_clear: float | None) -> dict:
    """Turbidity as a change indicator (report V-G), never as NTU.

    Compares the median probe voltage of the last 15 min with the median of
    the 24 h before that. The output voltage falls as turbidity rises, so a
    positive change means cloudier water.
    """
    out = {"index": None, "change_pct": None, "direction": "no data"}
    if recent is None or recent.empty or "v_turb" not in recent:
        return out
    df = recent[~recent["fault_flag"].astype(bool)].dropna(subset=["v_turb"])
    ts = pd.to_datetime(df["ts"], utc=True)
    now_ts = pd.Timestamp(now)
    last = df[ts >= now_ts - RECENT_WINDOW]["v_turb"].astype(float)
    base = df[(ts < now_ts - RECENT_WINDOW)
              & (ts >= now_ts - RECENT_WINDOW - BASELINE_WINDOW)]["v_turb"].astype(float)
    if last.empty:
        return out
    v_now = float(last.median())
    if v_clear:
        out["index"] = sm.turbidity_index(v_now, v_clear)
    if base.empty or float(base.median()) <= 0:
        out["direction"] = "baseline building"
        return out
    v_base = float(base.median())
    change = 100.0 * (v_base - v_now) / v_base
    out["change_pct"] = change
    if change > TURB_CHANGE_BAND_PCT:
        out["direction"] = "Rising (cloudier)"
    elif change < -TURB_CHANGE_BAND_PCT:
        out["direction"] = "Falling (clearer)"
    else:
        out["direction"] = "Steady"
    return out


@dataclass
class Tile:
    key: str
    title: str
    value: str
    unit: str
    status: str
    kind: str      # within | outside | info | grey
    label: str


def build_tiles(latest: dict | None, recent: pd.DataFrame, now: datetime,
                v_clear: float | None, maintenance: bool = False) -> tuple[list[Tile], str | None]:
    """Four tiles plus a reason when the whole display must be grey.

    The display goes grey when there is no reading for 5 minutes, when the
    latest reading carries a fault flag, or in maintenance mode. No tile
    ever says the water is fine to drink and no ML class appears here.
    """
    grey_reason = None
    if latest is None:
        grey_reason = "No reading received yet"
    elif is_stale(latest, now):
        grey_reason = "No current data: last reading " + fmt_age(age_of(latest["ts"], now))
    elif bool(latest.get("fault_flag")):
        grey_reason = "Sensor fault flag on the latest reading"
    elif maintenance:
        grey_reason = "Maintenance in progress: probes may be out of the water"

    lat = latest or {}
    sensor_label = SYNTHETIC if is_synthetic(lat.get("fw")) else MEASURED_SENSOR
    t = _num(lat.get("temp_c"))
    ph = _num(lat.get("ph"))
    ec = _num(lat.get("ec_us_cm_25c"))
    turb = turbidity_change(recent, now, v_clear)

    def grey_or(kind):
        return "grey" if grey_reason else kind

    tiles = []
    tiles.append(Tile("temp", "Temperature", "-" if t is None else f"{t:.1f}",
                      "°C", "Reading only (no limit applies)",
                      grey_or("info" if t is not None else "grey"), sensor_label))
    if ph is None:
        ph_status, ph_kind = "No value (pH not calibrated or faulty)", "grey"
    elif PH_RANGE[0] <= ph <= PH_RANGE[1]:
        ph_status, ph_kind = f"Within IS 10500 range {PH_RANGE[0]}–{PH_RANGE[1]}", "within"
    else:
        ph_status, ph_kind = f"Outside IS 10500 range {PH_RANGE[0]}–{PH_RANGE[1]}", "outside"
    tiles.append(Tile("ph", "pH", "-" if ph is None else f"{ph:.2f}", "",
                      ph_status, grey_or(ph_kind), sensor_label))
    tiles.append(Tile("ec", "Conductivity",
                      "-" if ec is None else f"{ec:.0f}", "µS/cm",
                      "At 25 °C. Reading only (IS 10500 sets no EC limit)"
                      if ec is not None else "No value (EC not calibrated or faulty)",
                      grey_or("info" if ec is not None else "grey"), sensor_label))
    if turb["change_pct"] is None:
        turb_status = f"Change vs last 24 h: {turb['direction']}"
    else:
        turb_status = (f"Change vs last 24 h: {turb['direction']} "
                       f"({turb['change_pct']:+.1f}%)")
    turb_value = "-" if turb["index"] is None else f"{turb['index']:.0f}"
    turb_kind = "info"
    if turb["direction"].startswith("Rising"):
        turb_kind = "outside"
    if turb["direction"] in ("no data",):
        turb_kind = "grey"
    tiles.append(Tile("turb", "Turbidity index", turb_value,
                      "%" if turb["index"] is not None else "",
                      turb_status + ". Relative index, not NTU",
                      grey_or(turb_kind),
                      f"{DERIVED} from {SYNTHETIC}" if sensor_label == SYNTHETIC
                      else DERIVED))
    return tiles, grey_reason


def tiles_html(tiles: list[Tile], css_class: str) -> str:
    cells = []
    for t in tiles:
        unit = f'<span class="unit">{html.escape(t.unit)}</span>' if t.unit else ""
        cells.append(
            f'<div class="tile {t.kind}">'
            f'<div class="title">{html.escape(t.title)}</div>'
            f'<div class="value">{html.escape(t.value)}{unit}</div>'
            f'<div class="status">{html.escape(t.status)}</div>'
            f'<div class="label">{html.escape(t.label)}</div>'
            f"</div>")
    return f'<div class="{css_class}">' + "".join(cells) + "</div>"


def calibration_state(cal: pd.DataFrame, now: datetime) -> dict[str, str]:
    """Newest calibration per parameter as one short phrase."""
    out = {}
    for name in CAL_PARAMETERS:
        rows = cal[cal["parameter"] == name] if not cal.empty else cal
        if rows.empty:
            out[name] = "not calibrated"
            continue
        r = rows.iloc[0]
        until = r["valid_until"]
        if until is not None and not pd.isna(until) \
                and pd.Timestamp(until) < pd.Timestamp(now):
            out[name] = f"EXPIRED {fmt_local(until)}"
        elif until is not None and not pd.isna(until):
            out[name] = f"valid to {fmt_local(until)}"
        else:
            out[name] = f"done {fmt_local(r['performed_at'])}"
    return out


def completeness(df: pd.DataFrame, start: datetime, end: datetime) -> pd.DataFrame:
    """Readings per local day against 1,440 expected (one per minute)."""
    if df.empty:
        return pd.DataFrame(columns=["day", "readings", "expected", "percent"])
    ts = pd.to_datetime(df["ts"], utc=True).dt.tz_convert(DISPLAY_TZ)
    minutes = ts.dt.floor("min").drop_duplicates()
    per_day = minutes.dt.date.value_counts().sort_index()
    rows = []
    for day, count in per_day.items():
        d0 = pd.Timestamp(day, tz=DISPLAY_TZ)
        d1 = d0 + pd.Timedelta(days=1)
        lo = max(d0, pd.Timestamp(start).tz_convert(DISPLAY_TZ))
        hi = min(d1, pd.Timestamp(end).tz_convert(DISPLAY_TZ))
        expected = max(1, int((hi - lo).total_seconds() // 60))
        rows.append({"day": str(day), "readings": int(count),
                     "expected": expected,
                     "percent": round(100.0 * min(count, expected) / expected, 1)})
    return pd.DataFrame(rows)


def gaps(df: pd.DataFrame, end: datetime, min_gap: timedelta = STALE_AFTER) -> pd.DataFrame:
    """Gaps longer than min_gap between readings (and up to `end`)."""
    if df.empty:
        return pd.DataFrame(columns=["from", "to", "minutes"])
    ts = pd.to_datetime(df["ts"], utc=True).sort_values().reset_index(drop=True)
    edges = list(ts) + [pd.Timestamp(end)]
    rows = []
    for a, b in zip(edges, edges[1:]):
        if b - a > min_gap:
            rows.append({"from": fmt_local(a), "to": fmt_local(b),
                         "minutes": round((b - a).total_seconds() / 60, 1)})
    return pd.DataFrame(rows)


LIVE_CSS = """
<style>
.tiles {display:grid; grid-template-columns:repeat(4,1fr); gap:0.8rem;
  margin-bottom:0.6rem;}
.strip {display:grid; grid-template-columns:1fr 1.6fr 1fr 1fr 1fr; gap:0.8rem;
  margin:0.4rem 0 0.8rem 0;}
.strip .cell {border-left:3px solid #c9d6df; padding:0.2rem 0.7rem;}
.strip .k {font-size:0.85rem; color:#555;}
.strip .v {font-size:1.6rem; font-weight:700; line-height:1.3;}
.strip .n {font-size:0.85rem; color:#333;}
.tiles .tile {border-radius:10px; padding:0.8rem 1rem; color:#10202b;
  border:2px solid #c9d6df; background:#f4f8fb;}
.tiles .tile.within {border-color:#2a6f97; background:#e8f1f8;}
.tiles .tile.outside {border-color:#b5651d; background:#fbefe2;}
.tiles .tile.info {border-color:#7a8c99;}
.tiles .tile.grey {border-color:#9aa0a6; background:#e3e3e3; color:#6b6b6b;}
.tiles .title {font-size:0.95rem; font-weight:600;}
.tiles .value {font-size:2.2rem; font-weight:700; line-height:1.2;}
.tiles .unit {font-size:1rem; margin-left:0.3rem; font-weight:500;}
.tiles .status {font-size:0.85rem;}
.tiles .label {font-size:0.75rem; color:#555; margin-top:0.3rem;}
.banner {padding:0.6rem 1rem; border-radius:8px; margin:0.4rem 0;
  font-weight:600;}
.banner.grey {background:#e3e3e3; color:#444; border:2px solid #9aa0a6;}
.banner.warn {background:#fbefe2; color:#7a3e00; border:2px solid #b5651d;}
</style>
"""


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m dashboard.live_common")
    p.add_argument("--check-schema", action="store_true",
                   help="compare the database with the columns the pages need")
    args = p.parse_args(argv)
    if args.check_schema:
        problems = check_schema()
        optional = check_schema(OPTIONAL_COLUMNS)
        if optional:
            print("Optional (Member 4's proposal, pages work without it): "
                  + "; ".join(optional))
        if problems:
            print("Schema does not match what Member 4's pages need:")
            for x in problems:
                print(f"  - {x}")
            print("Fix in db/schema.sql (Member 1) or change REQUIRED_COLUMNS "
                  "and the queries here.")
            return 1
        print("Schema OK: every table and column the live pages need exists.")
        return 0
    p.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
