"""Optional layer 3 (report 9.6): Isolation Forest on 5-minute summaries. Off by default.

Features per 5-minute bin: mean pH, EC, turbidity, temperature and each mean's change from the
bin before. Fitted on the clean baseline, then used only on later bins. Needs scikit-learn.
"""
from datetime import datetime, timedelta, timezone
from statistics import fmean

from aqua import config
from workers.anomaly import usable

COLUMNS = list(config.MONITOR_PARAMETERS)


def features(readings):
    """[(bin start, [4 means + 4 changes])] for bins that have enough clean data."""
    size = config.ISOFOREST_BIN_MIN * 60
    bins = {}
    for r in readings:
        bins.setdefault(int(r["ts_device"].timestamp()) // size, []).append(r)
    means = {}
    for key, rows in bins.items():
        values = [[r[c] for r in rows if usable(r, c, config.Z_EXCLUDE_FLAGS)] for c in COLUMNS]
        if all(len(v) >= config.ISOFOREST_MIN_PER_BIN for v in values):
            means[key] = [fmean(v) for v in values]
    return [(datetime.fromtimestamp(k * size, tz=timezone.utc),
             m + [a - b for a, b in zip(m, means[k - 1])])
            for k, m in sorted(means.items()) if k - 1 in means]


def settings():
    start, share = config.ISOFOREST_BASELINE_START, config.ISOFOREST_CONTAMINATION
    if start is None or share is None or start.tzinfo is None:
        raise RuntimeError("Isolation Forest is on, but set ISOFOREST_BASELINE_START (with a "
                           "timezone) and ISOFOREST_CONTAMINATION in aqua/config.py")
    return start, start + timedelta(hours=config.ISOFOREST_BASELINE_HOURS), share


def score(baseline, recent):
    """[(bin start, bin end, score)] for the unusual COMPLETE bins in `recent`."""
    from sklearn.ensemble import IsolationForest        # only needed when the switch is on

    start, end, share = settings()
    width = timedelta(minutes=config.ISOFOREST_BIN_MIN)
    train = [x for t, x in features(baseline) if start <= t and t + width <= end]
    expected = config.ISOFOREST_BASELINE_HOURS * 60 // config.ISOFOREST_BIN_MIN
    if len(train) < expected // 2:                       # our choice: at least half the baseline
        raise RuntimeError(f"Isolation Forest baseline has only {len(train)} of {expected} bins")
    if not recent:
        return []
    newest = recent[-1]["ts_device"]
    test = [(t, x) for t, x in features(recent)
            if t >= end and t + width <= newest]         # not yet complete: wait
    if not test:
        return []
    model = IsolationForest(contamination=share, random_state=0).fit(train)
    inputs = [x for _, x in test]
    return [(t, t + width, float(-s))
            for (t, _), s, label in zip(test, model.decision_function(inputs),
                                        model.predict(inputs)) if label == -1]
