# 4E. Tests and tap install (Days 8 to 9)

**Done when:** the test table has measured values beside targets.

The table is produced by `python -m aqua.hwtests` from the database and the
samples sheet, written to `hardware_test` (Member 4's proposed table,
`docs/member4/hardware_test_table.sql`; create it first if Member 1 has not
added it to `db/schema.sql`), shown on the Sensor Node page and
saved as Markdown. Member 3 is the second person at every test session.

Shortened tests (tell the guide before running them): **H6 over 3 days, not
7**; **12 injections over 2 days**; **H8 not run** (DO probe cut);
Isolation Forest only if time allows.

## Part 1. Hardware tests H1–H7

| ID | What to do | When | Where the data goes |
|---|---|---|---|
| H1 pH | Check buffer 9.18 (already in the Day 4 calibration) **plus three real water samples** (for example tap, bench tank and a pond or lab sample), each read by the node (`RAW`) and the lab pH meter within 10 minutes of each other | Day 4 or 8 (lab slot) | Buffer: `device_calibration`; samples: `real_samples.csv`, `sensor = ph` |
| H2 EC | 84 µS/cm standard, 1:1 and 1:3 dilutions of 1,413 µS/cm, tap water (all in the Day 4 sheet as `check` rows) **plus at least one real sample** vs the lab EC meter | Day 4 or 8 | Same as H1, `sensor = ec` |
| H3 Turbidity | Clear water, then 3 levels of soil suspension in the opaque cup, 10 repeats each | Day 4 | `device_calibration` (turbidity) |
| H4 Temperature | Ice slurry, about 25 °C, about 40 °C vs the reference thermometer | Day 4 | `device_calibration` (temperature) |
| H5 Stability | 72 h tap-water soak, untouched (8–10 Dec). pH shift with the EC board on vs off: bring-up step 5, written in volts | Soak + step 5 | `sensor_reading`; `--h5-ph-shift-v` |
| H6 Completeness | Same 72 h window: ≥ 95 % of 1,440 readings in each 24 h block; write down the cause of every gap as it happens | Soak | `sensor_reading`; `--h6-notes` |
| H7 Latency | Computed from the soak: median of (received time − measured time), plus the live page's 15 s refresh | Soak | `sensor_reading` |

For the real samples, record in `real_samples_template.csv`: sample name,
node value (pH from `RAW` after calibration, or EC), lab meter value, the
instrument, date and time, operator, witness. Do not generalise from a few
samples: the table reports n.

After the soak (Day 7 or 8), build the table:

```bash
python -m aqua.hwtests --soak-start "2026-12-07 18:00" --soak-end "2026-12-10 18:00" --samples real_samples.csv --h5-ph-shift-v 0.0012 --h6-notes "10 Dec 03:10-03:22 router restart" --out docs/member4/hardware_test_results.md
```

(Use your real soak times, your measured volts from step 5 and your own gap
causes. The numbers above only show the format.)

A test is PASS or FAIL only when its evidence is complete. Otherwise it says
"Not decided" and why (for example "needs 3 real samples"). Do not edit the
Markdown by hand: fix the evidence and run the command again. Each run adds
new rows, and the page shows the latest per test.

## Part 2. Injection run sheet (12 events, bench tank only)

**Never in the tap line. Never in the sample chamber that feeds from the
tap.** Use the bench tank with tap water, gloves on. Keep maintenance mode
**off** during injections (except the handling events), so the detector is
tested for real.

Before Day 8, do a dry run with Member 3 to choose and write down the
amounts. Aim for a change clearly larger than the normal spread you saw in
the soak, but not one that saturates the probe. Record the exact amount in
the `--detail` text every time. These amounts are a team decision, not given
by the report.

Log each event the moment it starts and ends:

```bash
python -m aqua.testlog start salt --detail "NaCl [x] g in [y] L" --operator "Member 4"
```

```bash
python -m aqua.testlog end
```

Only one event can be open at a time (`test_event_log` needs both times, so
the open event waits in `data/testlog_open.json` until `end`). An event
written on paper: `python -m aqua.testlog add mud --start "2026-12-11 10:42"
--end "2026-12-11 10:57" --detail "..." --operator "..."`.

Cycle for every event: **stable baseline ≥ 60 min** (the robust z-score uses
the previous 60 min) → inject and stir → hold **15 min** → log `end` → empty
the tank, rinse the probes with distilled water, refill with tap water →
**recovery ≥ 60 min** before the next event. That is about 2 h 15 min per
event, so six a day.

| # | Day | Kind (`testlog`) | What | Expected sensor change | Start | End | test_id | Detected? (fill after 1E) |
|---|---|---|---|---|---|---|---|---|
| 1 | Fri 11 | salt | NaCl, small dose | EC up | | | | |
| 2 | Fri 11 | acid | vinegar | pH down | | | | |
| 3 | Fri 11 | mud | soil or kaolin slurry, small | turbidity index up | | | | |
| 4 | Fri 11 | warm_water | warm water added (or tank warmed) | temperature up | | | | |
| 5 | Fri 11 | handling | maintenance mode **on**, lift probes 2 min, replace, maintenance **off** | none: alerts must stay muted | | | | |
| 6 | Fri 11 | salt | NaCl, larger dose | EC up | | | | |
| 7 | Sat 12 | base | baking soda | pH up | | | | |
| 8 | Sat 12 | mud | soil or kaolin slurry, larger | turbidity index up | | | | |
| 9 | Sat 12 | salt | NaCl, medium dose | EC up | | | | |
| 10 | Sat 12 | acid | vinegar, different amount | pH down | | | | |
| 11 | Sat 12 | warm_water | warm water | temperature up | | | | |
| 12 | Sat 12 | handling | as #5 | none | | | | |

Notes:
- The report's DO events (sodium sulfite, aeration) are cut with the DO probe.
- Events 1–12 are scored by Member 1's `ml/e7_score.py` (1E) against
  `sensor_event`; report counts as well as percentages.
- If an event cannot be run, write why in the table. Do not invent a result.

## Part 3. Safety checklist for the tap bypass chamber (Day 9)

Get **written permission** for the plumbing, the power point and the TV
first. If refused, fill the chamber by hand and demonstrate it as a bench rig.

Sign each line on the day, both Member 4 and Member 3.

**Water path**
- [ ] Tee with a small isolating valve taken off the tap's supply line, fitted
      by or with the approval of the building's plumber or facilities staff
- [ ] Non-return (check) valve on the branch, so nothing can flow back into
      the supply (our recommendation: ask the plumber to confirm the right part)
- [ ] Opaque sample chamber fed from **below**, overflow at the top to the drain
- [ ] Overflow and drain hose run to a drain or sink with an **air gap**: the
      hose end stays above the water level, never submerged
- [ ] Water that has touched the probes **never returns to the drinking
      supply and is never drunk**; chamber and outlet labelled
      "NOT FOR DRINKING"
- [ ] No probes, test chemicals, buffers or injections in the drinking-water
      line: injections happen only in the bench tank
- [ ] Valve opened slowly; no leaks after 10 minutes; flow low enough not to
      splash

**Electrical**
- [ ] Only **5 V** near the water (USB adapter); mains adapter and any
      extension board away from the sink
- [ ] Power from an **earth-leakage (RCD/ELCB) protected socket**: press its
      test button and confirm it trips before connecting
- [ ] Electronics in the sealed box, **above splash height**, mounted, not
      resting on the counter; cables with drip loops
- [ ] TV and its laptop or Raspberry Pi out of splash range
- [ ] Hands dry when touching electronics; unplug before any work at the chamber

**Probes and chemicals**
- [ ] pH bulb kept wet at all times (storage cap or solution when out of water)
- [ ] Gloves when handling buffers and standards; spills wiped at once
- [ ] Bench tank water changed after the tests; chemicals labelled and taken away
- [ ] No unattended outdoor deployment (report: version 1 is a lab rig)

**Before you leave it running**
- [ ] TV shows fresh readings and the screening line; reading age updates
- [ ] Sensor Node page: maintenance mode **off**
- [ ] Contact name and phone on the chamber, so staff can switch it off

## Handover message (to everyone)

```
DONE: 4E
How to run it: python -m aqua.hwtests --soak-start ... --soak-end ... --samples real_samples.csv --out docs/member4/hardware_test_results.md
What you can use now: hardware_test table and docs/member4/hardware_test_results.md; 12 injections in test_event_log (note starts "bench:") for E7 scoring
Still missing: [tests not decided and why]
```
