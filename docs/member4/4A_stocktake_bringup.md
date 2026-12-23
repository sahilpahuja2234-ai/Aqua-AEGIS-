# 4A. Stock-take and bench bring-up (Days 1 to 2)

**Done when:** bring-up steps 1 to 6 below all pass.

The prompt refers to "report sections 4 and 5" and "section 5.5". Those
numbers are from the 18 Oct report, which we did not have. Everything here is
taken from the version we do have: section V-F (sensor node), Table VIII
(sensors) and Fig. 3 (block diagram). The six steps below are our own
bring-up order. Check them against section 5.5 when you find that version.

## 1. Stock-take (fill in today)

Write **Have / Missing / Borrowed from** in the last column. Do not guess.

| # | Part | Why it is needed | Blocking? | Have? |
|---|------|------------------|-----------|-------|
| 1 | ESP32 DevKit (ESP32-WROOM-32) + data-capable USB cable | Runs the firmware | **Yes** | |
| 2 | ADS1115 16-bit ADC module | All analogue probes are read through it (the ESP32's own ADC is noisy, and one of its banks cannot be used while Wi-Fi is on) | **Yes** | |
| 3 | DS18B20 waterproof temperature probe + 4.7 kΩ resistor | Temperature, and the compensation used by pH and EC | **Yes** (EC eq. 4 needs it) | |
| 4 | DFRobot SEN0161-V2 pH kit (probe + board) | pH | **Yes** | |
| 5 | DFRobot SEN0244 TDS/EC board + probe | Conductivity | **Yes** | |
| 6 | DFRobot DFR0504 signal isolator | Stops EC excitation upsetting the pH reading | No: see substitute | |
| 7 | DFRobot SEN0189 turbidity sensor | Turbidity index | No: fallback level 1 | |
| 8 | 10 kΩ and 22 kΩ resistors | Divider: 4.5 V turbidity output down to 3.09 V | **Yes**, if 7 is used | |
| 9 | High-side switch for the EC board supply (logic-level P-MOSFET + NPN driver + resistors, or a small load-switch module) | Powers EC only for its own reading | No: see substitute | |
| 10 | 5 V USB power adapter (2 A), plugged into an **earth-leakage (RCD) protected** socket | Power | **Yes** | |
| 11 | Perfboard or breadboard, jumper wires, solder, heat-shrink, sealed enclosure, cable glands | Assembly | **Yes** | |
| 12 | Opaque sample cup or chamber; bench tank (5–10 L) | Turbidity needs a dark, fixed geometry | **Yes** | |
| 13 | pH buffers 4.01, 6.86 and 9.18 (or 10.01) | pH calibration (4C) | **Yes** | |
| 14 | EC standards 1,413 µS/cm and 84 µS/cm; distilled water | EC calibration (4C) | **Yes** | |
| 15 | Reference thermometer | Temperature check (H4) | **Yes** | |
| 16 | College lab pH meter and EC meter (access) | H1, H2 references | **Yes** for H1/H2 | |
| 17 | pH probe storage solution (KCl) or the cap with solution | Keeps the bulb wet | **Yes** | |
| 18 | Multimeter, soldering iron, gloves, beakers | Tools and safety | **Yes** | |
| 19 | Salt (NaCl), vinegar, baking soda, soil or kaolin, kettle, ice | Injections (4E) and H3/H4 | Needed by Day 8 | |
| 20 | Non-smart TV with HDMI + spare laptop or Raspberry Pi | TV view (4D) | Needed by Day 9 | |
| — | DFRobot SEN0237-A DO probe, sodium sulfite | **Cut from the sprint scope** | Not needed | |

The report warns that one distributor quoted a **nine-week lead time for the
pH kit**. Check items 4 and 5 first. If a blocking part cannot arrive by
Day 3, tell the group today and pick a fallback level (below).

### Safe substitutes

| Missing | Substitute | What it costs us |
|---------|-----------|------------------|
| ADS1115 | Borrow another ADS1115 (or an ADS1015 with the same library, 12-bit) | ADS1015: coarser voltage steps; say so in the report |
| DFR0504 isolator | Keep the EC board switched off while pH is read (the firmware already does this), or put the EC probe in a separate cup | Run H5 to measure the remaining pH shift |
| EC power switch (item 9) | Leave EC powered and rely on the isolator | Possible pH interference; measure it with step 5 |
| Turbidity sensor | Fallback level 1: three sensors, turbidity shown as "not fitted" | One fewer injection type (mud) |
| Reference meters | Borrow from the college lab during a booked slot | No H1/H2 result without them; report "not run" |

**Fallback levels (sprint plan):** (1) three sensors, the weak one shown as
relative or omitted; (2) bench rig with staged events; (3) simulator and
recorded data, clearly labelled.

## 2. Wiring checklist

Pins are in `firmware/aqua_node/include/config.h`. **TODO:** make them match
report Appendix A. Change `config.h` only; the bring-up programs read the same
file.

- [ ] ESP32 GND, ADS1115 GND, all sensor board GNDs joined (one common ground)
- [ ] ADS1115 **VDD to ESP32 3.3 V** (not 5 V), so I2C stays at 3.3 V logic
- [ ] ADS1115 SDA → GPIO 21, SCL → GPIO 22, ADDR → GND (address 0x48)
- [ ] pH board: V+ to 5 V, GND, signal → ADS1115 **A0**
- [ ] EC board behind the DFR0504 isolator; isolator supply through the
      high-side switch driven by GPIO 25; isolated signal → ADS1115 **A1**
- [ ] Turbidity board: V+ to 5 V; output → 10 kΩ → node → 22 kΩ → GND;
      **node** → ADS1115 **A2** (never the raw output)
- [ ] DS18B20: red 3.3 V, black GND, yellow → GPIO 4, 4.7 kΩ from yellow to 3.3 V
- [ ] ADS1115 A3 unused (was DO), leave open or tie to GND
- [ ] Electronics in the sealed box, **above splash height**; only probe
      cables go to the water side

## 3. Multimeter checks before anything touches the ADS1115

The ADS1115 is powered at 3.3 V, so no input may go above **3.6 V**
(VDD + 0.3 V). We stop at 3.3 V to keep a margin.

| # | Measure (meter on DC volts unless stated) | Expected | **Stop if** |
|---|------|----------|---------|
| 1 | Power OFF: continuity between 5 V and GND, and between 3.3 V and GND | No beep | It beeps (short circuit) |
| 2 | Power ON (USB): 5 V pin to GND | 4.75–5.25 V | Outside this range |
| 3 | 3.3 V pin to GND | 3.2–3.4 V | Outside this range |
| 4 | ADS1115 VDD pin to GND | Same as row 3 | About 5 V (wired to the wrong rail) |
| 5 | pH board signal to GND, probe in 6.86 buffer, **not yet connected to A0** | Between 0 and 3.0 V | Above 3.3 V |
| 6 | EC isolator output to GND, probe in tap water, board switched on | Between 0 and 2.3 V | Above 3.3 V |
| 7 | Turbidity **raw** output, clear water | Up to about 4.5 V (normal) | — (never connect this to A2) |
| 8 | Turbidity **divider node** to GND, clear water | About 0.6875 × raw, up to about 3.09 V | Above 3.3 V |
| 9 | DS18B20 data line to GND, idle | About 3.3 V (pull-up) | 0 V (short or missing pull-up) |
| 10 | Touch test after 5 minutes powered | Boards at room temperature | Anything hot, smell or smoke: unplug at once |

Write every reading on the bench sheet as you take it.

## 4. Bring-up steps (one small program per step)

Build and flash with PlatformIO from `firmware/bringup/`:

```bash
cd firmware/bringup
```

```bash
pio run -e step1 -t upload && pio device monitor
```

Then `step2` to `step6` the same way. Each program prints its PASS rule at
the top of its source file.

| Step | Program | Connect | PASS when |
|------|---------|---------|-----------|
| 1 | `step1_board.cpp` | ESP32 alone | Chip info prints, LED blinks, your Wi-Fi network is listed (about −75 dBm or better at the install spot) |
| 2 | `step2_i2c_ads1115.cpp` | + ADS1115; jumper A0 → GND, A1 → 3.3 V | 0x48 found; A0 ≈ 0 V; A1 agrees with the multimeter within about 1 % |
| 3 | `step3_ds18b20.cpp` | + DS18B20 | One sensor found; room temperature; never −127 or 85.00; rises when you hold the tip |
| 4 | `step4_ph.cpp` | + pH board on A0 (after check 5) | Voltage stays in 0–3.0 V, settles within about 2 min in each of 6.86 and 4.01, and the two buffers give clearly different steady voltages |
| 5 | `step5_ec_switched.cpp` | + EC board via isolator and switch on A1 | EC stays in 0–2.3 V and settles (write down the time and set `EC_SETTLE_MS`); A1 near 0 V when switched off; pH voltage with EC on vs off written down (needed for H5) |
| 6 | `step6_turbidity.cpp` | + turbidity via divider on A2 (after check 8) | Pin voltage below 3.3 V; steady in clear water in the opaque cup; falls when a little soil is stirred in |

When all six pass, flash the real firmware (4B) and send the handover message.

## 5. Handover message

```
DONE: 4A
How to run it: firmware/bringup, pio run -e stepN -t upload (N = 1..6)
What you can use now: wired and checked node; bench sheet with step results
Still missing: [parts still missing, fallback level chosen if any]
```
