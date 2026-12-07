"""Tests for sim/simulate.py, run against the real ingestion app and a throwaway schema.

Run:  DATABASE_URL=postgresql://... python -m pytest tests/test_simulate.py -v
"""
import random
import time
from datetime import timedelta

import pytest

from aqua import config
from sim import simulate
from sim.simulate import EVENT_MINUTES, SimError, Signal, backfill, last_clean_state, live
from tests.conftest import KEY

URL = "/ingest"


def series(db, column):
    return [r for r in db.execute(
        f"SELECT ts_device, {column}, quality_flags, fw_version FROM sensor_reading "
        "ORDER BY ts_device").fetchall()]


def test_same_seed_gives_the_same_readings():
    a, b = Signal(random.Random(5)), Signal(random.Random(5))
    assert [a.reading(t * 60) for t in range(50)] == [b.reading(t * 60) for t in range(50)]


def test_backfill_sends_24_hours_one_per_minute_and_labels_events(client, db):
    now = time.time()                      # fixed, so the window cannot move while this runs
    em = backfill(client, URL, KEY, db, random.Random(1), now=now)
    assert (em.sent, em.stored) == (1440, 1440)
    got = series(db, "ph")
    stamps = [r[0].timestamp() for r in got]
    assert len(got) == 1440 and {b - a for a, b in zip(stamps, stamps[1:])} == {60}
    assert {r[3] for r in got} == {"sim-0.1"}                      # marked as synthetic
    assert all(r[2] == [] for r in got)                            # accepted without flags
    log = db.execute("SELECT kind, ts_start, ts_end, note FROM test_event_log "
                     "ORDER BY ts_start").fetchall()
    assert [r[0] for r in log] == ["salt", "acid", "mud"]
    first = got[0][0]
    for (kind, start, end, note), minute in zip(log, (600, 800, 1000)):
        assert (start - first).total_seconds() == minute * 60
        assert (end - start).total_seconds() == EVENT_MINUTES * 60
        assert note.startswith("simulated")
    # the labelled window really holds the shifted data, and the event ends afterwards
    for kind, column, delta in (("salt", "ec_us_cm_25c", 250.0), ("acid", "ph", -0.8),
                                ("mud", "turbidity_ntu", 40.0)):
        start, end = db.execute("SELECT ts_start, ts_end FROM test_event_log WHERE kind = %s",
                                (kind,)).fetchone()
        mean = lambda lo, hi: db.execute(
            f"SELECT avg({column}) FROM sensor_reading WHERE ts_device >= %s AND ts_device < %s",
            (lo, hi)).fetchone()[0]
        inside, before, after = mean(start, end), mean(start - (end - start), start), mean(end, end + (end - start))
        assert inside - before == pytest.approx(delta, abs=abs(delta) * 0.1), kind
        assert inside - after == pytest.approx(delta, abs=abs(delta) * 0.1), kind


def test_backfill_over_existing_readings_is_refused(client, db):
    now = time.time()
    last = int(now) // 60 * 60
    assert client.post(URL, json={"device_id": "node-01", "ts": last - 3600, "ph": 7.0},
                       headers={"X-API-Key": KEY}).status_code == 200
    with pytest.raises(SimError, match="already has 1 readings and 0"):
        backfill(client, URL, KEY, db, random.Random(1), now=now)
    assert db.execute("SELECT count(*) FROM sensor_reading").fetchone() == (1,)
    assert db.execute("SELECT count(*) FROM test_event_log").fetchone() == (0,)


def test_backfill_is_refused_by_a_newer_reading_or_an_old_event_label(client, db):
    now = time.time()
    last = int(now) // 60 * 60
    client.post(URL, json={"device_id": "node-01", "ts": int(now) - 5, "ph": 7.0},
                headers={"X-API-Key": KEY})                 # seconds after the last whole minute
    with pytest.raises(SimError, match="already has 1 readings"):
        backfill(client, URL, KEY, db, random.Random(1), now=now)
    db.execute("DELETE FROM sensor_reading")
    db.execute("INSERT INTO test_event_log (device_id, ts_start, ts_end, kind, note) "
               "VALUES ('node-01', %s, %s, 'salt', 'simulated: leftover')",
               (simulate.when(last - 3600), simulate.when(last - 1800)))
    with pytest.raises(SimError, match="1 simulated event labels"):
        backfill(client, URL, KEY, db, random.Random(1), now=now)


def test_wrong_key_stops_the_backfill_and_logs_nothing(client, db):
    with pytest.raises(SimError) as e:
        backfill(client, URL, "wrong", db, random.Random(1))
    assert e.value.status == 401
    assert db.execute("SELECT count(*) FROM sensor_reading").fetchone() == (0,)
    assert db.execute("SELECT count(*) FROM test_event_log").fetchone() == (0,)


class Clock:
    """Fake time: sleeping moves it, so a one-hour run takes no real time."""

    def __init__(self, start):
        self.now = float(start)

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def test_live_sends_one_reading_per_minute_and_logs_events(client, db):
    clock = Clock(int(time.time()) // 60 * 60 - 3 * 3600)        # three hours ago: stays in window
    em = live(client, URL, KEY, db, random.Random(3), every=40, clock=clock,
              sleep=clock.sleep, max_readings=100, report=lambda _: None)
    got = series(db, "ph")
    stamps = [r[0].timestamp() for r in got]
    assert (em.sent, len(got)) == (100, 100) and {b - a for a, b in zip(stamps, stamps[1:])} == {60}
    log = db.execute("SELECT kind, ts_start, ts_end, note FROM test_event_log "
                     "ORDER BY ts_start").fetchall()
    assert [r[0] for r in log] == ["salt", "acid"]
    assert (log[0][2] - log[0][1]).total_seconds() == EVENT_MINUTES * 60
    # the run stopped 20 minutes into the acid event: the log says so
    assert (log[1][2] - log[1][1]).total_seconds() == 20 * 60 and "stopped early" in log[1][3]


def test_live_continues_from_the_last_reading_outside_an_event(client, db):
    backfill(client, URL, KEY, db, random.Random(1), now=time.time(), minutes=60)   # no events fit
    last = db.execute("SELECT max(ts_device) FROM sensor_reading").fetchone()[0]
    wanted = db.execute("SELECT ph, ec_us_cm_25c, turbidity_ntu FROM sensor_reading "
                        "WHERE ts_device = %s", (last,)).fetchone()
    assert last_clean_state(db) == pytest.approx(dict(zip(("ph", "ec", "ntu"), wanted)))
    # now label the newest 10 readings as an event: the walk must resume from before it
    db.execute("INSERT INTO test_event_log (device_id, ts_start, ts_end, kind) "
               "VALUES ('node-01', %s, %s, 'salt')", (last - timedelta(minutes=9),
                                                      last + timedelta(minutes=1)))
    before = db.execute("SELECT ph, ec_us_cm_25c, turbidity_ntu FROM sensor_reading "
                        "WHERE ts_device = %s", (last - timedelta(minutes=10),)).fetchone()
    assert last_clean_state(db) == pytest.approx(dict(zip(("ph", "ec", "ntu"), before)))


def test_last_clean_state_is_none_without_simulated_rows(db):
    assert last_clean_state(db) is None


def test_live_event_is_not_lost_when_its_exact_minute_is_skipped(client, db):
    class Skipping(Clock):
        skipped = False

        def sleep(self, seconds):
            super().sleep(seconds)
            if not self.skipped and self.now >= self.start + 40 * 60:   # a suspend over minute 40
                self.skipped = True
                self.now += 90

    clock = Skipping(int(time.time()) // 60 * 60 - 3 * 3600)
    clock.start = clock.now
    live(client, URL, KEY, db, random.Random(3), every=40, clock=clock, sleep=clock.sleep,
         max_readings=75, report=lambda _: None)
    kinds = [r[0] for r in db.execute("SELECT kind FROM test_event_log ORDER BY ts_start")]
    assert kinds[:1] == ["salt"]


def test_live_events_rotate_salt_acid_mud(client, db):
    clock = Clock(int(time.time()) // 60 * 60 - 6 * 3600)
    live(client, URL, KEY, db, random.Random(3), every=60, clock=clock, sleep=clock.sleep,
         max_readings=260, report=lambda _: None)
    kinds = [r[0] for r in db.execute("SELECT kind FROM test_event_log ORDER BY ts_start")]
    assert kinds == ["salt", "acid", "mud", "salt"]


def test_live_rejects_events_that_would_overlap_and_stops_on_bad_key(client, db):
    with pytest.raises(SimError, match="--event-every"):
        live(client, URL, KEY, db, random.Random(1), every=EVENT_MINUTES)
    clock = Clock(int(time.time()) // 60 * 60 - 600)
    with pytest.raises(SimError) as e:
        live(client, URL, "wrong", db, random.Random(1), clock=clock, sleep=clock.sleep,
             max_readings=3, report=lambda _: None)
    assert e.value.status == 401


def test_command_line_needs_exactly_one_mode(monkeypatch):
    for argv in ([], ["--backfill", "--live"]):
        with pytest.raises(SystemExit):
            simulate.main(argv)
    monkeypatch.delenv("NODE01_KEY", raising=False)
    assert simulate.main(["--backfill"]) == 1
