"""Monitor worker: history-based flags, offline detection and anomaly events (report 7, 9.6).

Owner: Member 1 (flags, offline). Anomaly settings and evaluation (E7): agree with Member 2.
Run:   python -m workers.monitor            every minute until Ctrl-C   (needs DATABASE_URL)
       python -m workers.monitor --once     one pass
       python -m workers.monitor --once --lookback-minutes 10080    catch up after downtime

Adds to sensor_reading.quality_flags: STUCK_<tag>, RATE_<tag>, CAL_EXPIRED.
Writes sensor_event as (kind, method):
  (flatline, rule)  (step, rule) = rate jump  (range, rule)  (offline, rule)
  (spike, mad_zscore)  (spike, isolation_forest)
details->>'suppressed' = 'true' means maintenance mode: show it, but raise NO alert.

Safe to re-run: flags are only added once, and an event found again is merged, not repeated.
Events are screening signals ("something changed"), never a water-quality or safety verdict.
"""
import argparse
import sys
import time
from datetime import datetime, timedelta, timezone

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from aqua import config
from workers import anomaly, isoforest
from dotenv import load_dotenv
load_dotenv()
HISTORY = timedelta(minutes=90)       # enough for the 60 min baseline and a 30-reading run
MERGE = timedelta(minutes=config.EVENT_MERGE_MIN)
COLUMNS = list(config.MONITOR_PARAMETERS)
_SELECT = (f"SELECT reading_id, ts_device, fw_version, quality_flags, {', '.join(COLUMNS)} "
           "FROM sensor_reading WHERE device_id = %s ")


def maintenance_check(con, device_id):
    """f(time) -> was the device in maintenance then? Without the table: never."""
    windows = []
    if con.execute("SELECT to_regclass('device_maintenance') AS t").fetchone()["t"]:
        windows = con.execute("SELECT ts_start, ts_end FROM device_maintenance "
                              "WHERE device_id = %s", (device_id,)).fetchall()
    return lambda ts: any(w["ts_start"] <= ts and (w["ts_end"] is None or ts <= w["ts_end"])
                          for w in windows)


def save_event(con, device_id, kind, parameter, method, start, end, score, suppressed, details):
    """Insert, or merge with events of the same kind/parameter/method within 10 minutes.

    Methods stay separate so E7 can compare rule, z-score and Isolation Forest. Suppressed and
    alerting events never merge, so maintenance cannot hide a problem that outlasts it.
    """
    near = con.execute(
        "SELECT event_id, ts_start, ts_end, score, details FROM sensor_event "
        "WHERE device_id = %s AND kind = %s AND parameter IS NOT DISTINCT FROM %s "
        "AND method = %s AND (details->>'suppressed')::boolean = %s "
        "AND ts_start <= %s AND ts_end >= %s ORDER BY ts_start, event_id FOR UPDATE",
        (device_id, kind, parameter, method, suppressed, end + MERGE, start - MERGE)).fetchall()
    details = {**details, "suppressed": suppressed,
               "detected_at": datetime.now(timezone.utc).isoformat()}   # for E7 latency
    if not near:
        con.execute(
            "INSERT INTO sensor_event (device_id, ts_start, ts_end, kind, parameter, score, "
            "method, details) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (device_id, start, end, kind, parameter, score, method, Jsonb(details)))
        return
    for old in reversed(near):                    # the earliest event's details win
        details.update(old["details"])
    scores = [s for s in [score] + [e["score"] for e in near] if s is not None]
    keep, extra = near[0]["event_id"], [e["event_id"] for e in near[1:]]
    con.execute(
        "UPDATE sensor_event SET ts_start = %s, ts_end = %s, score = %s, details = %s "
        "WHERE event_id = %s",
        (min([start] + [e["ts_start"] for e in near]), max([end] + [e["ts_end"] for e in near]),
         max(scores, default=None), Jsonb(details), keep))
    if extra:
        con.execute("DELETE FROM sensor_event WHERE event_id = ANY(%s)", (extra,))


def add_flags(con, new_flags):
    """new_flags: {reading_id: set of flags}. Only adds; never removes or repeats a flag."""
    for reading_id, flags in new_flags.items():
        for flag in sorted(flags):
            con.execute("UPDATE sensor_reading SET quality_flags = array_append(quality_flags, "
                        "%s::text) WHERE reading_id = %s AND NOT (%s::text = ANY(quality_flags))",
                        (flag, reading_id, flag))


def expired_calibrations(con, device_id, readings):
    """{reading_id: {"CAL_EXPIRED"}}. Only the newest calibration made before the reading counts."""
    cals = con.execute("SELECT parameter, performed_at, valid_until FROM device_calibration "
                       "WHERE device_id = %s ORDER BY performed_at, cal_id", (device_id,)).fetchall()
    found = {}
    for r in readings:
        for column in COLUMNS:
            name = config.CALIBRATION_NAMES[column]
            current = [c for c in cals
                       if c["parameter"] == name and c["performed_at"] <= r["ts_device"]]
            if current and r[column] is not None and current[-1]["valid_until"] is not None \
                    and r["ts_device"] > current[-1]["valid_until"]:
                found[r["reading_id"]] = {"CAL_EXPIRED"}
    return found


def check_readings(con, device_id, since, in_maintenance):
    """Flags and events for readings from the oldest one that arrived after `since`."""
    first = con.execute("SELECT min(ts_device) AS t FROM sensor_reading "
                        "WHERE device_id = %s AND ts_server >= %s",
                        (device_id, since)).fetchone()["t"]
    if first is None:
        return
    rows = con.execute(_SELECT + "AND ts_device >= %s ORDER BY ts_device",
                       (device_id, first - HISTORY)).fetchall()
    # Older rows are only history: their own baselines are cut off, so they raise nothing new.
    start_at = next(i for i, r in enumerate(rows) if r["ts_device"] >= first)
    flags = expired_calibrations(con, device_id, rows[start_at:])

    def event(kind, column, method, i, j, score, suppressed=None, **details):
        if suppressed is None:
            suppressed = in_maintenance(rows[j]["ts_device"])
        if (rows[j].get("fw_version") or "").startswith(config.SIM_FW_PREFIX):
            details["synthetic"] = True
        save_event(con, device_id, kind, column, method, rows[i]["ts_device"],
                   rows[j]["ts_device"], score, suppressed,
                   {**details, "detected_reading_ts": rows[j]["ts_device"].isoformat()})

    for column, tag in config.MONITOR_PARAMETERS.items():
        for run in anomaly.stuck_runs(rows, column):
            if run[-1] >= start_at:
                for i in run:
                    flags.setdefault(rows[i]["reading_id"], set()).add(f"STUCK_{tag}")
                event("flatline", column, "rule", run[0], run[-1], float(len(run)),
                      value=rows[run[0]][column])
        for i, change in anomaly.rate_jumps(rows, column, config.RATE_LIMITS[column]):
            if i >= start_at:
                flags.setdefault(rows[i]["reading_id"], set()).add(f"RATE_{tag}")
                # i-1 -> i: a jump that starts in maintenance is also suppressed
                suppressed = in_maintenance(rows[i - 1]["ts_device"]) or \
                    in_maintenance(rows[i]["ts_device"])
                event("step", column, "rule", i, i, abs(change), suppressed,
                      change=change, limit=config.RATE_LIMITS[column])
        for i in range(start_at, len(rows)):
            if f"RANGE_{tag}" in rows[i]["quality_flags"]:      # set by ingestion
                event("range", column, "rule", i, i, None, value=rows[i][column])
        for i, j, z, how in anomaly.zscore_flags(rows, column, config.Z_SCALE_FLOOR[column],
                                                 in_maintenance):
            if j >= start_at:
                event("spike", column, "mad_zscore", i, j, abs(z), z_signed=z, spread=how)
    add_flags(con, flags)

    if config.ISOFOREST_ENABLED:
        try:                      # an optional layer must never stop flags or offline detection
            check_isoforest(con, device_id, rows, first, in_maintenance)
        except (RuntimeError, ImportError, ValueError) as e:
            print(f"warning: Isolation Forest skipped: {e}", flush=True)


def check_isoforest(con, device_id, rows, first, in_maintenance):
    begin, end, _ = isoforest.settings()
    baseline = con.execute(_SELECT + "AND ts_device >= %s AND ts_device < %s ORDER BY ts_device",
                           (device_id, begin, end)).fetchall()
    for t0, t1, score in isoforest.score(baseline, rows):
        if t1 > first:
            save_event(con, device_id, "spike", None, "isolation_forest", t0, t1, score,
                       in_maintenance(t1), {"bin_minutes": config.ISOFOREST_BIN_MIN})


def check_offline(con, device_id, now, in_maintenance):
    """Offline = nothing has ARRIVED (ts_server) for 5 minutes. A flushed buffer counts."""
    for e in con.execute("SELECT event_id, ts_start FROM sensor_event WHERE device_id = %s "
                         "AND kind = 'offline' AND ts_end IS NULL", (device_id,)).fetchall():
        back = con.execute("SELECT min(ts_server) AS t FROM sensor_reading "
                           "WHERE device_id = %s AND ts_server > %s",
                           (device_id, e["ts_start"])).fetchone()["t"]
        if back:
            con.execute("UPDATE sensor_event SET ts_end = %s WHERE event_id = %s",
                        (back, e["event_id"]))
    last = con.execute("SELECT max(ts_server) AS t FROM sensor_reading WHERE device_id = %s",
                       (device_id,)).fetchone()["t"]
    if last is None or now - last <= timedelta(minutes=config.OFFLINE_AFTER_MIN):
        return                                     # never seen, or online
    if not con.execute("SELECT 1 FROM sensor_event WHERE device_id = %s AND kind = 'offline' "
                       "AND ts_start = %s", (device_id, last)).fetchone():
        con.execute("INSERT INTO sensor_event (device_id, ts_start, kind, method, details) "
                    "VALUES (%s, %s, 'offline', 'rule', %s)",
                    (device_id, last, Jsonb({"suppressed": in_maintenance(now)})))


def run_once(url, now=None, lookback_min=config.MONITOR_LOOKBACK_MIN):
    """One pass over every device, in one transaction. `now` can be fixed by tests."""
    with psycopg.connect(url, row_factory=dict_row) as con:
        # two monitors at once would duplicate events: the second one just skips this pass
        if not con.execute("SELECT pg_try_advisory_xact_lock(hashtext('aqua.monitor')) AS ok"
                           ).fetchone()["ok"]:
            return False
        now = now or con.execute("SELECT now() AS t").fetchone()["t"]
        for row in con.execute("SELECT device_id FROM device").fetchall():
            device_id = row["device_id"]
            in_maintenance = maintenance_check(con, device_id)
            check_readings(con, device_id, now - timedelta(minutes=lookback_min), in_maintenance)
            check_offline(con, device_id, now, in_maintenance)
    return True


def warnings():
    off = [c for c, v in config.RATE_LIMITS.items() if v is None]
    if off:
        yield f"rate check OFF (no bench limit yet): {', '.join(off)}"
    unfloored = [c for c, v in config.Z_SCALE_FLOOR.items() if v is None]
    if unfloored:
        yield f"no z-score noise floor yet (quiet channels may false-alarm): {', '.join(unfloored)}"
    if not config.ISOFOREST_ENABLED:
        yield "Isolation Forest layer is off"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--once", action="store_true", help="one pass, then stop")
    p.add_argument("--lookback-minutes", type=int, default=config.MONITOR_LOOKBACK_MIN)
    args = p.parse_args(argv)
    try:
        url = config.database_url()
        for line in warnings():
            print("note:", line, flush=True)
        while True:
            started = time.monotonic()
            try:
                ran = run_once(url, lookback_min=args.lookback_minutes)
                print("pass done" if ran else "skipped: another monitor is running", flush=True)
            except psycopg.OperationalError as e:      # database restarting: try again
                if args.once:
                    raise
                print(f"database unavailable: {e}", flush=True)
            if args.once:
                return 0
            time.sleep(max(0.0, config.MONITOR_PERIOD_S - (time.monotonic() - started)))
    except KeyboardInterrupt:
        print("stopped")
        return 0
    except (RuntimeError, psycopg.Error) as e:
        print(f"ERROR: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
