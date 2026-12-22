"""Log bench injections and handling events to test_event_log (prompt 4E).

These rows are the ground truth for anomaly scoring (E7), so log the start
the moment the injection goes in and the end when you start rinsing. Times
are taken from this computer's clock (keep it on network time) unless you
pass --at.

    python -m aqua.testlog start salt --detail "NaCl 2 g/L, 5 L tank" --operator "Member 4"
    python -m aqua.testlog end            # ends the open event, writes the row
    python -m aqua.testlog add mud --start "2026-12-11 10:42" --end "2026-12-11 11:12" \
        --detail "..." --operator "..."   # an event written on paper
    python -m aqua.testlog list

test_event_log.ts_end is NOT NULL (db/schema.sql), so an event in progress
is kept in data/testlog_open.json (never committed) and written to the
database only when it ends. One event at a time, so windows never overlap.

Kinds (db/schema.sql): salt, acid, base, mud, warm_water, handling. All
injections go into the bench tank only, never into the tap line. The note
starts with "bench:" so these rows are told apart from the simulator's
("simulated: ...").
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

KINDS = ("salt", "acid", "base", "mud", "warm_water", "handling")
ROOT = Path(__file__).resolve().parents[1]
OPEN_FILE = ROOT / "data" / "testlog_open.json"


def _connect():
    import psycopg
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("DATABASE_URL is not set (see .env.example)")
    return psycopg.connect(url)


def _when(text: str | None, tz: str) -> datetime:
    if not text:
        return datetime.now(timezone.utc)
    t = datetime.fromisoformat(text)
    return t if t.tzinfo else t.replace(tzinfo=ZoneInfo(tz))


def note_text(detail: str, operator: str) -> str:
    return f"bench: {detail} (operator: {operator})"


def insert(conn, device_id: str, kind: str, start: datetime, end: datetime,
           note: str) -> int:
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    if end < start:
        raise ValueError("end time is before the start time")
    row = conn.execute(
        "INSERT INTO test_event_log (device_id, ts_start, ts_end, kind, note) "
        "VALUES (%s, %s, %s, %s, %s) RETURNING test_id",
        (device_id, start, end, kind, note)).fetchone()
    conn.commit()
    return int(row[0])


def _read_open(path: Path) -> dict | None:
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None, open_file: Path = OPEN_FILE) -> int:
    p = argparse.ArgumentParser(prog="python -m aqua.testlog",
                                description="Log bench test events.")
    p.add_argument("--device", default="node-01")
    p.add_argument("--tz", default="Asia/Kolkata",
                   help="time zone for times without one")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start", help="an injection or handling event begins")
    s.add_argument("kind", choices=KINDS)
    s.add_argument("--detail", required=True,
                   help="what and how much, e.g. 'NaCl 2 g/L in 5 L'")
    s.add_argument("--operator", required=True)
    s.add_argument("--at", help="start time if not now, e.g. 2026-12-11 10:42")
    e = sub.add_parser("end", help="the open event ends (rinse starts)")
    e.add_argument("--at", help="end time if not now")
    a = sub.add_parser("add", help="log a finished event (e.g. from paper)")
    a.add_argument("kind", choices=KINDS)
    a.add_argument("--start", required=True)
    a.add_argument("--end", required=True)
    a.add_argument("--detail", required=True)
    a.add_argument("--operator", required=True)
    lst = sub.add_parser("list", help="show logged events")
    lst.add_argument("--limit", type=int, default=30)
    args = p.parse_args(argv)

    if args.cmd == "start":
        current = _read_open(open_file)
        if current:
            print(f"ERROR: a {current['kind']} event started at {current['start']} "
                  "is still open. End it first (python -m aqua.testlog end) so "
                  "events do not overlap.", file=sys.stderr)
            return 1
        start = _when(args.at, args.tz)
        open_file.parent.mkdir(parents=True, exist_ok=True)
        open_file.write_text(json.dumps({
            "device_id": args.device, "kind": args.kind,
            "start": start.isoformat(),
            "note": note_text(args.detail, args.operator)}), encoding="utf-8")
        print(f"started {args.kind} at {start.isoformat()}  "
              "(end it with: python -m aqua.testlog end)")
        return 0

    if args.cmd == "end":
        current = _read_open(open_file)
        if not current:
            print("no open event", file=sys.stderr)
            return 1
        start = datetime.fromisoformat(current["start"])
        end = _when(args.at, args.tz)
        if end < start:
            print("end time is before the start time: not saved", file=sys.stderr)
            return 1
        with _connect() as conn:
            test_id = insert(conn, current["device_id"], current["kind"], start,
                             end, current["note"])
        open_file.unlink()
        mins = (end - start).total_seconds() / 60
        print(f"saved #{test_id} {current['kind']}: {mins:.1f} min")
        return 0

    if args.cmd == "add":
        start, end = _when(args.start, args.tz), _when(args.end, args.tz)
        if end < start:
            print("end time is before the start time: not saved", file=sys.stderr)
            return 1
        with _connect() as conn:
            test_id = insert(conn, args.device, args.kind, start, end,
                             note_text(args.detail, args.operator))
        print(f"saved #{test_id} {args.kind}")
        return 0

    current = _read_open(open_file)
    if current:
        print(f"OPEN  {current['kind']:<10} {current['start']} -> (not ended)  "
              f"{current['note']}")
    with _connect() as conn:
        rows = conn.execute(
            "SELECT test_id, kind, ts_start, ts_end, note FROM test_event_log "
            "WHERE device_id = %s ORDER BY ts_start DESC LIMIT %s",
            (args.device, args.limit)).fetchall()
    for r in rows:
        print(f"#{r[0]:<4} {r[1]:<10} {r[2].isoformat()} -> {r[3].isoformat()}  "
              f"{r[4] or ''}")
    if not rows and not current:
        print("no events logged")
    return 0


if __name__ == "__main__":
    sys.exit(main())
