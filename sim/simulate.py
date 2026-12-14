"""Synthetic node-01 readings with labelled events, for development (report 6.7, Appendix B).

Owner: Member 1 (data/DB)
Needs a running ingestion service plus DATABASE_URL and NODE01_KEY (see .env.example).

  python -m sim.simulate --backfill            # last 24 h, 1,440 readings, one per minute
  python -m sim.simulate --live                # one reading per 60 s until Ctrl-C
  python -m sim.simulate --live --event-every 120 --seed 1

Readings are a slow random walk (Appendix B values) that is gently pulled back to its start
so that --live can run for days. Salt (+250 uS/cm EC), acid (-0.8 pH) and mud (+40 NTU)
events last EVENT_MINUTES, then end. Each is written to test_event_log, once its last
reading has been accepted by the service.

If --live is killed hard (not Ctrl-C), an event in progress is left without its label.

These rows are SYNTHETIC. They go in as node-01 with fw = "sim-0.1", so queries and the
dashboard can tell them from real node data. Never show them as "Measured (sensor)".
"""
import argparse
import math
import random
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx
import psycopg

from aqua import config
from dotenv import load_dotenv
load_dotenv()
FW = config.SIM_FW_PREFIX + "-0.1"
START = {"ph": 7.4, "ec": 420.0, "ntu": 3.0}         # Appendix B starting values
NOISE = {"ph": 0.01, "ec": 1.5, "ntu": 0.2}          # Appendix B step sizes per minute
PULL = 0.002                                         # my choice: share of the gap closed per minute
EVENT_MINUTES = 30                                   # my choice: the report gives no duration
EVENTS = {"salt": ("ec", 250.0), "acid": ("ph", -0.8), "mud": ("ntu", 40.0)}   # Appendix B
BACKFILL_EVENTS = (("salt", 600), ("acid", 800), ("mud", 1000))   # minutes after window start
DEFAULT_EVENT_EVERY = 180                            # live: minutes between events


class SimError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


@dataclass
class Event:
    kind: str
    start: int                       # epoch seconds; the event covers start <= ts < end
    end: int
    last_sent: int | None = None
    logged: bool = False


def new_event(kind, start):
    return Event(kind, start, start + EVENT_MINUTES * 60)


class Signal:
    """Random walk of pH, EC and turbidity. Event offsets are added on top, never accumulated."""

    def __init__(self, rng, state=None):
        self.rng, self.v = rng, dict(state or START)

    def reading(self, ts, kinds=()):
        for key, sd in NOISE.items():
            self.v[key] += PULL * (START[key] - self.v[key]) + self.rng.gauss(0, sd)
        self.v["ntu"] = max(0.0, self.v["ntu"])
        shown = dict(self.v)
        for kind in kinds:
            key, delta = EVENTS[kind]
            shown[key] += delta
        day = (ts % 86400) / 86400
        return {"device_id": config.DEVICE_ID, "ts": ts, "fw": FW,
                "temp_c": round(26 + 1.5 * math.sin(day * 2 * math.pi), 3),
                "ph": round(shown["ph"], 3), "ec_us_cm": round(shown["ec"], 1),
                "turb_ntu": round(shown["ntu"], 2)}


def when(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc)


class Emitter:
    """Posts readings and keeps test_event_log in step with what was actually accepted."""

    def __init__(self, client, url, key, con, signal):
        self.client, self.url, self.key, self.con, self.signal = client, url, key, con, signal
        self.events, self.sent, self.stored = [], 0, 0

    def emit(self, ts):
        active = [e for e in self.events if e.start <= ts < e.end]
        body = self.signal.reading(ts, [e.kind for e in active])
        try:
            r = self.client.post(self.url, json=body, headers={"X-API-Key": self.key}, timeout=5)
        except httpx.HTTPError as e:
            raise SimError(f"cannot reach {self.url}: {e}") from e
        if r.status_code != 200:
            raise SimError(f"service answered {r.status_code}: {r.text}", r.status_code)
        self.sent += 1
        self.stored += r.json()["stored"]
        for e in active:
            e.last_sent = ts
            if ts == e.end - 60:
                self.log(e)

    def log(self, e, stopped_early=False):
        key, delta = EVENTS[e.kind]
        end = e.end if not stopped_early else e.last_sent + 60
        note = f"simulated: {key} {delta:+g}, {(end - e.start) // 60} min"
        if stopped_early:
            note += " (stopped early)"
        self.con.execute(
            "INSERT INTO test_event_log (device_id, ts_start, ts_end, kind, note) "
            "VALUES (%s, %s, %s, %s, %s)",
            (config.DEVICE_ID, when(e.start), when(end), e.kind, note))
        e.logged = True

    def close(self):
        """Log events that were cut short, so test_event_log matches the stored readings."""
        for e in self.events:
            if e.last_sent is not None and not e.logged:
                self.log(e, stopped_early=True)


def existing_readings(con, first):
    """Readings of this device from `first` onward (also newer ones, which would break the story)."""
    return con.execute(
        "SELECT count(*) FROM sensor_reading WHERE device_id = %s AND ts_device >= %s",
        (config.DEVICE_ID, when(first))).fetchone()[0]


def existing_events(con, first):
    return con.execute(
        "SELECT count(*) FROM test_event_log WHERE device_id = %s AND ts_end > %s "
        "AND note LIKE 'simulated%%'", (config.DEVICE_ID, when(first))).fetchone()[0]


def last_clean_state(con):
    """Newest simulated reading that is not inside a logged event, to continue the walk."""
    row = con.execute(
        "SELECT ph, ec_us_cm_25c, turbidity_ntu FROM sensor_reading r "
        "WHERE device_id = %s AND fw_version LIKE %s AND NOT EXISTS ("
        "  SELECT 1 FROM test_event_log t WHERE t.device_id = r.device_id "
        "  AND r.ts_device >= t.ts_start AND r.ts_device < t.ts_end) "
        "ORDER BY ts_device DESC LIMIT 1", (config.DEVICE_ID, config.SIM_FW_PREFIX + "%")).fetchone()
    return None if row is None or None in row else dict(zip(("ph", "ec", "ntu"), row))


def backfill(client, url, key, con, rng, now=None, minutes=1440):
    last = int(now if now is not None else time.time()) // 60 * 60
    first = last - (minutes - 1) * 60
    found, events = existing_readings(con, first), existing_events(con, first)
    if found or events:
        raise SimError(
            f"{config.DEVICE_ID} already has {found} readings and {events} simulated event labels "
            "from this window onward, so new labelled events would not match the data. Nothing was "
            "sent. To remove earlier simulated rows, run (live_prediction rows must go first if "
            "the inference worker ran):\n"
            f"  DELETE FROM sensor_reading WHERE device_id = '{config.DEVICE_ID}' "
            f"AND fw_version LIKE '{config.SIM_FW_PREFIX}%';\n"
            f"  DELETE FROM test_event_log WHERE device_id = '{config.DEVICE_ID}' "
            "AND note LIKE 'simulated%';")
    em = Emitter(client, url, key, con, Signal(rng))
    em.events = [new_event(kind, first + minute * 60) for kind, minute in BACKFILL_EVENTS
                 if minute * 60 + EVENT_MINUTES * 60 <= (minutes - 1) * 60 + 60]
    try:
        for ts in range(first, last + 1, 60):
            em.emit(ts)
    finally:
        em.close()
    return em


def live(client, url, key, con, rng, every=DEFAULT_EVENT_EVERY, clock=time.time,
         sleep=time.sleep, max_readings=None, report=print):
    """One reading per minute. A failed POST is reported and skipped; a bad key stops."""
    if every and every <= EVENT_MINUTES:
        raise SimError(f"--event-every must be above {EVENT_MINUTES} minutes (or 0 for none)")
    em = Emitter(client, url, key, con, Signal(rng, last_clean_state(con)))
    kinds = list(EVENTS)
    first = last = due = None
    failed = started = 0
    try:
        while max_readings is None or em.sent + failed < max_readings:
            ts = int(clock()) // 60 * 60
            if ts == last:                       # woke early: wait for the minute to change
                sleep(0.5)
                continue
            if first is None:
                first, due = ts, ts + every * 60
            if every and ts >= due:             # not "== due": a skipped minute must not lose an event
                em.events.append(new_event(kinds[started % len(kinds)], ts))
                started += 1
                while due <= ts:
                    due += every * 60
            last = ts
            try:
                em.emit(ts)
                report(f"{when(ts):%Y-%m-%d %H:%M} sent")
            except SimError as e:
                if e.status == 401:
                    raise
                failed += 1
                report(f"{when(ts):%Y-%m-%d %H:%M} FAILED: {e}")
            sleep(max(0.0, ts + 60 - clock()))
    finally:
        em.close()
    return em


def parser():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--backfill", action="store_true", help="send the last 24 h")
    mode.add_argument("--live", action="store_true", help="send one reading per 60 s")
    p.add_argument("--url", default="http://localhost:8000/ingest")
    p.add_argument("--event-every", type=int, default=DEFAULT_EVENT_EVERY, metavar="MIN",
                   help="live only: minutes between labelled events, 0 for none")
    p.add_argument("--seed", type=int, help="fixed random seed")
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    rng = random.Random(args.seed)
    try:
        key = config.device_keys()[config.DEVICE_ID]
        with psycopg.connect(config.database_url(), autocommit=True) as con, \
                httpx.Client() as client:
            if args.backfill:
                em = backfill(client, args.url, key, con, rng)
                print(f"backfill: sent {em.sent}, newly stored {em.stored}, "
                      f"events logged {sum(e.logged for e in em.events)}")
            else:
                live(client, args.url, key, con, rng, args.event_every)
    except KeyboardInterrupt:
        print("stopped")
    except (SimError, RuntimeError, psycopg.Error) as e:
        print(f"ERROR: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
