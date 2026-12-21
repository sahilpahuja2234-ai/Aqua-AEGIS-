# 4C. Calibration and soak (Days 4 and 7)

**Done when:** raw points and coefficients are in `device_calibration`.

Report Appendix C (the original calibration script) was not in our copy, so
`aqua/calibration.py` implements report sections V-G and V-H directly.
Member 3 is present for every calibration and signs as witness. The script
refuses a sheet without a witness.

## Files

| File | Use |
|---|---|
| `bench_sheet_template.csv` | Calibration sheet: one row per reading, blank cells for you to fill |
| `drift_check_template.csv` | Day 7: the same standards read again after the soak |
| `real_samples_template.csv` | H1/H2 real water samples vs the lab meter (4E) |

Regenerate a blank sheet any time with
`python -m aqua.calibration template > bench_sheet.csv`.

**Rules for filling the sheet**

- Type the value **as you read it**, at the bench, one row at a time.
- `raw_value` comes from the node's `RAW` serial command: `v_ph` for pH,
  `v_tds` for EC, `v_turb` for turbidity, and `temp_c` for temperature.
  Wait until the value is steady: about 2 minutes for pH, per the vendor.
- `reference_value` for a buffer or standard is the value **printed on the
  bottle for the measured temperature**, not the nominal name. For dilutions,
  tap water and real samples, it is the lab meter's reading.
- `sample_temp_c` (pH and EC rows): the DS18B20 temperature at that moment.
- `taken_at`: local time, for example `2026-12-07 10:15`.
- Never leave a reading blank to "fill later" and never copy a value from
  another row. The script stops on blank or non-number cells; it never
  fills or guesses a reading.
- Rinse probes with distilled water between solutions and blot dry.

## Procedure, Day 4 (Monday 7 December)

Turn **maintenance mode on** (Sensor Node page) before you lift the probes.

| Order | Sensor | Rows in the sheet | Notes |
|---|---|---|---|
| 1 | Temperature | `point`: ice slurry, room water about 25 °C, warm water about 40 °C | Reference thermometer beside the DS18B20 tip. The offset is applied only if the mean error is above 0.3 °C. Accept: every point within 0.5 °C (H4) |
| 2 | pH | `fit`: buffer 6.86 and 4.01; `check`: 9.18 (or 10.01) | Two-point line from the fit buffers; the check buffer is not used in the fit. Accept: check error ≤ 0.2 pH, and slope within 15 % of the first accepted calibration |
| 3 | EC | `fit`: 1,413 µS/cm standard; `check`: 84 µS/cm standard, 1,413 diluted 1:1 and 1:3 (measured on the lab meter), tap water (lab meter) | EC board powered as in the firmware. Accept: every check within 10 % of reading (H2) |
| 4 | Turbidity | `level`: clear water, then 3 cloudier levels, **10 repeats each**, in the opaque cup | First level = clear water, then increasing cloudiness, in that order. Accept: voltage falls at every level, CV ≤ 5 % per level (H3). With no NTU standard, the result is a relative index |

Then run, first as a dry run:

```bash
python -m aqua.calibration run bench_sheet.csv --dry-run --plots docs/member4/plots
```

Read the output and the agreement plots. If you are happy, save it:

```bash
python -m aqua.calibration run bench_sheet.csv --plots docs/member4/plots
```

The script:

1. computes the coefficients (pH: `ph_m`, `ph_c`; EC: `ec_g`; temperature:
   `t_off`; turbidity: `v_clear`);
2. applies the acceptance checks above and prints ACCEPTED or REJECTED with
   the reason;
3. reports n, bias, MAE, RMSE and maximum error for each comparison;
4. saves one `device_calibration` row per **accepted** sensor
   (`parameter` temp, ph, ec or turbidity), with **every bench-sheet row in
   `points_json`**, the coefficients and checks in `coeffs_json`, operator
   and witness in `performed_by`, `validation_mae` and `valid_until`.
   Rejected sensors are not saved there (the monitor worker would take them
   as the calibration in use); every run, accepted or not, is also written
   to the local log `data/calibration_log/` (never committed);
5. draws an agreement plot per sensor (sensor minus reference against their
   mean, with the acceptance band);
6. prints the serial commands for the node, for accepted sensors only, for
   example:

```
CAL SET ph_m -5.512300
CAL SET ph_c 15.020100
CAL SET ec_g 1.183400
CAL SET t_off 0.000000
CAL SET v_clear 4.391200
CAL DATE 2026-12-07
CAL SHOW
```

(The numbers above only show the format. Use the ones the script prints.)

Type them into the serial monitor, check `CAL SHOW`, then use `RAW` once in
the 6.86 buffer to confirm the node now reports pH close to the label value.
Turn maintenance mode off and **start the 72-hour soak** in tap water in the
bench tank (it runs 8 to 10 December and is the clean baseline for H5, H6,
H7 and the anomaly detector).

If a sensor is REJECTED: do not load its constants. Clean the probe, check
the wiring and repeat that sensor only (a sheet may hold one sensor). For EC
failing in one direction at every point, the report's fix is a
piecewise-linear correction. That is marked TODO in the script, because
Member 1 needs to agree where it is applied (server recompute from `v_tds`).

## Procedure, Day 7 (Thursday 10 December): end the soak and check drift

1. Note the exact soak end time (needed by `aqua.hwtests`).
2. Maintenance mode on. Read the **same standards** again: fill
   `drift_check_template.csv`, the `drift_post` rows. The `drift_pre` rows are
   the same standards read right after the Day 4 calibration, so take those
   readings on Day 4 too, before the soak starts.
3. Run `python -m aqua.calibration run drift_check.csv`. It prints the
   drift and writes it to the local log `data/calibration_log/` (shown on the
   Sensor Node page): the change between before and after, in pH, µS/cm and
   index points, using the accepted coefficients from the database. Drift is
   reported and never quietly corrected (report V-H), and never stored as a
   calibration.
4. The pH probe is recalibrated every two weeks (report V-H), so the Day 4
   pH calibration is valid to 21 December, and the clear-water turbidity
   voltage is re-recorded weekly.

## Handover message (to Members 1 and 2)

```
DONE: 4C
How to run it: python -m aqua.calibration run bench_sheet.csv --plots docs/member4/plots
What you can use now: device_calibration rows (raw points + coefficients); node posting calibrated pH and EC; soak running since [time]
Still missing: drift check after the soak (Day 7)
```
