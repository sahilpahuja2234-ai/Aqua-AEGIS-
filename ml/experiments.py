"""Experiments E0-E4 (report 9.1): does context help at stations the model has never seen?

Owner: Member 2 (ML). Needs the data loaded, `python -m ml.wqi_pipeline write` run, and DATABASE_URL in .env (or the environment).

  python -m ml.experiments                                  # E0-E4, both targets, prints + saves
  python -m ml.experiments --targets binary --experiments E2 E4
  python -m ml.experiments --experiments E0 E1 E2 E2_random E2_live E3 E4    # with the extras
  python -m ml.experiments --log-db --save-models           # also model_run rows + data/models/*.joblib

What it does, in the order a viva panel would ask:
  1. Labels come from wqi_result (one method_version). Train and cross-validate on CPCB event rows only.
  2. Folds: GroupKFold. The group is the station_id, merged with any station within 100 m of it
     (docs/data_cards.md, "Station identity"). With no such neighbours the group IS the station_id.
  3. Every fold passes a leakage check (no station and no group in both train and test). It raises.
  4. All preprocessing (log, imputation, scaling, one-hot) sits inside the sklearn Pipeline, so it
     is fitted on the training part of each fold only.
  5. Models: majority baseline, logistic regression, random forest, histogram gradient boosting.
  6. E2 and E4 are scored on the same rows with the same folds; the paired comparison refuses
     to run if the folds differ.
  7. NWMP rows are scored separately, with a model fitted on all CPCB rows. They need a WQI label.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import warnings
from dataclasses import dataclass
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from scipy.spatial import cKDTree
from scipy.stats import wilcoxon
from sklearn.base import clone
from sklearn.compose import ColumnTransformer
from sklearn.dummy import DummyClassifier
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (accuracy_score, confusion_matrix, f1_score,
                             precision_recall_fscore_support)
from sklearn.model_selection import GroupKFold, StratifiedKFold
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import FunctionTransformer, OneHotEncoder, StandardScaler

from aqua.wqi import BANDS, DEFAULT_METHOD, UNFIT
from etl.cpcb import CPCB_SOURCE

# ----------------------------------------------------------------------------- settings
SEED = 42
N_SPLITS = 5
RF_TREES = 300
NWMP_SOURCE_PREFIX = "nwmp2024"      # etl/nwmp.py writes nwmp2024_physico and nwmp2024_bacterio
COLOCATION_M = 100.0                 # docs/data_cards.md: NWMP station within 100 m of a CPCB one
EARTH_RADIUS_M = 6_371_000.0

BAND_ORDER = [name for _, name in BANDS] + [UNFIT]          # Excellent, Good, Poor, Very Poor, Unfit
ACCEPTABLE_BANDS = set(BAND_ORDER[:2])                      # WQI <= 50
GOOD_EDGE = BANDS[1][0]                                     # 50.0
ACCEPTABLE, POOR_OR_WORSE = "Acceptable", "Poor-or-worse"
TARGETS = {"binary": ("y_binary", [ACCEPTABLE, POOR_OR_WORSE]),
           "five_band": ("y_five_band", BAND_ORDER)}

VALUE_COLUMNS = ["temp_c", "ph", "ec_us_cm", "do_mg_l", "bod_mg_l", "nitrate_mg_l",
                 "fecal_coliform", "tds_mg_l", "turbidity_ntu"]
RAIN_COLUMNS = ["rain_7d", "rain_30d", "rain_90d"]
# station_context columns that are NOT features: the id, the UTM zone (a longitude proxy) and the
# district name (a station identifier in disguise). Everything else numeric there is used.
CONTEXT_NOT_FEATURES = {"station_id", "utm_epsg", "district"}
# Heavy-tailed, non-negative columns get log1p before scaling (trees ignore this, logistic needs it).
LOG_COLUMNS = {"ec_us_cm", "bod_mg_l", "nitrate_mg_l", "fecal_coliform", "tds_mg_l", "turbidity_ntu",
               "rain_7d", "rain_30d", "rain_90d", "ctx_nearest_gpi_km"}

WQI_CHEMISTRY = ("ph", "do_mg_l", "bod_mg_l", "tds_mg_l", "nitrate_mg_l", "fecal_coliform")
SCREENING = ("temp_c", "ph", "ec_us_cm", "do_mg_l")


@dataclass(frozen=True)
class Experiment:
    key: str
    split: str                 # "random" or "group"
    sample_cols: tuple
    context: bool              # add rain_* + station_context columns + basin
    description: str


EXPERIMENTS = {e.key: e for e in (
    Experiment("E0", "random", WQI_CHEMISTRY, False,
               "WQI chemistry -> WQI class, random row split (circular: the label is built from these)"),
    Experiment("E1", "group", WQI_CHEMISTRY, False,
               "same features, station-held-out folds (the honest baseline)"),
    Experiment("E2", "group", SCREENING, False,
               "screening subset: temperature, pH, conductivity, DO (no BOD, no coliform)"),
    Experiment("E3", "group", (), True,
               "context only: rainfall, land use, distance to sources, basin"),
    Experiment("E4", "group", SCREENING, True, "E2 features plus E3 features"),
    # ---- extras, not in the default run ----
    Experiment("E2_random", "random", SCREENING, False,
               "E2 with a random row split: the non-circular way to measure R2"),
    Experiment("E2_live", "group", ("temp_c", "ph", "ec_us_cm"), False,
               "the node's features without DO (report E2-live; turbidity left out, TODO)"),
)}
DEFAULT_RUN = ("E0", "E1", "E2", "E3", "E4")
MODEL_NAMES = ("majority", "logreg", "rf", "gb")


class LeakageError(AssertionError):
    """A station (or a group of co-located stations) is in both the train and the test part."""


# ----------------------------------------------------------------------------- loading
SAMPLE_SQL = """
SELECT s.sample_id, s.station_id, s.sample_date, s.year, s.stat, s.source,
       s.temp_c, s.ph, s.ec_us_cm, s.do_mg_l, s.bod_mg_l, s.nitrate_mg_l, s.fecal_coliform,
       s.tds_mg_l, s.turbidity_ntu,
       w.wqi, w.band, w.params_used,
       c.rain_7d, c.rain_30d, c.rain_90d
FROM sample s
JOIN wqi_result w ON w.sample_id = s.sample_id AND w.method_version = %s
LEFT JOIN sample_context c ON c.sample_id = s.sample_id
ORDER BY s.sample_id
"""


def _query(con, sql, params=None) -> pd.DataFrame:
    with con.cursor() as cur:
        cur.execute(sql, params)
        return pd.DataFrame(cur.fetchall(), columns=[d.name for d in cur.description])


def load_tables(con, method_version: str):
    """Raw tables from PostgreSQL: labelled samples, all stations, station_context."""
    samples = _query(con, SAMPLE_SQL, (method_version,))
    stations = _query(con, "SELECT station_id, lat, lon, basin FROM station ORDER BY station_id")
    context = _query(con, "SELECT * FROM station_context ORDER BY station_id")
    return samples, stations, context


def colocation_groups(stations: pd.DataFrame, radius_m: float) -> pd.Series:
    """station_id -> group key. Stations within radius_m of each other (chains included) share the
    smallest station_id of the chain. radius_m = 0 or missing coordinates: the station is alone."""
    ids = stations["station_id"].tolist()
    parent = list(range(len(ids)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    ok = np.flatnonzero((stations["lat"].notna() & stations["lon"].notna()).to_numpy())
    if radius_m > 0 and len(ok) > 1:
        lat = np.radians(stations["lat"].to_numpy(float)[ok])
        lon = np.radians(stations["lon"].to_numpy(float)[ok])
        xyz = np.c_[np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)]
        chord = 2 * np.sin(radius_m / (2 * EARTH_RADIUS_M))      # straight-line distance on the unit sphere
        for a, b in cKDTree(xyz).query_pairs(chord):
            ra, rb = find(ok[a]), find(ok[b])
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)
    members = {}
    for i, sid in enumerate(ids):
        members.setdefault(find(i), []).append(sid)
    key = {sid: min(group) for group in members.values() for sid in group}
    return pd.Series(key)


def assemble(samples, stations, context, colocation_m: float = COLOCATION_M) -> pd.DataFrame:
    """One modelling frame: sample values, labels, rainfall, basin, ctx_* columns, group key."""
    df = samples.copy()
    for c in VALUE_COLUMNS + RAIN_COLUMNS + ["wqi"]:
        df[c] = pd.to_numeric(df[c], errors="raise")            # None -> NaN
    df = df.merge(stations[["station_id", "basin"]], on="station_id", how="left", validate="m:1")
    df["basin"] = df["basin"].astype(object).where(df["basin"].notna(), np.nan)

    ctx = context.drop(columns=[c for c in CONTEXT_NOT_FEATURES - {"station_id"} if c in context.columns])
    ctx = ctx.rename(columns={c: f"ctx_{c}" for c in ctx.columns if c != "station_id"})
    for c in ctx.columns:
        if c != "station_id":
            ctx[c] = pd.to_numeric(ctx[c], errors="raise")
    df = df.merge(ctx, on="station_id", how="left", validate="m:1")
    df["has_station_ctx"] = df["station_id"].isin(context["station_id"])
    df["group"] = df["station_id"].map(colocation_groups(stations, colocation_m))

    unknown = sorted(set(df["band"]) - set(BAND_ORDER))
    if unknown:
        raise ValueError(f"unknown band names in wqi_result: {unknown}; expected {BAND_ORDER}")
    df["y_five_band"] = df["band"]
    df["y_binary"] = np.where(df["band"].isin(ACCEPTABLE_BANDS), ACCEPTABLE, POOR_OR_WORSE)
    disagree = (df["y_binary"] == POOR_OR_WORSE) != (df["wqi"] > GOOD_EDGE)
    if disagree.any():
        raise ValueError(f"{int(disagree.sum())} rows: band disagrees with 'WQI above {GOOD_EDGE}'. "
                         "Fix the labels (aqua/wqi.py) before modelling.")
    return df


def split_sources(df: pd.DataFrame):
    """(CPCB event rows, NWMP rows, number of rows from any other source)."""
    cpcb = df[df["source"] == CPCB_SOURCE].reset_index(drop=True)
    ext = df[df["source"].str.startswith(NWMP_SOURCE_PREFIX)].reset_index(drop=True)
    return cpcb, ext, len(df) - len(cpcb) - len(ext)


# ----------------------------------------------------------------------------- folds + leakage
def make_folds(df: pd.DataFrame, y: np.ndarray, split: str, n_splits: int, seed: int = SEED):
    """List of (train_idx, test_idx) as positions in df. 'group' = GroupKFold on df['group']."""
    if split == "group":
        n_groups = df["group"].nunique()
        if n_groups < n_splits:
            raise ValueError(f"only {n_groups} station groups; GroupKFold needs at least {n_splits}")
        return list(GroupKFold(n_splits=n_splits).split(np.zeros(len(df)), groups=df["group"]))
    return list(StratifiedKFold(n_splits, shuffle=True, random_state=seed).split(np.zeros(len(df)), y))


def check_no_overlap(df: pd.DataFrame, train_idx, test_idx, fold: int):
    """Fail if a station, or a group of co-located stations, is on both sides of the split."""
    for col in ("station_id", "group"):
        common = set(df[col].to_numpy()[train_idx]) & set(df[col].to_numpy()[test_idx])
        if common:
            raise LeakageError(f"fold {fold}: {len(common)} {col} value(s) in both train and test, "
                               f"e.g. {sorted(common)[:3]}")


def _fold_id(df, test_idx) -> str:
    ids = np.sort(df["sample_id"].to_numpy(dtype="int64")[test_idx])
    return hashlib.sha1(ids.tobytes()).hexdigest()[:12]


# ----------------------------------------------------------------------------- pipeline + models
def _log1p(x):
    return np.log1p(np.clip(x, 0.0, None))      # NaN stays NaN


def build_pipeline(num_cols, cat_cols, model) -> Pipeline:
    """Everything that learns from data (imputer, scaler, encoder) is inside, so it is fitted on
    the training rows of each fold only."""
    log_cols = [c for c in num_cols if c in LOG_COLUMNS]
    lin_cols = [c for c in num_cols if c not in LOG_COLUMNS]
    parts = []
    if log_cols:
        parts.append(("log_num", Pipeline([
            ("log", FunctionTransformer(_log1p, feature_names_out="one-to-one")),
            ("impute", SimpleImputer(strategy="median")), ("scale", StandardScaler())]), log_cols))
    if lin_cols:
        parts.append(("num", Pipeline([("impute", SimpleImputer(strategy="median")),
                                       ("scale", StandardScaler())]), lin_cols))
    if cat_cols:
        parts.append(("cat", Pipeline([
            ("impute", SimpleImputer(strategy="constant", fill_value="missing")),
            ("onehot", OneHotEncoder(handle_unknown="ignore", sparse_output=False))]), cat_cols))
    return Pipeline([("prep", ColumnTransformer(parts, remainder="drop")), ("model", clone(model))])


def make_models() -> dict:
    return {
        "majority": DummyClassifier(strategy="most_frequent"),
        "logreg": LogisticRegression(max_iter=2000, class_weight="balanced", random_state=SEED),
        "rf": RandomForestClassifier(n_estimators=RF_TREES, class_weight="balanced_subsample",
                                     random_state=SEED, n_jobs=-1),
        "gb": HistGradientBoostingClassifier(class_weight="balanced", random_state=SEED),
    }


def context_complete(df: pd.DataFrame) -> np.ndarray:
    """Rows that can take part in E3/E4: a station_context row and all three rainfall windows."""
    return (df["has_station_ctx"] & df[RAIN_COLUMNS].notna().all(axis=1)).to_numpy()


def resolve_columns(exp: Experiment, df: pd.DataFrame, rows: np.ndarray):
    """(numeric, categorical, dropped). A column with no value at all in these rows is dropped
    and reported, never silently imputed from nothing."""
    want_num, want_cat = list(exp.sample_cols), []
    if exp.context:
        want_num += RAIN_COLUMNS + [c for c in df.columns if c.startswith("ctx_")]
        want_cat = ["basin"]
    sub = df.loc[rows]
    num = [c for c in want_num if sub[c].notna().any()]
    cat = [c for c in want_cat if sub[c].notna().any()]
    if "ec_us_cm" in num and "tds_mg_l" in want_num:      # same signal as EC (report 9.7)
        want_num.remove("tds_mg_l")
        num = [c for c in num if c != "tds_mg_l"]
    dropped = [c for c in want_num + want_cat if c not in num + cat]
    if not num + cat:
        raise ValueError(f"{exp.key}: no usable feature (all empty: {dropped})")
    return num, cat, dropped


# ----------------------------------------------------------------------------- metrics
def _clean(x):
    """JSON-safe copy: numpy -> python, NaN -> None."""
    if isinstance(x, dict):
        return {str(k): _clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    if isinstance(x, np.ndarray):
        return _clean(x.tolist())
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (float, np.floating)):
        return None if not np.isfinite(x) else float(x)
    return x


def metrics(y_true, y_pred, labels) -> dict:
    """Macro-F1 is taken over the classes present in y_true (an absent class would add a 0 that
    says nothing about the model). Per-class precision/recall use every label."""
    y_true, y_pred = np.asarray(y_true, dtype=object), np.asarray(y_pred, dtype=object)
    present = [l for l in labels if l in set(y_true)]
    p, r, f, s = precision_recall_fscore_support(y_true, y_pred, labels=labels, zero_division=0)
    return {"n": int(len(y_true)),
            "macro_f1": float(f1_score(y_true, y_pred, labels=present, average="macro", zero_division=0)),
            "accuracy": float(accuracy_score(y_true, y_pred)),
            "per_class": {l: {"precision": float(p[i]), "recall": float(r[i]), "f1": float(f[i]),
                              "support": int(s[i])} for i, l in enumerate(labels)},
            "confusion": {"labels": list(labels),
                          "matrix": confusion_matrix(y_true, y_pred, labels=labels).tolist()}}


def _spread(values):
    v = np.array(values, dtype=float)
    return (float(v.mean()) if len(v) else None,
            float(v.std(ddof=1)) if len(v) > 1 else None)


# ----------------------------------------------------------------------------- cross-validation
def cross_validate(df, y, folds, exp, model_name, model, num, cat, rows, labels) -> dict:
    X = df[num + cat]
    oof = np.full(len(df), None, dtype=object)
    fold_rows, skipped = [], []
    for k, (tr, te) in enumerate(folds):
        tr, te = tr[rows[tr]], te[rows[te]]
        if exp.split == "group":
            check_no_overlap(df, tr, te, k)                 # raises LeakageError
        if len(te) == 0 or len(set(y[tr])) < 2:
            skipped.append({"fold": k, "n_train": int(len(tr)), "n_test": int(len(te)),
                            "reason": "empty test part" if len(te) == 0 else "one class in training part"})
            continue
        pipe = build_pipeline(num, cat, model)
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message="Skipping features without any observed values")
            pipe.fit(X.iloc[tr], y[tr])
            pred = pipe.predict(X.iloc[te])
        oof[te] = pred
        m = metrics(y[te], pred, labels)
        shared = len(set(df["station_id"].to_numpy()[te]) & set(df["station_id"].to_numpy()[tr]))
        fold_rows.append({"fold": k, "fold_id": _fold_id(df, te), "n_train": int(len(tr)),
                          "n_test": int(len(te)),
                          "n_train_stations": int(len(set(df["station_id"].to_numpy()[tr]))),
                          "n_test_stations": int(len(set(df["station_id"].to_numpy()[te]))),
                          "test_stations_also_in_train": shared,
                          "test_class_counts": {l: int((y[te] == l).sum()) for l in labels},
                          "macro_f1": m["macro_f1"], "accuracy": m["accuracy"]})
    done = oof != None  # noqa: E711  (elementwise on an object array)
    mean, sd = _spread([f["macro_f1"] for f in fold_rows])
    amean, _ = _spread([f["accuracy"] for f in fold_rows])
    return {"macro_f1_mean": mean, "macro_f1_sd": sd, "accuracy_mean": amean,
            "folds": fold_rows, "skipped_folds": skipped,
            "pooled": metrics(y[done], oof[done], labels) if done.any() else None}


def run_experiment(df, y, folds, exp, rows, labels, models) -> dict:
    num, cat, dropped = resolve_columns(exp, df, rows)
    return {"description": exp.description, "split": exp.split,
            "n_rows": int(rows.sum()), "n_stations": int(df.loc[rows, "station_id"].nunique()),
            "features": {"numeric": num, "categorical": cat, "dropped_all_empty": dropped},
            "coverage": {c: float(df.loc[rows, c].notna().mean()) for c in num + cat},
            "class_counts": {l: int((y[rows] == l).sum()) for l in labels},
            "models": {name: cross_validate(df, y, folds, exp, name, models[name], num, cat, rows, labels)
                       for name in MODEL_NAMES}}


# ----------------------------------------------------------------------------- E2 vs E4
def paired_fold_comparison(a: dict, b: dict) -> dict:
    """b minus a, fold by fold. Refuses to run unless the test rows of every shared fold are identical."""
    fa = {f["fold"]: f for f in a["folds"]}
    fb = {f["fold"]: f for f in b["folds"]}
    shared = sorted(set(fa) & set(fb))
    if not shared:
        raise ValueError("no fold in common")
    for k in shared:
        if fa[k]["fold_id"] != fb[k]["fold_id"]:
            raise ValueError(f"fold {k}: the two experiments were not scored on the same test rows")
    d = np.array([fb[k]["macro_f1"] - fa[k]["macro_f1"] for k in shared])
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)       # ties/zeros in tiny samples
            p = float(wilcoxon(d).pvalue)
        p = p if np.isfinite(p) else None
    except ValueError:                       # every difference is zero
        p = None
    return {"folds": shared, "diff_per_fold": d.tolist(), "mean_diff": float(d.mean()),
            "sd_diff": float(d.std(ddof=1)) if len(d) > 1 else None,
            "folds_b_better": int((d > 0).sum()), "folds_a_better": int((d < 0).sum()),
            "wilcoxon_p_two_sided": p, "smallest_possible_p": float(2.0 ** (1 - len(d))),
            "caveat": "Folds share training data, so they are not independent; with this few folds "
                      "read the per-fold differences, not the p-value."}


# ----------------------------------------------------------------------------- target choice
def class_support(df, y, labels, folds) -> list:
    rows = []
    for lab in labels:
        m = y == lab
        per_fold = [int((y[te] == lab).sum()) for _, te in folds]
        n_groups = int(df.loc[m, "group"].nunique())
        rows.append({"class": lab, "n": int(m.sum()), "station_groups": n_groups,
                     "test_rows_per_fold": per_fold,
                     "in_every_test_fold": bool(all(c > 0 for c in per_fold)),
                     "enough_station_groups": bool(n_groups >= len(folds))})
    return rows


def recommend_target(support_five: list) -> dict:
    """Five bands only if every band that exists can be tested in every fold. Necessary, not sufficient."""
    weak = [r for r in support_five if not (r["in_every_test_fold"] and r["enough_station_groups"])]
    if weak:
        why = "; ".join(f"{r['class']}: {r['n']} rows, {r['station_groups']} station groups, in "
                        f"{sum(c > 0 for c in r['test_rows_per_fold'])}/{len(r['test_rows_per_fold'])} test folds"
                        for r in weak)
        return {"target": "binary", "reason": "five-band cannot be tested in every fold (" + why + ")"}
    return {"target": "five_band", "reason": "every band that exists has at least k station groups and "
            "appears in every test fold (necessary, not sufficient)"}


# ----------------------------------------------------------------------------- NWMP scoring
def fit_final(df, y, exp, rows, models):
    """Fit each model on every CPCB row of the experiment. Returns (pipelines, resolved columns)."""
    num, cat, dropped = resolve_columns(exp, df, rows)
    pipes = {}
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Skipping features without any observed values")
        for name, model in models.items():
            pipes[name] = build_pipeline(num, cat, model).fit(df.loc[rows, num + cat], y[rows])
    return pipes, (num, cat)


def score_external(pipes, cols, train_df, train_rows, ext, y_ext, labels) -> dict:
    """Score NWMP rows. Subsets, per source: every labelled row; rows with every feature filled;
    and those at stations whose group is not in the training rows."""
    num, cat = cols
    seen = set(train_df.loc[train_rows, "group"])
    out = {}
    for source in sorted(ext["source"].unique()):
        s = (ext["source"] == source).to_numpy()
        full = s & ext[num + cat].notna().all(axis=1).to_numpy()
        unseen = full & ~ext["group"].isin(seen).to_numpy()
        out[source] = {}
        for name, mask in (("all_labelled", s), ("complete_case", full),
                           ("complete_case_unseen_station", unseen)):
            entry = {"n": int(mask.sum())}
            if mask.any():
                entry["class_counts"] = {l: int((y_ext[mask] == l).sum()) for l in labels}
                entry["models"] = {m: metrics(y_ext[mask], p.predict(ext.loc[mask, num + cat]), labels)
                                   for m, p in pipes.items()}
            out[source][name] = entry
    return out


# ----------------------------------------------------------------------------- driver
def run_all(cpcb, ext, targets=("binary", "five_band"), experiments=DEFAULT_RUN,
            n_splits=N_SPLITS, fit_finals=False, meta=None):
    """Returns (results dict, {(target, experiment, model): fitted pipeline})."""
    models = make_models()
    results = {"meta": {**(meta or {}), "seed": SEED, "n_splits": n_splits,
                        "cpcb_rows": int(len(cpcb)), "cpcb_stations": int(cpcb["station_id"].nunique()),
                        "cpcb_groups": int(cpcb["group"].nunique()),
                        "nwmp_labelled_rows": int(len(ext))}, "targets": {}}
    finals = {}
    ctx_rows = context_complete(cpcb)
    for target in targets:
        col, order = TARGETS[target]
        y = cpcb[col].to_numpy(dtype=object)
        labels = [l for l in order if l in set(y)]          # an empty band is not a class
        folds = {"group": make_folds(cpcb, y, "group", n_splits)}
        if any(EXPERIMENTS[k].split == "random" for k in experiments):
            folds["random"] = make_folds(cpcb, y, "random", n_splits)
        t = {"labels": labels, "class_counts": {l: int((y == l).sum()) for l in labels},
             "support": class_support(cpcb, y, labels, folds["group"]), "experiments": {}}
        if target == "five_band":
            t["recommendation"] = recommend_target(t["support"])
        for key in experiments:
            exp = EXPERIMENTS[key]
            rows = ctx_rows if exp.context else np.ones(len(cpcb), dtype=bool)
            t["experiments"][key] = run_experiment(cpcb, y, folds[exp.split], exp, rows, labels, models)
        if "E2" in t["experiments"] and "E4" in t["experiments"]:
            e2, e4 = t["experiments"]["E2"], t["experiments"]["E4"]
            if e2["n_rows"] != e4["n_rows"]:       # E4 lost rows without context: rescore E2 on the same rows
                e2 = run_experiment(cpcb, y, folds["group"], EXPERIMENTS["E2"], ctx_rows, labels, models)
                t["experiments"]["E2_matched"] = e2
            t["paired_E2_vs_E4"] = {m: paired_fold_comparison(e2["models"][m], t["experiments"]["E4"]["models"][m])
                                    for m in MODEL_NAMES}
        if fit_finals:
            ext_y = ext[col].to_numpy(dtype=object) if len(ext) else np.array([], dtype=object)
            t["external"] = {}
            for key in experiments:
                exp = EXPERIMENTS[key]
                rows = ctx_rows if exp.context else np.ones(len(cpcb), dtype=bool)
                pipes, cols = fit_final(cpcb, y, exp, rows, models)
                finals.update({(target, key, m): p for m, p in pipes.items()})
                if len(ext):
                    t["external"][key] = score_external(pipes, cols, cpcb, rows, ext, ext_y, labels)
        results["targets"][target] = t
    return results, finals


# ----------------------------------------------------------------------------- output
def format_report(res: dict) -> str:
    m = res["meta"]
    out = [f"E0-E4 EXPERIMENTS   method_version={m.get('method_version')}   seed={m['seed']}   folds={m['n_splits']}",
           f"CPCB event rows with a WQI label: {m['cpcb_rows']} at {m['cpcb_stations']} stations "
           f"({m['cpcb_groups']} station groups after merging stations within {COLOCATION_M:.0f} m)",
           f"NWMP rows with a WQI label: {m['nwmp_labelled_rows']}"
           + ("   -> nothing to score separately (the WQI rule gives NWMP annual rows no label)"
              if m["nwmp_labelled_rows"] == 0 else ""),
           f"rows from other sources, ignored: {m.get('other_source_rows', 0)}"]
    for target, t in res["targets"].items():
        out += ["", f"=== TARGET: {target}   classes {t['class_counts']} ===",
                "class support: rows / station groups / test rows in each fold"]
        for r in t["support"]:
            out.append(f"  {r['class']:14s} {r['n']:5d} / {r['station_groups']:3d} / {r['test_rows_per_fold']}"
                       f"{'' if r['in_every_test_fold'] and r['enough_station_groups'] else '   <-- not testable in every fold'}")
        if "recommendation" in t:
            out.append(f"recommendation from this data: {t['recommendation']['target']}: {t['recommendation']['reason']}")
        for key, e in t["experiments"].items():
            out += ["", f"{key}: {e['description']}",
                    f"  split={e['split']}  rows={e['n_rows']}  stations={e['n_stations']}  "
                    f"class counts={e['class_counts']}",
                    f"  features: {e['features']['numeric'] + e['features']['categorical']}"
                    + (f"   NO DATA, dropped: {e['features']['dropped_all_empty']}"
                       if e["features"]["dropped_all_empty"] else ""),
                    "  share filled: " + ", ".join(f"{c} {v:.0%}" for c, v in e["coverage"].items())]
            for name, r in e["models"].items():
                if r["macro_f1_mean"] is None:
                    out.append(f"  {name:9s} no scored fold: {r['skipped_folds']}")
                    continue
                fm = [f["macro_f1"] for f in r["folds"]]
                sd = "n/a" if r["macro_f1_sd"] is None else f"{r['macro_f1_sd']:.3f}"
                pc = r["pooled"]["per_class"]
                out.append(f"  {name:9s} macro-F1 {r['macro_f1_mean']:.3f} +/- {sd} (folds {min(fm):.3f}-{max(fm):.3f}, "
                           f"{len(fm)} scored)  acc {r['accuracy_mean']:.3f}  P/R " +
                           "  ".join(f"{l}: {v['precision']:.2f}/{v['recall']:.2f}" for l, v in pc.items()))
            scored = {n: r for n, r in e["models"].items() if n != "majority" and r["pooled"]}
            if scored:
                best = max(scored, key=lambda n: scored[n]["macro_f1_mean"])
                cm = scored[best]["pooled"]["confusion"]
                out.append(f"  confusion matrix, {best} (rows true, columns predicted; {cm['labels']}):")
                out += ["    " + str(row) for row in cm["matrix"]]
        if "paired_E2_vs_E4" in t:
            out += ["", "paired E4 minus E2 (macro-F1, same rows, same folds):"]
            for name, p in t["paired_E2_vs_E4"].items():
                out.append(f"  {name:9s} mean {p['mean_diff']:+.3f}  sd {p['sd_diff'] if p['sd_diff'] is None else round(p['sd_diff'], 3)}"
                           f"  E4 better in {p['folds_b_better']}/{len(p['folds'])} folds  per fold "
                           f"{[round(x, 3) for x in p['diff_per_fold']]}  (smallest possible p {p['smallest_possible_p']:.3f})")
            out.append("  " + next(iter(t["paired_E2_vs_E4"].values()))["caveat"])
        for key, per_source in t.get("external", {}).items():
            for source, subsets in per_source.items():
                for sub, entry in subsets.items():
                    if entry["n"]:
                        best = max((n for n in entry["models"] if n != "majority"),
                                   key=lambda n: entry["models"][n]["macro_f1"])
                        out.append(f"  NWMP {key} {source} {sub}: n={entry['n']}  best {best} "
                                   f"macro-F1 {entry['models'][best]['macro_f1']:.3f}  "
                                   f"majority {entry['models']['majority']['macro_f1']:.3f}")
    return "\n".join(out)


def log_runs(con, results: dict, finals: dict, model_dir: Path | None) -> int:
    """One model_run row per (target, experiment, model). Returns how many were written."""
    n = 0
    for target, t in results["targets"].items():
        for key, e in t["experiments"].items():
            if key == "E2_matched":
                continue
            for name, r in e["models"].items():
                path = None
                if model_dir is not None and (target, key, name) in finals:
                    model_dir.mkdir(parents=True, exist_ok=True)
                    path = str(model_dir / f"{target}_{key}_{name}.joblib")
                    joblib.dump(finals[(target, key, name)], path)
                payload = {"target": target, "model": name, "n_rows": e["n_rows"],
                           "n_stations": e["n_stations"], "class_counts": e["class_counts"],
                           "macro_f1_mean": r["macro_f1_mean"], "macro_f1_sd": r["macro_f1_sd"],
                           "accuracy_mean": r["accuracy_mean"], "folds": r["folds"], "pooled": r["pooled"],
                           "seed": results["meta"]["seed"], "method_version": results["meta"].get("method_version")}
                split = (f"GroupKFold(k={results['meta']['n_splits']}) by station group"
                         if e["split"] == "group" else f"StratifiedKFold(k={results['meta']['n_splits']}) random rows")
                con.execute("INSERT INTO model_run (experiment, feature_set, split_scheme, metrics_json, model_path) "
                            "VALUES (%s, %s, %s, %s::jsonb, %s)",
                            (key, ",".join(e["features"]["numeric"] + e["features"]["categorical"]), split,
                             json.dumps(_clean(payload)), path))
                n += 1
    return n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--method-version", default=DEFAULT_METHOD.version,
                    help="wqi_result.method_version to use as the label (default: aqua.wqi.DEFAULT_METHOD)")
    ap.add_argument("--targets", nargs="+", default=list(TARGETS), choices=list(TARGETS))
    ap.add_argument("--experiments", nargs="+", default=list(DEFAULT_RUN), choices=list(EXPERIMENTS))
    ap.add_argument("--n-splits", type=int, default=N_SPLITS)
    ap.add_argument("--colocation-m", type=float, default=COLOCATION_M,
                    help="merge stations within this many metres into one group; 0 = station_id only")
    ap.add_argument("--out", default="data/ml_results", help="folder for the JSON and text report")
    ap.add_argument("--log-db", action="store_true", help="write one model_run row per experiment and model")
    ap.add_argument("--save-models", action="store_true", help="save fitted models to data/models/")
    args = ap.parse_args(argv)
    from dotenv import find_dotenv, load_dotenv
    load_dotenv(find_dotenv(usecwd=True))     # .env in the current folder or above; real env vars win
    url = os.environ.get("DATABASE_URL")
    if not url:
        print("DATABASE_URL not found. Put it in .env (see .env.example) or export it.", file=sys.stderr)
        return 1
    import psycopg
    with psycopg.connect(url) as con:
        samples, stations, context = load_tables(con, args.method_version)
        if samples.empty:
            print(f"No wqi_result rows for method_version {args.method_version}. "
                  "Run python -m ml.wqi_pipeline write first.", file=sys.stderr)
            return 1
        df = assemble(samples, stations, context, args.colocation_m)
        cpcb, ext, other = split_sources(df)
        if cpcb.empty:
            print(f"No labelled rows with source {CPCB_SOURCE}.", file=sys.stderr)
            return 1
        meta = {"method_version": args.method_version, "other_source_rows": other}
        fit = args.log_db or args.save_models or len(ext) > 0
        results, finals = run_all(cpcb, ext, args.targets, args.experiments, args.n_splits, fit, meta)
        text = format_report(results)
        print(text)
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "experiments.json").write_text(json.dumps(_clean(results), indent=1), encoding="utf-8")
        (out / "experiments.txt").write_text(text + "\n", encoding="utf-8")
        if args.log_db:
            n = log_runs(con, results, finals, Path("data/models") if args.save_models else None)
            print(f"\nwrote {n} model_run rows")
        elif args.save_models:
            Path("data/models").mkdir(parents=True, exist_ok=True)
            for (target, key, name), pipe in finals.items():
                joblib.dump(pipe, f"data/models/{target}_{key}_{name}.joblib")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
