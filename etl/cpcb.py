"""CPCB station master, event files and rainfall: read, check, convert. No database here.

Owner: Member 1 (data/DB)
"""
from collections import Counter
from datetime import date

import pandas as pd

from etl.rules import (CPCB_NUMERIC_COLUMNS, CPCB_PARAMS, PARAMS, RAIN, clean_value,
                       to_float)

CPCB_SOURCE = "cpcb_event"
KEY_COLUMNS = ("station_id", "sample_date")


class LoadError(Exception):
    pass


class DuplicatesFound(LoadError):
    def __init__(self, label, frame):
        super().__init__(f"{label}: {len(frame)} rows share a key. Nothing was written.")
        self.frame = frame


# ---------- reading ----------

def read_table(path, required):
    """Read a comma or tab separated file as text. Nothing is converted or filled here."""
    with open(path, encoding="utf-8-sig") as f:
        header = f.readline()
    sep = "\t" if header.count("\t") > header.count(",") else ","
    df = pd.read_csv(path, sep=sep, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    df.columns = [c.strip() for c in df.columns]
    for column in [c for c in df.columns if c.startswith("Unnamed:")]:
        if (df[column].str.strip() != "").any():
            raise LoadError(f"{path}: column without a header contains data ({column})")
        df = df.drop(columns=column)
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise LoadError(f"{path}: missing columns {missing}")
    return df.apply(lambda s: s.str.strip())


def read_events(path, extra=()):
    required = ["event_id", *KEY_COLUMNS, "year"]
    required += [spec[0] for spec in CPCB_PARAMS.values() if spec]
    return read_table(path, required + list(extra))


# ---------- duplicates and file merging ----------

def find_duplicates(df, columns):
    """All rows (not just the second copy) that share the given columns."""
    filled = (df[list(columns)] != "").all(axis=1)
    return df[filled & df.duplicated(list(columns), keep=False)].sort_values(list(columns))


def require_unique(df, label):
    if (df["event_id"] == "").any():
        raise LoadError(f"{label}: some rows have no event_id")
    for columns in (KEY_COLUMNS, ("event_id",)):
        dup = find_duplicates(df, columns)
        if len(dup):
            raise DuplicatesFound(f"{label} on {'+'.join(columns)}", dup)


def merge_events(base, rain, log):
    """Union of the two event files, matched on event_id. Returns a list of row dicts.

    A value present in only one file is used and logged. Two different non-blank
    measurements for the same event stop the load: the loader must not pick one.
    """
    require_unique(base, "events file")
    if rain is None:
        return [dict(r, _row=i + 2, _file="events") for i, r in enumerate(base.to_dict("records"))]
    require_unique(rain, "rainfall file")
    base_rows = {r["event_id"]: (i + 2, r) for i, r in enumerate(base.to_dict("records"))}
    measured = [spec[0] for spec in CPCB_PARAMS.values() if spec]
    merged, conflicts, differing = [], [], Counter()
    for i, row in enumerate(rain.to_dict("records")):
        key = row["event_id"]
        row.update(_row=i + 2, _file="rain")
        if key not in base_rows:
            log.add("rain", i + 2, key, "ONLY_IN_RAIN_FILE", "warning")
        else:
            _, other = base_rows.pop(key)
            for column in (c for c in other if c in row and other[c] != row[c]):
                a, b = other[column], row[column]
                (x, x_ok), (y, y_ok) = to_float(a), to_float(b)
                if x is not None and y is not None and x == y:
                    continue
                differing[column] += 1
                if column in KEY_COLUMNS or (column in measured and a and b):
                    conflicts.append((key, column, a, b))
                elif column in measured:
                    row[column] = a or b
                    log.add("rain", i + 2, key, "VALUE_IN_ONE_FILE_ONLY", "warning", column,
                            f"events={a!r} rain={b!r}")
        merged.append(row)
    if conflicts:
        shown = "\n".join(f"  {k} {c}: events={a!r} rain={b!r}" for k, c, a, b in conflicts[:20])
        raise LoadError(f"{len(conflicts)} conflicting values between the two event files:\n{shown}")
    for key, (number, row) in base_rows.items():
        log.add("events", number, key, "ONLY_IN_EVENTS_FILE", "warning")
        merged.append(dict(row, _row=number, _file="events"))
    require_unique(pd.DataFrame(merged).fillna(""), "the two event files combined")
    for column, n in differing.items():
        log.add("rain", "", "", "FILES_DIFFER", "warning", column, f"{n} rows")
    return merged


# ---------- CPCB stations, events, rainfall ----------

def build_stations(df, log):
    dup = find_duplicates(df, ("station_id",))
    if len(dup):
        raise DuplicatesFound("station master on station_id", dup)
    stations = {}
    for i, r in enumerate(df.to_dict("records")):
        key, row = r["station_id"], i + 2
        if not key or not r["station_name"]:
            log.add("stations", row, key, "MISSING_ID_OR_NAME", "row_rejected")
            continue
        coords = {}
        for column, source, limit in (("lat", "latitude", 90), ("lon", "longitude", 180)):
            value, ok = to_float(r[source])
            if not ok or (value is not None and abs(value) > limit):
                log.add("stations", row, key, "BAD_COORDINATE", "value_blanked", column, r[source])
                value = None
            coords[column] = value
        stations[key] = {"station_id": key, "name": r["station_name"],
                         "state": r["state"] or None, "district": r["district"] or None,
                         "basin": None, **coords}   # the master has no basin column
    return stations


def _check_against_source(row, station, log):
    """Warnings only: places where the file disagrees with itself or with the master."""
    file, number, key = row["_file"], row["_row"], row["event_id"]
    for column, source in (("lat", "latitude"), ("lon", "longitude")):
        value, _ = to_float(row.get(source))
        if value is not None and station[column] is not None and abs(value - station[column]) > 1e-5:
            log.add(file, number, key, "COORD_DIFFERS_FROM_MASTER", "warning", column, row[source])
    claimed, _ = to_float(row.get("n_numeric_params"))
    if claimed is not None and all(c in row for c in CPCB_NUMERIC_COLUMNS):
        filled = sum(row[c] != "" for c in CPCB_NUMERIC_COLUMNS)
        if filled != claimed:
            log.add(file, number, key, "PARAM_COUNT_MISMATCH", "warning", "n_numeric_params",
                    f"file says {row['n_numeric_params']}, columns filled {filled}")
    if row.get("suspicious_value_flag", "none") not in ("", "none"):
        log.add(file, number, key, "SOURCE_FLAGGED_SUSPICIOUS", "warning",
                "suspicious_value_flag", row.get("flag_detail", ""))


def build_events(rows, stations, log):
    """Return (samples, rain) where rain maps (station_id, sample_date) -> context values."""
    samples, rain, seen = [], {}, {}
    for r in rows:
        file, number, key = r["_file"], r["_row"], r["event_id"]
        reject = lambda rule, column="", raw="": log.add(
            file, number, key, rule, "row_rejected", column, raw)
        if r["station_id"] not in stations:
            reject("UNKNOWN_STATION", "station_id", r["station_id"])
            continue
        try:
            day = date.fromisoformat(r["sample_date"])
        except ValueError:
            reject("BAD_DATE", "sample_date", r["sample_date"])
            continue
        if day > date.today():
            reject("DATE_IN_FUTURE", "sample_date", r["sample_date"])
            continue
        year, _ = to_float(r["year"])
        if year != day.year:
            reject("YEAR_MISMATCH", "year", r["year"])
            continue
        if (r["station_id"], day) in seen:      # same day written two different ways
            pair = pd.DataFrame([seen[(r["station_id"], day)], r])
            raise DuplicatesFound("events on station_id+date", pair)
        seen[(r["station_id"], day)] = r
        _check_against_source(r, stations[r["station_id"]], log)
        sample = {"station_id": r["station_id"], "sample_date": day, "year": day.year,
                  "stat": "inst", "source": CPCB_SOURCE}
        for column, spec in CPCB_PARAMS.items():
            sample[column] = None if spec is None else clean_value(
                r[spec[0]], column, spec[2], log, file, number, key)
        if all(sample[c] is None for c in PARAMS):
            log.add(file, number, key, "NO_PARAMETER_VALUES", "warning")
        samples.append(sample)
        if "rainfall_7d" in r:
            context = _rain_values(r, log)
            if any(v is not None for v in context.values()):
                rain[(sample["station_id"], day)] = context
    return samples, rain


def _rain_values(r, log):
    file, number, key = r["_file"], r["_row"], r["event_id"]
    out = {}
    for column, (source, flag) in RAIN.items():
        value = clean_value(r[source], column, 1.0, log, file, number, key)
        if value is not None and to_float(r[flag])[0] != 1:
            log.add(file, number, key, "RAIN_WINDOW_INCOMPLETE", "value_blanked", column, r[source])
            value = None
        out[column] = value
    present = [v for v in out.values() if v is not None]   # in order 7d, 30d, 90d
    if any(a > b + 1e-6 for a, b in zip(present, present[1:])):
        log.add(file, number, key, "RAIN_WINDOWS_DECREASE", "value_blanked", "rain_*", str(out))
        out = dict.fromkeys(RAIN)
    return out


def compare_with_master(samples, master, log):
    counts = Counter(s["station_id"] for s in samples)
    for r in master.to_dict("records"):
        expected, _ = to_float(r.get("n_events"))
        if expected is not None and counts[r["station_id"]] != expected:
            log.add("stations", "", r["station_id"], "EVENT_COUNT_DIFFERS_FROM_MASTER", "warning",
                    "n_events", f"master {r['n_events']}, loadable {counts[r['station_id']]}")
