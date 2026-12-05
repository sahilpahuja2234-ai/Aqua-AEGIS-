"""Load the CPCB station master, CPCB events, rainfall and NWMP-2024 files.

Owner: Member 1 (data/DB)

Check only (no database needed):
  python -m etl.load --stations S.csv --events E.csv --rain R.csv --dry-run
Load: set DATABASE_URL and drop --dry-run. Re-running gives the same tables.

Exit codes: 0 ok, 1 bad input file or database, 2 duplicates found (nothing written).
"""
import argparse
import math
import os
import sys
from pathlib import Path

from etl import nwmp
from etl.cpcb import (DuplicatesFound, LoadError, build_events, build_stations,
                      compare_with_master, merge_events, read_events, read_table)
from etl.database import STATION_COLUMNS, write_db
from etl.report import summary
from etl.rules import RAIN, IssueLog


# ---------- NWMP station merge ----------

def add_stations(target, new, source, log):
    """Same STN code in two NWMP files: keep the first record, fill its blanks, log conflicts."""
    for key, station in new.items():
        old = target.setdefault(key, dict(station))
        for column in STATION_COLUMNS[1:]:
            if old[column] is None:
                old[column] = station[column]
            elif station[column] is not None and station[column] != old[column]:
                log.add(source, "", key, "STATION_DIFFERS_BETWEEN_FILES", "warning", column,
                        f"kept {old[column]!r}, other {station[column]!r}")


def flag_same_location(cpcb, others, log, metres=100.0):
    """Warn when an NWMP station sits on top of a CPCB station. Nothing is merged.

    The 100 m radius is only a reporting choice. Such pairs must share a fold in ML splits.
    """
    for key, b in others.items():
        for other_key, a in cpcb.items():
            if None in (a["lat"], a["lon"], b["lat"], b["lon"]):
                continue
            north = (a["lat"] - b["lat"]) * 111_320
            east = (a["lon"] - b["lon"]) * 111_320 * math.cos(math.radians(a["lat"]))
            distance = math.hypot(north, east)
            if distance <= metres:
                log.add("nwmp_vs_cpcb", "", key, "SAME_LOCATION_AS_CPCB_STATION", "warning",
                        "lat,lon", f"{other_key} at {distance:.0f} m")


# ---------- command line ----------

def run(args, log):
    """Read, validate and merge every file given. Returns (stations, samples, rain)."""
    stations, samples, rain = {}, [], {}
    if bool(args.stations) != bool(args.events):
        raise LoadError("--stations and --events must be given together")
    if args.rain and not args.events:
        raise LoadError("--rain needs --stations and --events")
    if args.events:
        master = read_table(args.stations, ["station_id", "station_name", "latitude",
                                            "longitude", "district", "state"])
        stations = build_stations(master, log)
        base = read_events(args.events)
        with_rain = None
        if args.rain:
            with_rain = read_events(args.rain, [c for pair in RAIN.values() for c in pair])
        samples, rain = build_events(merge_events(base, with_rain, log), stations, log)
        compare_with_master(samples, master, log)
    nwmp_stations = {}
    for source, path in (("nwmp2024_physico", args.nwmp_physico),
                         ("nwmp2024_bacterio", args.nwmp_bacterio),
                         ("nwmp2024_nitrogen", args.nwmp_nitrogen)):
        if not path:
            continue
        try:
            found, rows = nwmp.parse_tables(nwmp.read_pdf_tables(path), source, log,
                                            args.nwmp_turbidity_is_ntu)
        except ValueError as e:
            raise LoadError(str(e)) from e
        if not found:
            raise LoadError(f"{path}: no station rows found")
        add_stations(nwmp_stations, found, source, log)
        samples += rows
    flag_same_location(stations, nwmp_stations, log)
    stations.update(nwmp_stations)
    if not stations:
        raise LoadError("no input files given (see --help)")
    return stations, samples, rain


def parser():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--stations", help="CPCB station master (csv/tsv)")
    p.add_argument("--events", help="water_quality_events file")
    p.add_argument("--rain", help="water_quality_events_with_rainfall file")
    p.add_argument("--nwmp-physico", help="NWMP-2024 physicochemical PDF")
    p.add_argument("--nwmp-bacterio", help="NWMP-2024 bacteriological PDF")
    p.add_argument("--nwmp-nitrogen", help="NWMP-2024 nitrogen PDF")
    p.add_argument("--nwmp-turbidity-is-ntu", action="store_true",
                   help="only after confirming that the column headed 'mg/L' is NTU")
    p.add_argument("--report-dir", default="data/load_report")
    p.add_argument("--dry-run", action="store_true", help="validate and report, write no database")
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    out = Path(args.report_dir)
    out.mkdir(parents=True, exist_ok=True)
    log = IssueLog()
    try:
        stations, samples, rain = run(args, log)
    except DuplicatesFound as e:
        path = out / "duplicates.csv"
        e.frame.to_csv(path, index=False)
        print(f"{e}\n{e.frame.head(20).to_string(index=False, max_cols=12)}\n"
              f"All of them: {path}\nSee docs/data_cards.md, 'If duplicates exist'.")
        return 2
    except (LoadError, OSError, UnicodeDecodeError) as e:
        print(f"ERROR: {e}")
        return 1
    if args.events:
        print("duplicate check: 0 event rows share station_id+sample_date")
    text = summary(stations, samples, rain, log)
    log.write_csv(out / "issues.csv")
    if not args.dry_run:
        url = os.environ.get("DATABASE_URL")
        if not url:
            print("ERROR: DATABASE_URL is not set (or use --dry-run)")
            return 1
        import psycopg
        try:
            with psycopg.connect(url) as con:      # one transaction: all or nothing
                for warning in write_db(con, stations, samples, rain, bool(args.rain)):
                    text += f"\nWARNING: {warning}"
        except (LoadError, psycopg.Error) as e:
            print(f"ERROR, nothing was written: {e}")
            return 1
    text += "\n\n" + ("DRY RUN: nothing written to the database" if args.dry_run
                      else "written to the database")
    (out / "load_report.txt").write_text(text + "\n", encoding="utf-8")
    print(text)
    print(f"report: {out / 'load_report.txt'}  details: {out / 'issues.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
