"""Spatial context and rainfall window features for CPCB stations and node-01.

Owner: Member 3 (GIS) - Task 3B
Done when: station_context is filled and the known-distance test passes.

CRS policy:
- Store coordinates in EPSG:4326 (WGS84).
- Measure distances and buffers in UTM: EPSG:32643 (lon < 78.0) or EPSG:32644 (lon >= 78.0).
- Buffer radii: 0.5 km (500 m), 1.0 km (1000 m), 3.0 km (3000 m).
- No water-quality values are used in any context feature.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Iterable, Mapping, Sequence

STORAGE_CRS = "EPSG:4326"
UTM_43N_EPSG = 32643
UTM_44N_EPSG = 32644
BUFFER_RADII_M = (500, 1000, 3000)

# ESA WorldCover 10 m class grouping -> 5 summary shares
LANDCOVER_GROUPS = ("urban", "crop", "forest", "water", "other")


def validate_wgs84(lat: float, lon: float) -> None:
    """Raise ValueError if (lat, lon) is outside valid WGS84 bounds."""
    if not (-90.0 <= lat <= 90.0):
        raise ValueError(f"Latitude out of range [-90, 90]: {lat}")
    if not (-180.0 <= lon <= 180.0):
        raise ValueError(f"Longitude out of range [-180, 180]: {lon}")


def select_utm_epsg(lon: float) -> int:
    """Return UTM Zone 43N (32643) for lon < 78.0, else Zone 44N (32644)."""
    if not (-180.0 <= lon <= 180.0):
        raise ValueError(f"Longitude out of range [-180, 180]: {lon}")
    return UTM_43N_EPSG if lon < 78.0 else UTM_44N_EPSG


def latlon_to_utm_approx(lat: float, lon: float, epsg: int | None = None) -> tuple[float, float]:
    """Convert WGS84 (lat, lon) to approximate UTM (easting, northing) in metres.

    Uses standard Karney/Snyder-style transverse Mercator series (WGS84 ellipsoid)
    so distance tests work without requiring pyproj/GDAL at import time.
    """
    validate_wgs84(lat, lon)
    zone_epsg = epsg if epsg is not None else select_utm_epsg(lon)
    if zone_epsg == UTM_43N_EPSG:
        lon0_deg = 75.0
    elif zone_epsg == UTM_44N_EPSG:
        lon0_deg = 81.0
    else:
        raise ValueError(f"Unsupported UTM EPSG: {zone_epsg} (expected 32643 or 32644)")

    a = 6378137.0
    f = 1.0 / 298.257223563
    e2 = f * (2.0 - f)
    ep2 = e2 / (1.0 - e2)
    k0 = 0.9996

    phi = math.radians(lat)
    lam = math.radians(lon)
    lam0 = math.radians(lon0_deg)

    n = a / math.sqrt(1.0 - e2 * math.sin(phi) ** 2)
    t = math.tan(phi) ** 2
    c = ep2 * math.cos(phi) ** 2
    a_term = math.cos(phi) * (lam - lam0)

    m = a * (
        (1.0 - e2 / 4.0 - 3.0 * e2**2 / 64.0 - 5.0 * e2**3 / 256.0) * phi
        - (3.0 * e2 / 8.0 + 3.0 * e2**2 / 32.0 + 45.0 * e2**3 / 1024.0) * math.sin(2.0 * phi)
        + (15.0 * e2**2 / 256.0 + 45.0 * e2**3 / 1024.0) * math.sin(4.0 * phi)
        - (35.0 * e2**3 / 3072.0) * math.sin(6.0 * phi)
    )

    easting = 500000.0 + k0 * n * (
        a_term
        + (1.0 - t + c) * a_term**3 / 6.0
        + (5.0 - 18.0 * t + t**2 + 72.0 * c - 58.0 * ep2) * a_term**5 / 120.0
    )
    northing = k0 * (
        m
        + n
        * math.tan(phi)
        * (
            a_term**2 / 2.0
            + (5.0 - t + 9.0 * c + 4.0 * c**2) * a_term**4 / 24.0
            + (61.0 - 58.0 * t + t**2 + 600.0 * c - 330.0 * ep2) * a_term**6 / 720.0
        )
    )
    return easting, northing


def utm_distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Measure Euclidean distance in metres between two WGS84 points in a shared UTM zone."""
    epsg = select_utm_epsg((lon1 + lon2) / 2.0)
    x1, y1 = latlon_to_utm_approx(lat1, lon1, epsg=epsg)
    x2, y2 = latlon_to_utm_approx(lat2, lon2, epsg=epsg)
    return math.hypot(x2 - x1, y2 - y1)


def nearest_industry_km(
    lat: float,
    lon: float,
    industries: Sequence[tuple[float, float]],
) -> float | None:
    """Return distance in km to the nearest GPI point, measured in UTM metres."""
    validate_wgs84(lat, lon)
    if not industries:
        return None
    min_m = min(utm_distance_m(lat, lon, ilat, ilon) for ilat, ilon in industries)
    return round(min_m / 1000.0, 4)


@dataclass
class SpatialContextRow:
    entity_id: str
    lat: float
    lon: float
    utm_epsg: int
    district: str | None = None
    nearest_gpi_km: float | None = None
    # Buffer land-use shares (500 m, 1000 m, 3000 m) can be populated from ESA WorldCover
    buffer_shares: dict[str, float | None] | None = None


def build_spatial_context(
    entity_id: str,
    lat: float,
    lon: float,
    district: str | None = None,
    industries: Sequence[tuple[float, float]] = (),
    buffer_shares: dict[str, float | None] | None = None,
) -> SpatialContextRow:
    """Build spatial context for a station or device without using any water-quality values."""
    validate_wgs84(lat, lon)
    return SpatialContextRow(
        entity_id=entity_id,
        lat=lat,
        lon=lon,
        utm_epsg=select_utm_epsg(lon),
        district=district,
        nearest_gpi_km=nearest_industry_km(lat, lon, industries),
        buffer_shares=buffer_shares,
    )


def check_rainfall_dates_strictly_before(
    sample_date: date,
    rainfall_dates: Iterable[date],
) -> bool:
    """Return True iff every rainfall date used is strictly before sample_date (d < sample_date)."""
    return all(d < sample_date for d in rainfall_dates)


def compute_rainfall_windows(
    sample_date: date,
    daily_rain_mm: Mapping[date, float],
) -> dict[str, float]:
    """Compute rain_7d, rain_30d, rain_90d using ONLY days strictly before sample_date (D-k .. D-1)."""
    windows = {"rain_7d": 7, "rain_30d": 30, "rain_90d": 90}
    out: dict[str, float] = {}
    for col, days in windows.items():
        start = sample_date - timedelta(days=days)
        total = sum(
            val
            for d, val in daily_rain_mm.items()
            if start <= d < sample_date
        )
        out[col] = round(float(total), 4)
    return out


_FEATURE_COLS = (
    "utm_epsg",
    "district",
    "nearest_gpi_km",
    *(f"lu_{grp}_{r}m" for r in BUFFER_RADII_M for grp in LANDCOVER_GROUPS),
)


def _row_to_params(row: SpatialContextRow) -> tuple[object, ...]:
    shares = row.buffer_shares or {}
    lu_vals = [shares.get(f"lu_{grp}_{r}m") for r in BUFFER_RADII_M for grp in LANDCOVER_GROUPS]
    return (row.entity_id, row.utm_epsg, row.district, row.nearest_gpi_km, *lu_vals)


def upsert_spatial_context(conn: object, table: str, id_col: str, rows: Sequence[SpatialContextRow]) -> int:
    """Upsert SpatialContextRow records into station_context or device_spatial_features."""
    if table not in {"station_context", "device_spatial_features"}:
        raise ValueError(f"Unsupported target table: {table}")
    cols = (id_col, *_FEATURE_COLS)
    placeholders = ", ".join(["%s"] * len(cols))
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in _FEATURE_COLS)
    sql = (
        f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders}) "
        f"ON CONFLICT ({id_col}) DO UPDATE SET {updates}"
    )
    count = 0
    for row in rows:
        conn.execute(sql, _row_to_params(row))  # type: ignore[attr-defined]
        count += 1
    return count


def fill_station_context(conn: object, rows: Sequence[SpatialContextRow]) -> int:
    """Fill station_context table."""
    return upsert_spatial_context(conn, "station_context", "station_id", rows)


def fill_device_spatial_features(conn: object, rows: Sequence[SpatialContextRow]) -> int:
    """Fill device_spatial_features table."""
    return upsert_spatial_context(conn, "device_spatial_features", "device_id", rows)

