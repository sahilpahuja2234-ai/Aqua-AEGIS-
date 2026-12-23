# Interface notes: what Member 4's code assumes from others

The master prompt says: "If the report is wrong or inconsistent, tell me
before coding around it" and "If another member owns something I need, state
the interface and use a stub." These are those statements. Member 4's code
follows the team repository as it is on `main`: `db/schema.sql`,
`ingest/app.py`, `aqua/config.py`, `workers/monitor.py` and
`workers/inference.py`. Items marked **ACTION** need a yes or a change from
the named member.

## Report inconsistencies

1. **Section numbers do not match our copy of the report.** The prompts cite
   sections 4, 5, 5.5, 7.2, 8, 10.2–10.4 and Appendices A, B and C. The copy
   Member 4 worked from ("Water Quality Assessment and Real-Time
   Monitoring", IEEE format) uses V-F (node), V-G (conversions), V-H
   (calibration), Table X (tests), V-J (anomaly), V-K (dashboard) and has
   no appendices. Member 4's code follows those sections. Still open:
   - pin numbers from Appendix A (`firmware/aqua_node/include/config.h`, TODO);
   - section 5.5's bring-up steps (our six steps may differ).
2. **`turb_ntu` in the payload vs "turbidity is not reported in NTU"**
   (report V-G). The firmware always sends `turb_ntu: null`, plus `v_turb`.
   The pages compute the relative index from `v_turb` and the clear-water
   voltage in `device_calibration`. Nothing is ever shown as NTU.

## For Member 1 (schema, ingestion, monitor)

3. **Payload, as `ingest/app.py` expects it.** `ts` is an integer, UTC epoch
   seconds, taken when sampling starts. `ph`, `ec_us_cm`, `turb_ntu` and
   `rssi` may be JSON `null`. `v_ph`, `v_tds` and `v_turb` are volts **at the
   ADS1115 inputs** (`v_turb` after the 10k/22k divider, as the schema
   comment says), so the 3.3 V `FAULT_*` check applies to all three.
   Tested end to end: `tests/test_m4_ingest_contract.py` posts the
   firmware's payload to `ingest/app.py`.
4. **ACTION (Members 1 and 2): every real node reading carries
   `NO_CAL_TURB`.** Because of item 2, `turb_ntu` is always null, so
   ingestion adds `NO_CAL_TURB` to every reading. `workers/inference.py`
   uses only readings with `cardinality(quality_flags) = 0`, so it will
   **never** predict from real node data (simulator rows have `turb_ntu`, so
   they work). **Fix proposed in PR #13** (for Member 2 to review): flags
   about a parameter the model does not use no longer block a reading.
5. **Columns the live pages read** are listed in `REQUIRED_COLUMNS`
   (`dashboard/live_common.py`). `python -m dashboard.live_common
   --check-schema` checks a database against them; the tests run it on
   `db/schema.sql`. The pages rename a few columns (`ts_device AS ts`,
   `ts_server AS received_at`, `fw_version AS fw`). They treat any `FAULT_*`
   flag as a sensor fault (grey display) and any `RANGE_*` flag as a range
   warning.
6. **`device_calibration`: accepted calibrations only.** `aqua.calibration`
   writes `parameter` as `temp | ph | ec | turbidity` (the names in
   `aqua/config.py CALIBRATION_NAMES`), `points_json` (every bench row, with
   `ref`, `volts` or `reading_c`, `temp_c`), `coeffs_json` (the coefficients,
   plus `method` and `checks`, the error metrics), `performed_by`
   ("operator (witness: ...)"), `validation_mae` and `valid_until` (pH +14
   days, turbidity +7 days, none for temperature and EC: the report gives no
   period). Rejected runs and drift checks are **not** stored there, because
   `workers/monitor.py` treats the newest row per parameter as the one in
   use. They go to the local log `data/calibration_log/` (never committed).
   The tests check that the monitor's `CAL_EXPIRED` works on these rows.
7. **Maintenance mode** uses the interface written in `db/schema.sql`:
   the Sensor Node switch inserts an open `device_maintenance` window and
   closes it with `ts_end = now()`.
8. **`test_event_log`:** `ts_end` is NOT NULL, so `aqua.testlog start` keeps
   the open event in `data/testlog_open.json` and writes the row on `end`.
   Kinds are the schema's (`warm_water`, not `warm`). Bench rows have a note
   starting `bench:`, simulator rows `simulated:`.
9. **ACTION: new table proposed, `hardware_test`** (H1–H8 results), in
   `docs/member4/hardware_test_table.sql`. It only adds a table. Please add it
   to `db/schema.sql`, or agree another home. Until then `aqua.hwtests --out`
   writes the results to a Markdown file, and the Sensor Node page shows the
   tests as Pending.
10. **EC piecewise correction:** if the single gain fails H2 in one
    direction, the report's fix is a piecewise-linear correction. The
    firmware keeps one gain, so it would be applied server-side from
    `v_tds`. TODO: agree where.
11. **Simulator rows** (`fw_version` starting `sim`) are labelled "Synthetic
    (simulator)" on the Live page, grey the TV ("Test mode"), and are never
    used by `aqua.hwtests`.
12. **Seen on `main`, not caused by Member 4:** `tests/test_monitor.py`,
    `tests/test_load.py::test_add_sample_context_is_safe_to_rerun` and
    `tests/test_schema.py::test_all_tables_and_node_exist` fail because
    `db/add_device_maintenance.sql` and `db/add_sample_context.sql` are
    referenced but not committed, and the schema test's table list does not
    include `device_maintenance`. **Fix proposed in PR #12** (for Member 1
    to review).

## For Member 2 (live model)

13. **`live_prediction`** is read through its reading
    (`JOIN sensor_reading USING (reading_id)`); the window is labelled by
    that reading's time. `shap_json` is read as an object
    `{feature: shap_value}` once the SHAP step writes it. `ood_flag = true`
    greys the prediction and hides the class. The TV never shows any class.
    See item 4.

## For Member 3 (GIS)

14. The Live page shows `device_spatial_features` for the device if a row
    exists, labelled Derived.

## Dashboard

15. `dashboard/app.py` is the entry point (`streamlit run dashboard/app.py`).
    Pages are `dashboard/pages/7_…`, `8_…` and `9_TV_View.py`; other
    members' pages can take numbers 1–6. The pages use their own
    `dashboard/live_common.py` for sensor queries.
16. `requirements.txt` gains `matplotlib`, `streamlit` and `altair`, pinned to
    the versions the tests were run with (Python 3.11).

## Display settings that still need bench data (Member 4)

17. `TURB_CHANGE_BAND_PCT = 5.0` in `dashboard/live_common.py`: band for
    "Steady" turbidity. This is a display setting, not a water limit. Set it
    from the H3 CV results.
18. `EC_SETTLE_MS = 2000` in `config.h`: set it from bring-up step 5.
