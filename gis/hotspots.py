"""Hotspot analysis and poor-station context summary.

Owner: Member 3 (GIS)

Methodological note (n = 243 stations across Madhya Pradesh):
- Primary: District-level share of poor stations (n_poor / n_total) with
  Wilson 95% confidence intervals and a low-sample flag (n_total < 3).
  At ~243 stations across ~52-55 districts, station spacing is sparse and
  uneven, so reporting exact counts and shares is more honest than claiming
  statistically significant spatial clusters.
- Secondary (exploratory): Local Getis-Ord Gi* using k-nearest neighbours in
  UTM metres, labelled as Association with station counts and a limitation note.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from gis.context import utm_distance_m

POOR_BANDS = {"Poor", "Very Poor", "Unfit"}

LIMITATION_NOTE = (
    "Hotspot note (Association): At n=243 stations across Madhya Pradesh, "
    "district poor-station shares with Wilson 95% CIs are the primary view; "
    "districts with <3 stations are flagged as low-sample. Local Getis-Ord Gi* "
    "is exploratory only due to sparse, uneven station spacing."
)


@dataclass(frozen=True)
class DistrictHotspot:
    district: str
    n_stations: int
    n_poor: int
    poor_share: float
    ci_low: float
    ci_high: float
    median_wqi: float | None
    low_sample_flag: bool


@dataclass(frozen=True)
class StationHotspot:
    station_id: str
    district: str | None
    is_poor: bool
    gi_star_z: float
    is_hotspot_candidate: bool
    n_neighbors: int


def wilson_interval(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Return (low, high) Wilson score confidence interval for proportion k/n."""
    if n <= 0:
        return 0.0, 0.0
    p = k / n
    z2 = z * z
    denom = 1.0 + z2 / n
    center = (p + z2 / (2.0 * n)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * n)) / n)) / denom
    return max(0.0, center - half), min(1.0, center + half)


def _median(values: Sequence[float]) -> float | None:
    if not values:
        return None
    s = sorted(values)
    m = len(s)
    mid = m // 2
    if m % 2 == 1:
        return float(s[mid])
    return float((s[mid - 1] + s[mid]) / 2.0)


def _is_poor_station(row: Mapping[str, Any]) -> bool:
    if "is_poor" in row and row["is_poor"] is not None:
        return bool(row["is_poor"])
    band = row.get("band")
    if band is not None:
        return str(band) in POOR_BANDS
    wqi = row.get("wqi")
    if wqi is not None:
        return float(wqi) > 50.0
    return False


def district_hotspot_summary(
    stations: Sequence[Mapping[str, Any]],
    min_stations: int = 3,
) -> list[DistrictHotspot]:
    """Compute district-level poor-station share with Wilson 95% CIs.

    Each station mapping should have:
    - district (str | None)
    - is_poor (bool) OR band (str) OR wqi (float)
    """
    grouped: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for st in stations:
        dist = st.get("district") or "Unknown"
        grouped[str(dist)].append(st)

    results: list[DistrictHotspot] = []
    for dist, rows in grouped.items():
        n = len(rows)
        n_poor = sum(1 for r in rows if _is_poor_station(r))
        share = n_poor / n if n > 0 else 0.0
        lo, hi = wilson_interval(n_poor, n)
        wqis = [float(r["wqi"]) for r in rows if r.get("wqi") is not None]
        results.append(
            DistrictHotspot(
                district=dist,
                n_stations=n,
                n_poor=n_poor,
                poor_share=share,
                ci_low=lo,
                ci_high=hi,
                median_wqi=_median(wqis),
                low_sample_flag=(n < min_stations),
            )
        )

    results.sort(key=lambda r: (r.poor_share, r.n_poor, r.n_stations), reverse=True)
    return results


def local_getis_ord_gi_star(
    stations: Sequence[Mapping[str, Any]],
    k: int = 5,
    z_threshold: float = 1.96,
) -> list[StationHotspot]:
    """Exploratory local Getis-Ord Gi* using k-nearest neighbours in UTM metres.

    Each station mapping must have: station_id, lat, lon, and (is_poor|band|wqi).
    """
    n = len(stations)
    if n < 3:
        return []

    k_eff = min(k, n - 1)
    vals = [1.0 if _is_poor_station(s) else 0.0 for s in stations]
    mean_x = sum(vals) / n
    var_x = sum((v - mean_x) ** 2 for v in vals) / n
    sd_x = math.sqrt(var_x)

    out: list[StationHotspot] = []
    for i, si in enumerate(stations):
        dists: list[tuple[float, int]] = []
        for j, sj in enumerate(stations):
            if i == j:
                continue
            d = utm_distance_m(
                float(si["lat"]), float(si["lon"]),
                float(sj["lat"]), float(sj["lon"]),
            )
            dists.append((d, j))
        dists.sort(key=lambda t: t[0])
        nbr_idx = [idx for _, idx in dists[:k_eff]]

        # Gi* includes the focal station i with weight 1.0
        w_sum = 1.0 + len(nbr_idx)
        sum_wx = vals[i] + sum(vals[j] for j in nbr_idx)
        sum_w2 = w_sum  # binary weights (1.0)

        if sd_x == 0.0 or n <= 1:
            z = 0.0
        else:
            denom = sd_x * math.sqrt((n * sum_w2 - w_sum * w_sum) / (n - 1))
            z = (sum_wx - mean_x * w_sum) / denom if denom > 0 else 0.0

        out.append(
            StationHotspot(
                station_id=str(si["station_id"]),
                district=si.get("district"),
                is_poor=bool(vals[i]),
                gi_star_z=z,
                is_hotspot_candidate=(z >= z_threshold),
                n_neighbors=len(nbr_idx),
            )
        )
    return out


def summarize_poor_station_context(
    stations: Sequence[Mapping[str, Any]],
    landuse_cols: Sequence[str] = (
        "lu_urban_1km",
        "lu_crop_1km",
        "lu_forest_1km",
        "lu_water_1km",
        "lu_other_1km",
    ),
    source_cols: Sequence[str] = ("dist_gpi_m", "dist_sewage_m"),
) -> dict[str, Any]:
    """Summarize land-use shares and source proximity for poor vs non-poor stations.

    All outputs are descriptive associations (label: Association).
    """
    poor_rows = [s for s in stations if _is_poor_station(s)]
    non_poor_rows = [s for s in stations if not _is_poor_station(s)]

    def _group_stats(rows: Sequence[Mapping[str, Any]], cols: Sequence[str]) -> dict[str, float | None]:
        stats: dict[str, float | None] = {}
        for col in cols:
            vals = [float(r[col]) for r in rows if r.get(col) is not None]
            stats[col] = sum(vals) / len(vals) if vals else None
        return stats

    return {
        "n_total": len(stations),
        "n_poor": len(poor_rows),
        "n_non_poor": len(non_poor_rows),
        "poor_landuse_mean": _group_stats(poor_rows, landuse_cols),
        "non_poor_landuse_mean": _group_stats(non_poor_rows, landuse_cols),
        "poor_source_dist_mean_m": _group_stats(poor_rows, source_cols),
        "non_poor_source_dist_mean_m": _group_stats(non_poor_rows, source_cols),
    }


def load_station_hotspot_inputs(dsn: str) -> list[dict[str, Any]]:
    """Load station coordinates, latest/median WQI, and GIS context from PostgreSQL."""
    import psycopg
    from psycopg.rows import dict_row

    sql = """
    SELECT
        st.station_id,
        st.district,
        st.lat,
        st.lon,
        sc.lu_urban_1km,
        sc.lu_crop_1km,
        sc.lu_forest_1km,
        sc.lu_water_1km,
        sc.lu_other_1km,
        sc.dist_gpi_m,
        sc.dist_sewage_m,
        PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY w.wqi) AS wqi
    FROM station st
    JOIN sample s ON s.station_id = st.station_id
    JOIN wqi_result w ON w.sample_id = s.sample_id
    LEFT JOIN station_context sc ON sc.station_id = st.station_id
    WHERE st.lat IS NOT NULL AND st.lon IS NOT NULL
    GROUP BY
        st.station_id, st.district, st.lat, st.lon,
        sc.lu_urban_1km, sc.lu_crop_1km, sc.lu_forest_1km,
        sc.lu_water_1km, sc.lu_other_1km, sc.dist_gpi_m, sc.dist_sewage_m
    """
    with psycopg.connect(dsn, row_factory=dict_row) as con:
        return [dict(r) for r in con.execute(sql).fetchall()]


def run_hotspot_analysis(dsn: str) -> dict[str, Any]:
    """Run full hotspot + poor-station context summary against PostgreSQL."""
    stations = load_station_hotspot_inputs(dsn)
    return {
        "n_stations": len(stations),
        "n_poor": sum(1 for s in stations if _is_poor_station(s)),
        "districts": district_hotspot_summary(stations),
        "gi_star": local_getis_ord_gi_star(stations),
        "context_summary": summarize_poor_station_context(stations),
        "limitation_note": LIMITATION_NOTE,
    }
