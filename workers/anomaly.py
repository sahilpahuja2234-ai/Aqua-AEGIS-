"""Detection rules as plain functions: no database, so each one can be tested by hand.

A "reading" is a dict with ts_device, quality_flags and the four parameter columns.
All lists are for ONE device, sorted by ts_device. Report sections 7.3 and 9.6.
"""
from bisect import bisect_left, bisect_right
from datetime import timedelta
from statistics import fmean, median

from aqua import config


def usable(reading, column, exclude=("FAULT", "NO_CAL")):
    """Is this parameter's value there, and free of the listed flags?"""
    tag = config.MONITOR_PARAMETERS[column]
    return reading[column] is not None and not any(
        f"{prefix}_{tag}" in reading["quality_flags"] for prefix in exclude)


def consecutive(a, b):
    return (b["ts_device"] - a["ts_device"]).total_seconds() <= config.MAX_GAP_S


def stuck_runs(readings, column):
    """Runs of at least STUCK_COUNT identical values, as lists of indexes."""
    runs, run = [], []
    for i, r in enumerate(readings):
        if run and usable(r, column) and consecutive(readings[run[-1]], r) \
                and r[column] == readings[run[-1]][column]:
            run.append(i)
            continue
        if len(run) >= config.STUCK_COUNT:
            runs.append(run)
        run = [i] if usable(r, column) else []
    if len(run) >= config.STUCK_COUNT:
        runs.append(run)
    return runs


def rate_jumps(readings, column, limit):
    """[(index, change)] where the change from the previous reading is larger than the limit."""
    if limit is None:
        return []
    jumps = []
    for i in range(1, len(readings)):
        a, b = readings[i - 1], readings[i]
        if usable(a, column) and usable(b, column) and consecutive(a, b):
            change = b[column] - a[column]
            if abs(change) > limit:
                jumps.append((i, change))
    return jumps


def robust_z(x, baseline, floor=None):
    """(z, how the spread was measured), or (None, reason) if x cannot be scored.

    Normal case: z = 0.6745 (x - median) / MAD (report 9.6), i.e. spread = MAD / 0.6745.
    MAD = 0 (more than half the baseline is one value): use 1.253314 x mean absolute deviation
    (the usual fallback for this "modified z-score"). A completely flat baseline has no spread
    at all: it is scored only if a bench-measured floor is configured (STUCK covers flatlines).
    """
    mid = median(baseline)
    deviations = [abs(v - mid) for v in baseline]
    mad = median(deviations)
    if mad > 0:
        spread, how = mad / 0.6745, "mad"
    else:
        spread, how = 1.253314 * fmean(deviations), "mean_abs_dev"
    if floor is not None and floor > spread:
        spread, how = floor, "floor"
    if spread <= 0:
        return None, "flat_baseline"
    return (x - mid) / spread, how


def zscore_flags(readings, column, floor=None, in_maintenance=lambda ts: False):
    """[(first index, third index, z, how)] for each reading that completes 3 in a row.

    The baseline for a reading at time t is every clean reading from t-60 min to t-5 min.
    Readings taken during maintenance never enter a baseline (a lifted probe is not "normal").
    """
    times = [r["ts_device"] for r in readings]
    clean = [usable(r, column, config.Z_EXCLUDE_FLAGS) for r in readings]
    in_base = [ok and not in_maintenance(r["ts_device"]) for ok, r in zip(clean, readings)]
    hits, run = [], []
    for i, r in enumerate(readings):
        z = how = None
        if clean[i]:
            lo = bisect_left(times, times[i] - timedelta(minutes=config.Z_WINDOW_MIN))
            hi = bisect_right(times, times[i] - timedelta(minutes=config.Z_EXCLUDE_MIN))
            base = [readings[j][column] for j in range(lo, hi) if in_base[j]]
            if len(base) >= config.Z_MIN_BASELINE:
                z, how = robust_z(r[column], base, floor)
        if z is None or abs(z) <= config.Z_THRESHOLD:
            run = []
            continue
        if run and not consecutive(readings[run[-1]], r):
            run = []
        run.append(i)
        if len(run) >= config.Z_CONSECUTIVE:
            hits.append((run[-config.Z_CONSECUTIVE], i, z, how))
    return hits


def limit_status(column, value):
    """Layer 1, for the dashboard: (status, label). A status only, never an event or alert.

    status: within | above_acceptable | outside | no_limit | no_value
    """
    if value is None:
        return "no_value", None
    if column == "ph":
        low, high = config.BIS_PH
        return ("within" if low <= value <= high else "outside"), "Measured (sensor)"
    if column == "turbidity_ntu":
        limits, label = config.BIS_TURBIDITY_NTU, "Measured (sensor)"
    elif column == "ec_us_cm_25c":              # no EC limit: compare the TDS estimate
        limits, label, value = config.BIS_TDS_MG_L, "Derived", value * config.TDS_FACTOR
    else:
        return "no_limit", None
    acceptable, permissible = limits
    if value <= acceptable:
        return "within", label
    return ("above_acceptable" if value <= permissible else "outside"), label
