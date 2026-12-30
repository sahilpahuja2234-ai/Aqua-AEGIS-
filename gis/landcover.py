"""ESA WorldCover 2021 -> land-use shares -> station_context.

  python -m gis.landcover download   # fetch only the tiles your stations need
  python -m gis.landcover load       # compute shares and upsert station_context

Needs DATABASE_URL (environment or .env) and a loaded `station`/`sample` table.
Source: ESA WorldCover 10 m 2021 v200, CC BY 4.0. Results are Association only.
"""
from __future__ import annotations

import argparse
import math
import os
import sys
import urllib.request
from pathlib import Path

import numpy as np
import psycopg
import rasterio
from dotenv import load_dotenv
from pyproj import Transformer
from rasterio.mask import mask
from shapely.geometry import Point, mapping
from shapely.ops import transform

from gis.context import (BUFFER_RADII_M, LANDCOVER_GROUPS, build_spatial_context,
                         fill_station_context, select_utm_epsg)
from gis.match_stations import in_mp_bbox

TILE_DIR = Path("data/worldcover")
NAME = "ESA_WorldCover_10m_2021_v200_{}_Map.tif"
URL = "https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/" + NAME

# WorldCover class code -> group. Every other valid code is "other"; 0 is no-data.
CLASS_GROUP = {50: "urban", 40: "crop", 10: "forest", 80: "water"}

# CPCB stations only: NWMP rows are annual, all-India and have no rainfall.
STATION_SQL = """
SELECT st.station_id, st.lat, st.lon, st.district FROM station st
WHERE EXISTS (SELECT 1 FROM sample s WHERE s.station_id = st.station_id
              AND s.source NOT LIKE 'nwmp2024%%')
ORDER BY st.station_id
"""


def buffer_polygon(lat: float, lon: float, radius_m: float):
    """Circle of radius_m drawn in UTM metres, returned in EPSG:4326."""
    utm = f"EPSG:{select_utm_epsg(lon)}"
    to_utm = Transformer.from_crs("EPSG:4326", utm, always_xy=True).transform
    to_wgs = Transformer.from_crs(utm, "EPSG:4326", always_xy=True).transform
    return transform(to_wgs, Point(*to_utm(lon, lat)).buffer(radius_m))


def tiles_for(bounds) -> set[str]:
    """Names of the 3x3 degree tiles (named by south-west corner) touching bounds."""
    west, south, east, north = bounds
    return {f"N{lat:02d}E{lon:03d}"
            for lat in range(math.floor(south / 3) * 3, math.floor(north / 3) * 3 + 1, 3)
            for lon in range(math.floor(west / 3) * 3, math.floor(east / 3) * 3 + 1, 3)}


def shares(lat: float, lon: float, radius_m: int, tile_dir: Path) -> dict[str, float | None]:
    """Share of valid pixels in each group. Counts are summed across tiles."""
    circle = buffer_polygon(lat, lon, radius_m)
    counts = np.zeros(256, dtype=np.int64)
    for tile in sorted(tiles_for(circle.bounds)):
        path = tile_dir / NAME.format(tile)
        if not path.exists():
            raise FileNotFoundError(f"missing tile {path}; run: python -m gis.landcover download")
        with rasterio.open(path) as src:
            pixels, _ = mask(src, [mapping(circle)], crop=True, filled=False)
        counts += np.bincount(pixels.compressed(), minlength=256)
    counts[0] = 0
    total = counts.sum()
    if total == 0:
        return {g: None for g in LANDCOVER_GROUPS}
    out = {g: 0 for g in LANDCOVER_GROUPS}
    for code in np.nonzero(counts)[0]:
        out[CLASS_GROUP.get(int(code), "other")] += int(counts[code])
    return {g: n / int(total) for g, n in out.items()}


def usable_stations(con) -> list[tuple]:
    keep = []
    for sid, lat, lon, district in con.execute(STATION_SQL).fetchall():
        if lat is None or lon is None or not in_mp_bbox(lat, lon):
            print(f"SKIPPED {sid}: coordinates missing or outside MP box ({lat}, {lon})")
        else:
            keep.append((sid, lat, lon, district))
    if not keep:
        sys.exit("No usable CPCB stations. Load the data first (etl.load).")
    return keep


def download(stations, tile_dir: Path) -> None:
    need = set()
    for _, lat, lon, _ in stations:
        need |= tiles_for(buffer_polygon(lat, lon, max(BUFFER_RADII_M)).bounds)
    tile_dir.mkdir(parents=True, exist_ok=True)
    for tile in sorted(need):
        path = tile_dir / NAME.format(tile)
        if path.exists():
            print(f"have {path.name}")
            continue
        print(f"downloading {path.name} ...")
        part = path.with_suffix(".part")  # a broken download never looks finished
        urllib.request.urlretrieve(URL.format(tile), part)
        part.rename(path)


def load(con, stations, tile_dir: Path) -> int:
    rows = []
    for i, (sid, lat, lon, district) in enumerate(stations, 1):
        values = {f"lu_{g}_{r}m": v for r in BUFFER_RADII_M
                  for g, v in shares(lat, lon, r, tile_dir).items()}
        rows.append(build_spatial_context(sid, lat, lon, district, buffer_shares=values))
        if i % 25 == 0 or i == len(stations):
            print(f"computed {i}/{len(stations)}")
    return fill_station_context(con, rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("command", choices=["download", "load"])
    parser.add_argument("--tiles", type=Path, default=TILE_DIR)
    args = parser.parse_args()
    load_dotenv()
    with psycopg.connect(os.environ["DATABASE_URL"]) as con:  # commits only if no error
        stations = usable_stations(con)
        if args.command == "download":
            download(stations, args.tiles)
        else:
            print(f"station_context rows written: {load(con, stations, args.tiles)}")


if __name__ == "__main__":
    main()
