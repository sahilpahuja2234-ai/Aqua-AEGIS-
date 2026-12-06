"""Audit the loaded samples, then compute the WQI for every sample and store it in wqi_result.

Owner: Member 2 (ML). Needs the data loaded first (python -m etl.load ...) and DATABASE_URL set.

  python -m ml.wqi_pipeline audit [--out data/load_report/wqi_audit.txt]   read-only report
  python -m ml.wqi_pipeline write --dry-run                                  counts, writes nothing
  python -m ml.wqi_pipeline write                                            fills wqi_result

Re-running `write` gives the same table. Only rows with status ok are stored; every other row is
counted in the printed summary and in the audit, never silently dropped.
"""
from __future__ import annotations

import argparse
import dataclasses
import os
import sys
from pathlib import Path

import pandas as pd

from aqua.wqi import BANDS, UNFIT, DEFAULT_METHOD, Cap, compute_wqi_frame

COLUMNS = ["sample_id", "station_id", "sample_date", "year", "stat", "source", "temp_c", "ph",
           "ec_us_cm", "do_mg_l", "bod_mg_l", "nitrate_mg_l", "fecal_coliform", "tds_mg_l",
           "turbidity_ntu"]
VALUE_COLUMNS = COLUMNS[6:]
BAND_ORDER = [name for _, name in BANDS] + [UNFIT]

UPSERT = ("INSERT INTO wqi_result (sample_id, wqi, band, params_used, method_version) "
          "VALUES (%s, %s, %s, %s, %s) "
          "ON CONFLICT (sample_id, method_version) DO UPDATE SET "
          "wqi = EXCLUDED.wqi, band = EXCLUDED.band, params_used = EXCLUDED.params_used")


def fetch_samples(con) -> pd.DataFrame:
    with con.cursor() as cur:
        cur.execute(f"SELECT {', '.join(COLUMNS)} FROM sample ORDER BY sample_id")
        return pd.DataFrame(cur.fetchall(), columns=COLUMNS)


# ---------- audit ----------

def _section(title, frame) -> list[str]:
    return ["", f"== {title}", frame.to_string() if len(frame) else "(none)"]


def audit_report(df: pd.DataFrame, method=DEFAULT_METHOD) -> str:
    lines = ["WQI AUDIT", f"method_version: {method.version}", f"rows in sample: {len(df)}"]
    if df.empty:
        return "\n".join(lines + ["", "No rows. Run python -m etl.load first."])

    d = pd.to_datetime(df["sample_date"], errors="coerce")
    overview = df.assign(_d=d).groupby("source").agg(
        rows=("sample_id", "size"), stations=("station_id", "nunique"),
        first_date=("_d", "min"), last_date=("_d", "max"),
        year_min=("year", "min"), year_max=("year", "max"))
    lines += _section("1. Rows, stations and dates per source", overview)
    lines += _section("2. Rows per statistic (inst = one sample, min/max = annual extremes)",
                      pd.crosstab(df["source"], df["stat"]))
    filled = df.groupby("source")[VALUE_COLUMNS].agg(lambda s: round(100 * s.notna().mean(), 1))
    lines += _section("3. Percent of rows filled, per column", filled)

    out = compute_wqi_frame(df, method)
    out["source"] = df["source"].to_numpy()
    lines += _section("4. What happened to each row (only ok rows get a WQI)",
                      pd.crosstab(out["source"], out["status"]))
    ok = out[out["status"] == "ok"].copy()
    ok["params"] = ok["params_used"].map("+".join)
    lines += _section("5. Parameters used by the scored rows", pd.crosstab(ok["source"], ok["params"]))
    lines += _section("6. Band counts (scored rows)",
                      pd.crosstab(ok["source"], ok["band"]).reindex(columns=BAND_ORDER, fill_value=0))

    variants = {"q cap 1000 (decided)": method,
                "q cap 100": dataclasses.replace(method, coliform_cap=Cap("q", 100.0)),
                "uncapped": dataclasses.replace(method, coliform_cap=Cap("none"))}
    bands, changed = {}, {}
    base = ok["band"].to_numpy()
    for name, m in variants.items():
        v = compute_wqi_frame(df.loc[out["status"] == "ok"], m)
        bands[name] = v["band"].value_counts().reindex(BAND_ORDER, fill_value=0)
        changed[name] = int((v["band"].to_numpy() != base).sum())
    sens = pd.DataFrame(bands).T
    sens["rows whose band differs from decided"] = pd.Series(changed)
    lines += _section("7. Coliform sensitivity: band counts if the coliform policy changed", sens)

    flags = pd.DataFrame({
        "DO above 14.6": df.groupby("source")["do_mg_l"].agg(lambda s: int((s > 14.6).sum())),
        "coliform above 5000": df.groupby("source")["fecal_coliform"].agg(lambda s: int((s > 5000).sum())),
        "BOD exactly 1.0": df.groupby("source")["bod_mg_l"].agg(lambda s: int((s == 1.0).sum())),
    })
    lines += _section("8. Values worth a look (counted, not changed)", flags)
    return "\n".join(lines)


# ---------- write ----------

def write_results(con, method=DEFAULT_METHOD, dry_run=False) -> dict:
    """Compute the WQI for every sample and make wqi_result match it for this method_version."""
    df = fetch_samples(con)
    out = compute_wqi_frame(df, method)
    ok = out[out["status"] == "ok"]
    rows = [(int(r.sample_id), float(r.wqi), r.band, list(r.params_used), r.method_version)
            for r in ok.itertuples()]
    result = {"method_version": method.version, "samples": len(df), "scored": len(rows),
              "skipped": out.loc[out["status"] != "ok", "status"].value_counts().to_dict(),
              "removed_stale": 0}
    if dry_run:
        return result
    with con.cursor() as cur:
        if rows:
            cur.executemany(UPSERT, rows)
        # a sample that no longer scores (data changed) must not keep an old result
        cur.execute("DELETE FROM wqi_result WHERE method_version = %s AND sample_id <> ALL(%s::bigint[])",
                    (method.version, [r[0] for r in rows]))
        result["removed_stale"] = cur.rowcount
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["audit", "write"])
    ap.add_argument("--out", help="audit: also save the report to this file")
    ap.add_argument("--dry-run", action="store_true", help="write: count only, change nothing")
    args = ap.parse_args(argv)
    url = os.environ.get("DATABASE_URL")
    if not url:
        print("Set DATABASE_URL first.", file=sys.stderr)
        return 1
    import psycopg
    with psycopg.connect(url) as con:           # commits on success, rolls back on error
        if args.command == "audit":
            text = audit_report(fetch_samples(con))
            print(text)
            if args.out:
                Path(args.out).parent.mkdir(parents=True, exist_ok=True)
                Path(args.out).write_text(text + "\n", encoding="utf-8")
        else:
            result = write_results(con, dry_run=args.dry_run)
            print(("DRY RUN, nothing written: " if args.dry_run else "Written: ") + str(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
