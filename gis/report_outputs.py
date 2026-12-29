"""Produce every GIS number, table and figure used in the report.

Run from the repository folder, with DATABASE_URL set:
    python -m gis.report_outputs
Writes to data/gis_outputs/ (git-ignored). Reads the database; changes nothing.
"""

from __future__ import annotations

import csv
import math
import os
from collections import Counter
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

from gis.hotspots import (  # noqa: E402
    _is_poor_station,
    district_hotspot_summary,
    load_station_hotspot_inputs,
    local_getis_ord_gi_star,
)


def max_possible_z(n: int, n_poor: int, k: int) -> float:
    """Gi* z when a station and all k neighbours are poor (the highest it can be)."""
    p, w = n_poor / n, k + 1
    return w * (1 - p) / (math.sqrt(p * (1 - p)) * math.sqrt((n * w - w * w) / (n - 1)))


def exact_chance(n: int, n_good: int, m: int, x: int) -> float:
    """Chance of at least x not-poor stations among m drawn at random from all n."""
    return sum(math.comb(n_good, i) * math.comb(n - n_good, m - i) for i in range(x, m + 1)) / math.comb(n, m)


def main() -> None:
    load_dotenv()
    stations = load_station_hotspot_inputs(os.environ["DATABASE_URL"])
    out = Path("data/gis_outputs")
    out.mkdir(parents=True, exist_ok=True)

    n = len(stations)
    n_poor = sum(_is_poor_station(s) for s in stations)
    n_good = n - n_poor
    print(f"stations with a WQI: {n}; median WQI > 50: {n_poor} ({n_poor / n:.1%}); <= 50: {n_good}")

    districts = district_hotspot_summary(stations)
    big = [d for d in districts if not d.low_sample_flag]
    print(f"districts: {len(districts)}; with >= 3 stations: {len(big)}; "
          f"of those, every station poor: {sum(d.n_poor == d.n_stations for d in big)}")
    print("interval entirely below the statewide share:",
          [d.district for d in big if d.ci_high < n_poor / n])
    print("interval entirely above the statewide share:",
          [d.district for d in big if d.ci_low > n_poor / n])

    for k in (3, 5, 8):
        result = local_getis_ord_gi_star(stations, k=k)
        cold = [r for r in result if r.gi_star_z <= -1.96]
        print(f"Gi* k={k}: hot={sum(r.is_hotspot_candidate for r in result)} cold={len(cold)} "
              f"highest possible z={max_possible_z(n, n_poor, k):.3f} "
              f"cold by district={Counter(r.district for r in cold).most_common()}")

    # Exact check of the k=5 cold spots, corrected for testing every station (Benjamini-Hochberg).
    by_id = {s["station_id"]: s for s in stations}
    result = local_getis_ord_gi_star(stations, k=5)
    p = math.sqrt(n_good / n * n_poor / n * (n * 6 - 36) / (n - 1))
    chances = []
    for r in result:
        good_in_six = round(6 * n_good / n - r.gi_star_z * p)  # inverts the Gi* formula
        chances.append(exact_chance(n, n_good, 6, good_in_six))
    passed = max((i for i, c in enumerate(sorted(chances), 1) if c <= 0.05 * i / n), default=0)
    print(f"exact test, k=5: smallest chance={min(chances):.5f}; pass after correction={passed}")
    cold5 = {r.station_id for r in result if r.gi_star_z <= -1.96}

    with open(out / "district_summary.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["district", "n_stations", "n_poor", "poor_share", "ci_low", "ci_high",
                    "median_station_wqi", "low_sample"])
        for d in districts:
            w.writerow([d.district, d.n_stations, d.n_poor, round(d.poor_share, 4),
                        round(d.ci_low, 4), round(d.ci_high, 4), round(d.median_wqi, 2), d.low_sample_flag])
    with open(out / "station_gi_star.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["station_id", "district", "is_poor", "gi_star_z_k5"])
        for r in result:
            w.writerow([r.station_id, r.district, r.is_poor, round(r.gi_star_z, 3)])

    fig, ax = plt.subplots(figsize=(10, 6.2), dpi=180)
    for flag, colour, marker, text in ((True, "#d55e00", "o", f"Median WQI > 50 (n={n_poor})"),
                                       (False, "#0072b2", "s", f"Median WQI <= 50 (n={n_good})")):
        group = [s for s in stations if _is_poor_station(s) == flag]
        ax.scatter([s["lon"] for s in group], [s["lat"] for s in group], s=22, c=colour, marker=marker, label=text)
    ax.scatter([by_id[i]["lon"] for i in cold5], [by_id[i]["lat"] for i in cold5], s=110,
               facecolors="none", edgecolors="black", label=f"Gi* cold candidate, k=5 (n={len(cold5)})")
    ax.set_aspect(1 / math.cos(math.radians(23.5)))
    ax.set_xlabel("Longitude")
    ax.set_ylabel("Latitude")
    ax.set_title(f"CPCB stations with a WQI, Madhya Pradesh, 2018-2021 (n={n})\n"
                 "Association. Station positions only, no boundary layer.")
    ax.legend(loc="upper left", bbox_to_anchor=(1.01, 1), fontsize=8)
    fig.savefig(out / "fig1_station_map.png", bbox_inches="tight")

    order = sorted(big, key=lambda d: (d.poor_share, d.n_stations))
    fig, ax = plt.subplots(figsize=(8, 8), dpi=180)
    y = range(len(order))
    ax.errorbar([d.poor_share for d in order], y,
                xerr=[[max(0, d.poor_share - d.ci_low) for d in order],
                      [max(0, d.ci_high - d.poor_share) for d in order]],
                fmt="o", color="#0072b2", capsize=2)
    ax.axvline(n_poor / n, ls="--", color="grey", label=f"All stations: {n_poor / n:.1%}")
    ax.set_yticks(list(y), [f"{d.district.title()} ({d.n_poor}/{d.n_stations})" for d in order], fontsize=8)
    ax.set_xlim(0, 1.02)
    ax.set_xlabel("Share of stations with median WQI > 50 (Wilson 95% CI)")
    ax.set_title(f"Districts with at least 3 stations (n={len(order)}). Association.")
    ax.legend(loc="lower left")
    fig.tight_layout()
    fig.savefig(out / "fig2_district_shares.png")
    print(f"wrote 2 CSV files and 2 figures to {out}/")


if __name__ == "__main__":
    main()