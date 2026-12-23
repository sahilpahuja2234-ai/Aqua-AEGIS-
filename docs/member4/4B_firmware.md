# 4B. Firmware (Day 3)

**Done when:** readings survive a 10-minute Wi-Fi cut with no loss or duplicate.

Code: `firmware/aqua_node/` (PlatformIO project, device_id `node-01`).

## What changed from the report's sketch

The report's Appendix A was not in our copy, so the firmware was written from
section V-F and the shared contract, with the two faults the sprint plan names
designed out:

| Fault in the old sketch | Fix | Where |
|---|---|---|
| Rebuilt the whole offline buffer as a `String` in RAM | The buffer is a file in flash, read and written one line at a time through a fixed 482-byte buffer; RAM use does not grow with the backlog | `lib/OfflineBuffer` |
| One rejected old reading blocked every later one | HTTP 422 → the line is written to `rejects.log` and removed, and the queue moves on; 401, 5xx and timeouts keep the line and retry | `flushBuffer()` in `src/main.cpp` |

Also added: buffer cap of 2,000 lines (oldest dropped and counted), watchdog
(30 s, reboots on a Wi-Fi or I2C hang), Wi-Fi reconnect every 15 s, I2C
timeout, and serial commands to store calibration constants in NVS.

**Every reading is written to flash before it is sent.** It is removed only
after the server answers 200 (or 422). If power fails between the answer and
the removal, the line is sent again. The server's unique (device_id, ts) key
stores it once (`"stored": false`), so there is no duplicate.

### What the node sends

Payload, as `ingest/app.py` reads it: `device_id, ts, temp_c, ph, ec_us_cm,
turb_ntu, v_ph, v_tds, v_turb, rssi, uptime_s, fw`
(`tests/test_m4_ingest_contract.py` checks the firmware's keys against it).

- `ts`: integer UTC epoch seconds when sampling starts, from NTP
  (e.g. `1796638500` = 2026-12-07 10:15 UTC). The node waits for the clock
  after every boot before it takes readings (it needs Wi-Fi once).
- `ph`, `ec_us_cm`: `null` until calibration constants are stored. No
  default constants exist in the code.
- `ec_us_cm`: also `null` when the temperature is a fault (−127 or 85 °C).
  `temp_c` is then sent unchanged so the server can flag it.
- `turb_ntu`: always `null`. There is no NTU calibration (report V-G); the
  server derives the turbidity index from `v_turb`.
- `v_ph`, `v_tds`, `v_turb`: volts at the ADS1115 inputs. `v_turb` is after
  the 10k/22k divider, as `db/schema.sql` says (probe volts = `v_turb` ÷
  0.6875). Ingestion flags any of the three within 20 mV of 0 V or 3.3 V as
  `FAULT_*`, so probe-side volts (up to about 4.5 V) would always look
  faulty.
- Readings older than 7 days get HTTP 422 from ingestion (report 7.3); the
  node logs them (`REJECTS`) and drops them, so they never block the
  buffer.

## Build and flash

```bash
cd firmware/aqua_node
```

```bash
cp include/secrets.h.example include/secrets.h
```

Edit `include/secrets.h` (Wi-Fi name and password, the server laptop's LAN IP
in `INGEST_URL`, and `NODE01_KEY` equal to the server's `.env`). It is in
`.gitignore`: check with `git status` that it is never listed.

```bash
pio run -t upload && pio device monitor
```

Before flashing: set the pins in `include/config.h` to match Appendix A and
your wiring, and set `EC_SETTLE_MS` from bring-up step 5.

## Serial commands (115200 baud)

| Command | Does |
|---|---|
| `HELP` | list commands |
| `STATUS` | Wi-Fi, clock, lines waiting in the buffer, sent / rejected counts, last HTTP code |
| `RAW` | take one reading now and print voltages and JSON (not sent): use this for the bench sheet |
| `CAL SHOW` | print stored constants |
| `CAL SET <key> <value>` | store `ph_m`, `ph_c`, `ec_g`, `t_off` or `v_clear` (the calibration script prints these lines) |
| `CAL DATE <text>` | record the calibration date |
| `CAL CLEAR` | erase all constants |
| `REJECTS` | print readings the server rejected with 422 |
| `REBOOT` | restart |

## Tests already run (no hardware needed)

- `python -m pytest tests/test_firmware_native.py` compiles the buffer and
  maths code on a PC and runs: 10-minute Wi-Fi cut (30 readings, all stored
  once, in order); a 422 in the middle does not block; power cut between send
  and removal (resent, stored once); half-written last line discarded; cap of
  2,000 keeps the newest; over-long lines refused.
- The firmware and all six bring-up programs compile for the ESP32 (Arduino
  core 2.0.17, the one PlatformIO's `espressif32@6.9.0` uses) with **zero
  warnings** from our code. Flash 75 %, RAM 14 %.

## The real "Done when" test (needs the node and 1C ingestion)

1. Let the node post for 15 minutes. Check rows arrive:
   `SELECT count(*), max(ts) FROM sensor_reading WHERE device_id = 'node-01';`
2. Write down the time **T0** and switch off the Wi-Fi access point (or move
   the node out of range) for 10 minutes. `STATUS` shows the buffer growing
   by one line a minute.
3. Switch it back on. Within about a minute `STATUS` shows `buffer=0`.
4. Run these with T0 filled in (local time):

```sql
SET timezone = 'Asia/Kolkata';   -- so [T0] is read as local time

-- a) one row per minute from 5 min before T0 to 20 min after: expect 25
SELECT count(*) FROM sensor_reading
WHERE device_id = 'node-01'
  AND ts >= timestamptz '[T0]' - interval '5 min'
  AND ts <  timestamptz '[T0]' + interval '20 min';

-- b) duplicates: expect no rows
SELECT ts, count(*) FROM sensor_reading WHERE device_id = 'node-01'
GROUP BY ts HAVING count(*) > 1;

-- c) largest gap between readings in that window: expect about 60 s
SELECT max(gap) FROM (
  SELECT ts - lag(ts) OVER (ORDER BY ts) AS gap FROM sensor_reading
  WHERE device_id = 'node-01'
    AND ts >= timestamptz '[T0]' - interval '5 min'
    AND ts <  timestamptz '[T0]' + interval '20 min') g;
```

Pass: (a) is 25 (±1 at the window edges), (b) returns nothing, (c) is about
one minute. Paste the three results into the PR.

## Handover message (to Member 1)

```
DONE: 4B
How to run it: firmware/aqua_node, pio run -t upload (secrets.h from the example)
What you can use now: node-01 posting to /ingest every 60 s; buffer survives Wi-Fi cuts
Still missing: ingestion must accept null ph/ec_us_cm/turb_ntu (see INTERFACE_NOTES.md)
```
