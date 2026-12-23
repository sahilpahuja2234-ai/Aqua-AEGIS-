"""Feature building shared by training (ml/train_live.py) and live inference (workers/inference.py).

Owner: Member 2 (ML). Both sides import from here, so they cannot drift apart.
Settings marked "our choice" are not from the report.
"""
from datetime import datetime, timedelta, timezone
from statistics import median

import pandas as pd
from sklearn.ensemble import IsolationForest

from aqua import config

# `sample` column (training) -> `sensor_reading` column (live). The only place they are paired.
LIVE_COLUMN = {"temp_c": "temp_c", "ph": "ph", "ec_us_cm": "ec_us_cm_25c",
               "turbidity_ntu": "turbidity_ntu"}
REQUIRED = ("ph", "ec_us_cm")
OPTIONAL = ("temp_c", "turbidity_ntu")
MIN_FILL = 0.5                  # our choice: optional feature must be filled in half the rows

WINDOW_MIN = 15                 # report 9.3
PERSIST_WINDOWS = 3             # report 9.3
MIN_READINGS = 8                # our choice: more than half of the 15 expected
GRACE_MIN = 2                   # our choice: wait for the monitor's flags before using a window
RANGE_PERCENTILES = (1, 99)     # report 9.4
ISO_CONTAMINATION = 0.01        # our choice: joint guard flags about 1% of TRAINING rows


def choose_features(df: pd.DataFrame):
    """(feature names, share filled per candidate). Order is fixed: temp, pH, EC, turbidity."""
    fill = {c: float(df[c].notna().mean()) for c in LIVE_COLUMN}
    missing = [c for c in REQUIRED if fill[c] == 0]
    if missing:
        raise ValueError(f"no values at all for {missing}: cannot train E2-live")
    return [c for c in LIVE_COLUMN if c in REQUIRED or fill[c] >= MIN_FILL], fill


def fit_guards(X: pd.DataFrame):
    """(ranges, isolation forest) from the training rows (complete, unscaled)."""
    lo, hi = (p / 100 for p in RANGE_PERCENTILES)
    ranges = {c: (float(X[c].quantile(lo)), float(X[c].quantile(hi))) for c in X.columns}
    iso = IsolationForest(contamination=ISO_CONTAMINATION, random_state=42).fit(X)
    return ranges, iso


def ood_reasons(values: dict, ranges: dict, iso) -> list:
    """Why this input is outside the training experience. Empty list = inside."""
    why = [f"range:{c}" for c, (lo, hi) in ranges.items() if not lo <= values[c] <= hi]
    if iso.predict(pd.DataFrame([values])[list(ranges)])[0] == -1:
        why.append("joint")
    return why


def window_start(ts: datetime) -> datetime:
    """Start of the fixed, non-overlapping 15-minute window that holds ts."""
    size = WINDOW_MIN * 60
    return datetime.fromtimestamp(int(ts.timestamp()) // size * size, tz=timezone.utc)


def blocking_flags(flags, features) -> list:
    """The quality flags that keep a reading out of the model.

    Every flag counts except one about a parameter the model does not use (its tag from
    config.MONITOR_PARAMETERS, e.g. NO_CAL_TURB when turbidity is not a feature): the node
    always sends turb_ntu = null (no NTU calibration, report V-G), so ingestion puts
    NO_CAL_TURB on every real reading. Flags that name no parameter (CAL_EXPIRED) always count.
    """
    used = {LIVE_COLUMN[f] for f in features}
    unused = [tag for column, tag in config.MONITOR_PARAMETERS.items() if column not in used]
    return [f for f in flags or () if not any(f.endswith("_" + tag) for tag in unused)]


def window_median(readings: list, features: list):
    """{feature: median} from unflagged readings of ONE window, or None if too few are complete."""
    full = [r for r in readings if all(r[LIVE_COLUMN[f]] is not None for f in features)]
    if len(full) < MIN_READINGS:
        return None
    return {f: float(median(r[LIVE_COLUMN[f]] for r in full)) for f in features}


def confirmed_changes(history: list) -> list:
    """history: [(window start, class or None)] in time order.
    Returns [(first window, last window, old class, new class)].

    A class is confirmed after PERSIST_WINDOWS adjacent windows agree. A gap or a None
    (out-of-range window) restarts the count. The first confirmed class is not a "change".
    """
    step = timedelta(minutes=WINDOW_MIN)
    current, run, changes = None, [], []
    for start, cls in history:
        if run and (cls != run[-1][1] or start - run[-1][0] != step):
            run = []
        if cls is None:
            continue
        run.append((start, cls))
        if len(run) >= PERSIST_WINDOWS and cls != current:
            if current is not None:
                changes.append((run[-PERSIST_WINDOWS][0], start, current, cls))
            current = cls
    return changes
