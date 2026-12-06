"""Match event-level stations to the CPCB station master and validate coordinates.

Owner: Member 3 (GIS) - Task 3A
Done when: every kept station plots inside its state.
"""

from __future__ import annotations

import argparse
import csv
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

# Approximate bounding box for Madhya Pradesh (EPSG:4326)
MP_LAT_MIN = 21.0
MP_LAT_MAX = 26.9
MP_LON_MIN = 74.0
MP_LON_MAX = 82.9

EARTH_RADIUS_KM = 6371.0


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Return great-circle distance in kilometres between two WGS84 points."""
    p = math.pi / 180.0
    dlat = (lat2 - lat1) * p
    dlon = (lon2 - lon1) * p
    a = (
        math.sin(dlat / 2.0) ** 2
        + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin(dlon / 2.0) ** 2
    )
    return 2.0 * EARTH_RADIUS_KM * math.asin(math.sqrt(min(1.0, a)))


def in_mp_bbox(lat: float, lon: float) -> bool:
    """Return True if (lat, lon) falls inside the Madhya Pradesh bounding box."""
    return MP_LAT_MIN <= lat <= MP_LAT_MAX and MP_LON_MIN <= lon <= MP_LON_MAX


def _parse_float(value: str | None) -> float | None:
    if value is None or value.strip() == "":
        return None
    try:
        num = float(value)
        return None if math.isnan(num) else num
    except ValueError:
        return None


@dataclass
class StationRecord:
    station_id: str
    station_name: str
    latitude: float | None
    longitude: float | None
    district: str
    state: str
    coord_in_mp_bbox: bool | None


def load_station_master(path: Path) -> dict[str, StationRecord]:
    """Load station master CSV keyed by station_id."""
    stations: dict[str, StationRecord] = {}
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            sid = (row.get("station_id") or "").strip()
            if not sid:
                continue
            bbox_raw = (row.get("coord_in_MP_bbox") or "").strip()
            bbox_flag = None if bbox_raw == "" else bbox_raw == "1"
            stations[sid] = StationRecord(
                station_id=sid,
                station_name=(row.get("station_name") or "").strip(),
                latitude=_parse_float(row.get("latitude")),
                longitude=_parse_float(row.get("longitude")),
                district=(row.get("district") or "").strip(),
                state=(row.get("state") or "").strip(),
                coord_in_mp_bbox=bbox_flag,
            )
    return stations


def match_and_check(
    master_path: Path,
    events_path: Path,
    max_coord_diff_km: float = 0.01,
) -> dict[str, object]:
    """Match event-level rows to station master and audit coordinates."""
    master = load_station_master(master_path)

    # 1. Audit station master coordinates
    master_invalid_coords: list[dict[str, object]] = []
    for st in master.values():
        if st.latitude is None or st.longitude is None:
            master_invalid_coords.append(
                {"station_id": st.station_id, "reason": "missing_coordinates"}
            )
        elif not in_mp_bbox(st.latitude, st.longitude):
            master_invalid_coords.append(
                {
                    "station_id": st.station_id,
                    "reason": "outside_mp_bbox",
                    "latitude": st.latitude,
                    "longitude": st.longitude,
                }
            )

    # 2. Match event-level stations to station master
    matched_stations: set[str] = set()
    unmatched_events: list[dict[str, object]] = []
    coord_mismatches: list[dict[str, object]] = []
    total_events = 0

    with events_path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            total_events += 1
            eid = (row.get("event_id") or "").strip()
            sid = (row.get("station_id") or "").strip()
            sname = (row.get("station_name") or "").strip()
            elat = _parse_float(row.get("latitude"))
            elon = _parse_float(row.get("longitude"))

            if sid not in master:
                unmatched_events.append(
                    {
                        "event_id": eid,
                        "station_id": sid,
                        "station_name": sname,
                        "latitude": elat,
                        "longitude": elon,
                        "reason": "station_id_not_in_master",
                    }
                )
                continue

            matched_stations.add(sid)
            st = master[sid]
            if (
                elat is not None
                and elon is not None
                and st.latitude is not None
                and st.longitude is not None
            ):
                dist_km = haversine_km(elat, elon, st.latitude, st.longitude)
                if dist_km > max_coord_diff_km:
                    coord_mismatches.append(
                        {
                            "event_id": eid,
                            "station_id": sid,
                            "dist_km": round(dist_km, 6),
                            "event_lat": elat,
                            "event_lon": elon,
                            "master_lat": st.latitude,
                            "master_lon": st.longitude,
                        }
                    )

    return {
        "master_count": len(master),
        "total_events": total_events,
        "matched_station_count": len(matched_stations),
        "unmatched_events": unmatched_events,
        "coord_mismatches": coord_mismatches,
        "master_invalid_coords": master_invalid_coords,
    }


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Match event-level stations to station master and check coordinates."
    )
    parser.add_argument(
        "--master",
        type=Path,
        default=Path("datasheet/01_station_master_20_rows.csv"),
        help="Path to station master CSV.",
    )
    parser.add_argument(
        "--events",
        type=Path,
        default=Path("datasheet/02_event_level_20_rows.csv"),
        help="Path to event-level CSV.",
    )
    parser.add_argument(
        "--max-diff-km",
        type=float,
        default=0.01,
        help="Maximum allowed distance (km) between event and master coordinates.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    summary = match_and_check(args.master, args.events, args.max_diff_km)
    print(f"Station master rows:      {summary['master_count']}")
    print(f"Event-level rows:         {summary['total_events']}")
    print(f"Matched unique stations:  {summary['matched_station_count']}")
    print(f"Unmatched event rows:     {len(summary['unmatched_events'])}")
    print(f"Coordinate mismatches:    {len(summary['coord_mismatches'])}")
    print(f"Master invalid/out-of-MP: {len(summary['master_invalid_coords'])}")

    if summary["unmatched_events"]:
        print("\nUnmatched events for manual review:")
        for item in summary["unmatched_events"]:
            print(f"  - {item}")

    if summary["coord_mismatches"]:
        print("\nCoordinate mismatches (> max-diff-km):")
        for item in summary["coord_mismatches"]:
            print(f"  - {item}")

    if summary["master_invalid_coords"]:
        print("\nMaster stations with invalid or out-of-state coordinates:")
        for item in summary["master_invalid_coords"]:
            print(f"  - {item}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
