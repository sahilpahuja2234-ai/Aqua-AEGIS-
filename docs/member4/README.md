# Member 4: hardware and live pages

Prompts 4A to 4E from the Sprint Plan and Prompt Pack, in run order. Read
`INTERFACE_NOTES.md` first: it lists what this work assumes from Members 1, 2
and 3, and where the report we had differs from the prompts.

| Prompt | Day | Start after | Guide | Code | Status in this branch |
|---|---|---|---|---|---|
| 4A Stock-take and bring-up | 1–2 | nothing | `4A_stocktake_bringup.md` | `firmware/bringup/` (6 programs) | Code compiles; **bench steps need you and the parts** |
| 4B Firmware | 3 | 4A; 1C to test sending | `4B_firmware.md` | `firmware/aqua_node/` | Code compiles, buffer tested on PC; **Wi-Fi-cut test needs the node + 1C** |
| 4C Calibration and soak | 4, 7 | 4B | `4C_calibration_and_soak.md` | `aqua/calibration.py` | Script tested on synthetic data; **readings need the bench session** |
| 4D Live pages and TV view | 5–6 | 1C, 2C; events need 1D | `4D_live_pages_tv.md` | `dashboard/pages/7–9`, `dashboard/live_common.py` | Pages tested against a test database; **3 m check needs the TV** |
| 4E Tests and tap install | 8–9 | 4C, 4D, 1D running | `4E_run_sheet_and_safety.md` | `aqua/hwtests.py`, `aqua/testlog.py` | Tools tested; **measurements and install need you** |

Nothing in this branch is a measured result. Every number in the tests,
screenshots and examples is synthetic test data, so the rule "no result
goes into the report unless our own code or instrument produced it" holds.

## Set up and run the checks (Linux; on Windows use `.venv\Scripts\activate`)

```bash
python -m venv .venv && source .venv/bin/activate
```

```bash
pip install -r requirements.txt
```

```bash
python -m pytest -q tests/test_firmware_native.py tests/test_sensor_math.py tests/test_m4_ingest_contract.py tests/test_calibration.py tests/test_live_pages.py tests/test_hwtests_testlog.py
```

Python 3.11, like the rest of the repo. The database tests use
`DATABASE_URL` from `.env` the same way `tests/conftest.py` does: each test
builds a throwaway schema from `db/schema.sql` and drops it afterwards, so
your real tables are never touched. Without `DATABASE_URL` they are
skipped. They cover the firmware buffer and maths (compiled with g++), the
firmware payload against `ingest/app.py`, calibration (including the
monitor worker's `CAL_EXPIRED` on the saved rows), the hardware-test table,
the injection log, and the three pages rendered headlessly.

Dashboard:

```bash
streamlit run dashboard/app.py
```

Firmware (PlatformIO, `pip install platformio`):

```bash
cd firmware/aqua_node && pio run
```

## Git, one branch per prompt (team instructions)

```bash
git switch main && git pull && git switch -c m4-4a
```

Branches `m4-4a` … `m4-4e` hold one prompt each, in order, and each builds
on the one before. Open each pull request after the previous one is merged.
Member 3 reviews them (Members 3 and 4 review each other). Before every
commit, run `git status` and check that no `secrets.h`, `.env` or data file
is listed.

## Day-by-day for Member 4 (from the sprint plan)

| Day | Date | Do |
|---|---|---|
| 1 | Fri 4 | Stock-take (4A table), order or borrow parts, ask for lab access and permission for tap, power and TV |
| 2 | Sat 5 | Bring-up steps 1–6 |
| 3 | Sun 6 | Wiring, set pins, flash 4B; Wi-Fi-cut test once 1C is running |
| 4 | Mon 7 | Calibrate with Member 3 (4C), drift_pre readings, start the 72 h soak (G1 gate) |
| 5 | Tue 8 | Live page on simulator data |
| 6 | Wed 9 | Sensor Node page, TV view (G2 gate: real node posting calibrated data) |
| 7 | Thu 10 | End soak, drift check, build H1–H4 results |
| 8 | Fri 11 | Injections 1–6 |
| 9 | Sat 12 | Injections 7–12, H-test table, tap and TV install with the safety checklist |
| 10 | Sun 13 | Rehearsal |
