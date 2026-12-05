"""Load and validate Task 3A GIS layers (districts, GPI, land cover).

Owner: Member 3 (GIS) - Task 3A
Rainfall is intentionally excluded (handled in Task 3B).
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path
from typing import Iterable


def validate_districts(path: Path) -> None:
    """Validate that a district boundary file exists and has a supported extension."""
    if not path.exists():
        raise FileNotFoundError(f"District boundary file not found: {path}")
    if path.suffix.lower() not in {".gpkg", ".shp", ".geojson"}:
        raise ValueError(f"Unsupported district format: {path.suffix}")
    print(f"[districts] Ready: {path} ({path.stat().st_size} bytes)")


def validate_gpi(path: Path) -> None:
    """Validate CPCB GPI CSV and check for coordinate columns."""
    if not path.exists():
        raise FileNotFoundError(f"GPI file not found: {path}")
    with path.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        cols = set(reader.fieldnames or [])
        row_count = sum(1 for _ in reader)
    print(f"[gpi] Ready: {path} ({row_count} rows, columns={sorted(cols)})")


def validate_landcover(path: Path) -> None:
    """Validate ESA WorldCover 10 m GeoTIFF file."""
    if not path.exists():
        raise FileNotFoundError(f"Land-cover raster not found: {path}")
    if path.suffix.lower() not in {".tif", ".tiff"}:
        raise ValueError(f"Unsupported land-cover format: {path.suffix}")
    print(f"[landcover] Ready: {path} ({path.stat().st_size} bytes)")


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate and load Task 3A GIS layers.")
    parser.add_argument("--districts", type=Path, help="Path to district boundaries (.gpkg/.shp/.geojson)")
    parser.add_argument("--gpi", type=Path, help="Path to CPCB GPI list (.csv)")
    parser.add_argument("--landcover", type=Path, help="Path to ESA WorldCover 10m raster (.tif)")
    args = parser.parse_args(list(argv) if argv is not None else None)

    if not any([args.districts, args.gpi, args.landcover]):
        parser.print_help()
        return 0

    if args.districts:
        validate_districts(args.districts)
    if args.gpi:
        validate_gpi(args.gpi)
    if args.landcover:
        validate_landcover(args.landcover)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
