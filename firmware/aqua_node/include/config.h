// Node configuration that is safe to commit. Secrets live in secrets.h.
#pragma once

#define DEVICE_ID "node-01"  // fixed name from the shared contract
#define FW_VERSION "0.4.0"

// ---- Pins -----------------------------------------------------------------
// TODO(Member 4): the prompt says "keep the pins" from report Appendix A,
// which is not in the copy of the report we were given. These are the
// ESP32 DevKit defaults (I2C on 21/22). Change them to match Appendix A and
// your wiring before flashing, and keep docs/member4/4A_stocktake_bringup.md
// in step with this file.
#define PIN_I2C_SDA 21
#define PIN_I2C_SCL 22
#define PIN_ONEWIRE 4        // DS18B20 data, 4.7 kOhm pull-up to 3.3 V
#define PIN_EC_POWER 25      // drives the high-side switch for the EC board
#define EC_POWER_ON HIGH     // level that turns the EC board on
#define PIN_STATUS_LED 2     // on-board LED on most DevKits

// ---- ADS1115 (report V-F) ---------------------------------------------------
#define ADS_I2C_ADDR 0x48    // ADDR pin to GND
#define ADS_CH_PH 0          // SEN0161-V2, 0-3.0 V
#define ADS_CH_TDS 1         // SEN0244 behind the signal isolator, 0-2.3 V
#define ADS_CH_TURB 2        // SEN0189 through the 10k/22k divider
// Channel 3 was for the DO probe, which is cut from the sprint scope.

// 22 / (10 + 22) = 0.6875 brings 4.5 V down to 3.09 V (report V-F). The
// node sends v_turb at the pin; this ratio is for printing probe volts.
#define TURB_DIVIDER_RATIO 0.6875f

// ---- Sampling (report V-F) ---------------------------------------------------
#define READING_PERIOD_MS 60000UL  // one reading every 60 s
#define SAMPLES_PER_CHANNEL 30     // middle half is averaged
// TODO(Member 4): time for the EC board output to settle after power-on.
// Measure it with bring-up step 5 and put the value here.
#define EC_SETTLE_MS 2000UL

// ---- Buffer, network and watchdog --------------------------------------------
#define BUFFER_MAX_LINES 2000      // about 33 h at one reading per minute
#define FLUSH_MAX_PER_LOOP 20      // lines sent per loop pass
#define HTTP_TIMEOUT_MS 8000
#define WIFI_RETRY_MS 15000UL      // wait between reconnect attempts
#define WDT_TIMEOUT_S 30           // reboot if the loop hangs (Wi-Fi or I2C)
#define REJECT_LOG_MAX_BYTES 16384
#define NTP_SERVER_1 "pool.ntp.org"
#define NTP_SERVER_2 "time.google.com"
#define MIN_VALID_EPOCH 1767225600L  // 2026-01-01: clock is not set before this
