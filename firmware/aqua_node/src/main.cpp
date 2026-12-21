// Aqua Aegis sensor node firmware (node-01).
//
// Every 60 s: read temperature (DS18B20), then pH and turbidity through the
// ADS1115, then power the EC board, read it last and power it off again
// (report V-F). Each channel takes 30 samples and averages the middle half.
// The reading is appended to a flash buffer FIRST and only then sent, so a
// Wi-Fi cut, a server outage or a reboot loses nothing (see OfflineBuffer.h).
//
// Payload (ingest/app.py Reading): device_id, ts, temp_c, ph, ec_us_cm,
// turb_ntu, v_ph, v_tds, v_turb, rssi, uptime_s, fw. ts is an integer: UTC
// epoch seconds at the start of sampling. Any value the node cannot produce
// honestly is sent as JSON null:
//   - ph and ec_us_cm are null until calibration constants are stored (CAL);
//   - ec_us_cm is null when the temperature reading is a fault;
//   - turb_ntu is always null: there is no NTU calibration (report V-G). The
//     server derives the relative turbidity index from v_turb.
// Raw voltages always travel, so the server can recompute any value later.
//   v_ph, v_tds, v_turb: volts at the ADS1115 inputs. v_turb is after the
//   10k/22k divider, as db/schema.sql says; probe volts = v_turb / 0.6875.
//   (The server's FAULT_* check compares these with the 3.3 V rail, so
//   probe-side turbidity volts, up to about 4.5 V, would always look faulty.)
//
// Serial commands (115200 baud, end with Enter). Type HELP for the list.

#include <Adafruit_ADS1X15.h>
#include <Arduino.h>
#include <ArduinoJson.h>
#include <DallasTemperature.h>
#include <HTTPClient.h>
#include <LittleFS.h>
#include <OneWire.h>
#include <Preferences.h>
#include <WiFi.h>
#include <Wire.h>
#include <esp_task_wdt.h>
#include <math.h>
#include <time.h>

#include "NodeMath.h"
#include "OfflineBuffer.h"
#include "config.h"

#if __has_include("secrets.h")
#include "secrets.h"
#else
#error "Copy include/secrets.h.example to include/secrets.h and fill it in."
#endif

// ---------------------------------------------------------------------------
// Globals
// ---------------------------------------------------------------------------
static Adafruit_ADS1115 ads;
static OneWire oneWire(PIN_ONEWIRE);
static DallasTemperature tempSensor(&oneWire);
static Preferences prefs;

static OfflineBuffer buffer("/littlefs/buf.jsonl", "/littlefs/buf.off",
                            "/littlefs/buf.tmp", BUFFER_MAX_LINES);
static const char* kRejectLog = "/littlefs/rejects.log";

static bool adsOk = false;
static bool fsOk = false;
static unsigned long lastReadingMs = 0;
static bool firstReadingDone = false;
static unsigned long lastWifiAttemptMs = 0;
static unsigned long skippedNoClock = 0;
static unsigned long sentOk = 0, rejected422 = 0;
static int lastHttpCode = 0;

// Calibration constants, loaded from NVS. NAN means "not calibrated".
struct Calibration {
  float ph_m = NAN, ph_c = NAN;  // pH = ph_m * v_ph + ph_c
  float ec_g = NAN;              // gain g in eq. (5)
  float t_off = 0.0f;            // added to DS18B20 reading (0 = no offset)
  float v_clear = NAN;           // clear-water turbidity voltage, eq. (7)
  String date;                   // date of the calibration these came from
} cal;

struct Reading {
  time_t ts = 0;
  float temp_c = NAN, ph = NAN, ec = NAN;
  float v_ph = NAN, v_tds = NAN, v_turb = NAN;
  bool tempFault = true;
};

// ---------------------------------------------------------------------------
// Watchdog (API changed in Arduino-ESP32 3.x)
// ---------------------------------------------------------------------------
static void watchdogBegin() {
#if defined(ESP_ARDUINO_VERSION_MAJOR) && ESP_ARDUINO_VERSION_MAJOR >= 3
  esp_task_wdt_config_t cfg = {};
  cfg.timeout_ms = WDT_TIMEOUT_S * 1000;
  cfg.idle_core_mask = 0;
  cfg.trigger_panic = true;
  esp_task_wdt_reconfigure(&cfg);
#else
  esp_task_wdt_init(WDT_TIMEOUT_S, true);
#endif
  esp_task_wdt_add(NULL);
}

static inline void feedWatchdog() { esp_task_wdt_reset(); }

// Delay that keeps the watchdog fed.
static void safeDelay(unsigned long ms) {
  unsigned long start = millis();
  while (millis() - start < ms) {
    feedWatchdog();
    delay(10);
  }
}

// ---------------------------------------------------------------------------
// Calibration storage (NVS)
// ---------------------------------------------------------------------------
static void loadCalibration() {
  prefs.begin("cal", true);
  cal.ph_m = prefs.getFloat("ph_m", NAN);
  cal.ph_c = prefs.getFloat("ph_c", NAN);
  cal.ec_g = prefs.getFloat("ec_g", NAN);
  cal.t_off = prefs.getFloat("t_off", 0.0f);
  cal.v_clear = prefs.getFloat("v_clear", NAN);
  cal.date = prefs.getString("date", "");
  prefs.end();
}

static void printCalibration() {
  Serial.printf("CAL ph_m=%.6f ph_c=%.6f ec_g=%.6f t_off=%.3f v_clear=%.4f "
                "date=%s\n",
                cal.ph_m, cal.ph_c, cal.ec_g, cal.t_off, cal.v_clear,
                cal.date.length() ? cal.date.c_str() : "(none)");
}

static bool setCalibrationValue(const String& key, float value) {
  static const char* keys[] = {"ph_m", "ph_c", "ec_g", "t_off", "v_clear"};
  bool known = false;
  for (const char* k : keys) known = known || key == k;
  if (!known || isnan(value) || isinf(value)) return false;
  prefs.begin("cal", false);
  prefs.putFloat(key.c_str(), value);
  prefs.end();
  loadCalibration();
  return true;
}

// ---------------------------------------------------------------------------
// Sensors
// ---------------------------------------------------------------------------
static float readChannelVolts(uint8_t channel) {
  if (!adsOk) return NAN;
  float s[SAMPLES_PER_CHANNEL];
  for (int i = 0; i < SAMPLES_PER_CHANNEL; ++i) {
    int16_t raw = ads.readADC_SingleEnded(channel);
    s[i] = ads.computeVolts(raw);
    feedWatchdog();
  }
  return nodemath::middleHalfMean(s, SAMPLES_PER_CHANNEL);
}

static Reading takeReading() {
  Reading r;
  r.ts = time(nullptr);

  // 1. Temperature first: pH and EC need it.
  tempSensor.requestTemperatures();  // blocks for about 750 ms at 12 bits
  float t = tempSensor.getTempCByIndex(0);
  r.tempFault = nodemath::tempIsFault(t);
  // A fault value is sent unchanged so the server records the fault flag.
  r.temp_c = r.tempFault ? t : t + cal.t_off;

  // 2. pH and turbidity while the EC board is off (no AC excitation).
  r.v_ph = readChannelVolts(ADS_CH_PH);
  r.v_turb = readChannelVolts(ADS_CH_TURB);  // at the pin, after the divider

  // 3. EC last, powered only for its own reading (report V-F).
  digitalWrite(PIN_EC_POWER, EC_POWER_ON);
  safeDelay(EC_SETTLE_MS);
  r.v_tds = readChannelVolts(ADS_CH_TDS);
  digitalWrite(PIN_EC_POWER, !EC_POWER_ON);

  // 4. Conversions, only when calibrated and inputs are valid.
  if (!isnan(cal.ph_m) && !isnan(cal.ph_c) && !isnan(r.v_ph))
    r.ph = nodemath::phFromVoltage(r.v_ph, cal.ph_m, cal.ph_c);
  if (!isnan(cal.ec_g) && !isnan(r.v_tds) && !r.tempFault)
    r.ec = nodemath::ec25(r.v_tds, r.temp_c, cal.ec_g);
  return r;
}

// ---------------------------------------------------------------------------
// JSON
// ---------------------------------------------------------------------------
static void putNumber(JsonDocument& doc, const char* key, float v,
                      unsigned int decimals) {
  if (isnan(v) || isinf(v))
    doc[key] = nullptr;
  else
    doc[key] = serialized(String(v, decimals));
}

static size_t toJson(const Reading& r, char* out, size_t cap) {
  JsonDocument doc;
  doc["device_id"] = DEVICE_ID;
  doc["ts"] = (int64_t)r.ts;  // epoch seconds, UTC
  putNumber(doc, "temp_c", r.temp_c, 2);
  putNumber(doc, "ph", r.ph, 3);
  putNumber(doc, "ec_us_cm", r.ec, 1);
  doc["turb_ntu"] = nullptr;  // no NTU calibration: see header comment
  putNumber(doc, "v_ph", r.v_ph, 4);
  putNumber(doc, "v_tds", r.v_tds, 4);
  putNumber(doc, "v_turb", r.v_turb, 4);
  if (WiFi.status() == WL_CONNECTED)
    doc["rssi"] = WiFi.RSSI();
  else
    doc["rssi"] = nullptr;
  doc["uptime_s"] = (uint32_t)(millis() / 1000UL);
  doc["fw"] = FW_VERSION;
  return serializeJson(doc, out, cap);
}

// ---------------------------------------------------------------------------
// Network
// ---------------------------------------------------------------------------
static bool clockIsSet() { return time(nullptr) >= MIN_VALID_EPOCH; }

static void maintainWifi() {
  if (WiFi.status() == WL_CONNECTED) return;
  unsigned long now = millis();
  if (lastWifiAttemptMs != 0 && now - lastWifiAttemptMs < WIFI_RETRY_MS)
    return;
  lastWifiAttemptMs = now;
  Serial.println("WIFI reconnecting");
  WiFi.disconnect();
  WiFi.begin(WIFI_SSID, WIFI_PASS);
}

static void logReject(int code, const char* line) {
  Serial.printf("REJECT %d %s\n", code, line);
  if (!fsOk) return;
  FILE* f = fopen(kRejectLog, "a");
  if (!f) return;
  fprintf(f, "%ld %d %s\n", (long)time(nullptr), code, line);
  long size = ftell(f);
  fclose(f);
  if (size > REJECT_LOG_MAX_BYTES) {
    // Keep the log bounded: rotate to a single old copy.
    remove("/littlefs/rejects.old");
    rename(kRejectLog, "/littlefs/rejects.old");
  }
}

// Returns the HTTP status, or a negative HTTPClient error code.
static int postLine(const char* line) {
  HTTPClient http;
  http.setTimeout(HTTP_TIMEOUT_MS);
  if (!http.begin(INGEST_URL)) return -1;
  http.addHeader("Content-Type", "application/json");
  http.addHeader("X-API-Key", NODE01_KEY);
  int code = http.POST((uint8_t*)line, strlen(line));
  http.end();
  return code;
}

// Sends the oldest buffered lines. 200 pops; 422 is logged and popped so it
// cannot block later readings; anything else (401, 5xx, timeout) stops and
// keeps the line for the next pass.
static void flushBuffer() {
  if (!fsOk || WiFi.status() != WL_CONNECTED) return;
  char line[OfflineBuffer::kMaxLine + 2];
  for (int i = 0; i < FLUSH_MAX_PER_LOOP && buffer.size() > 0; ++i) {
    feedWatchdog();
    if (!buffer.peek(line, sizeof line)) return;
    int code = postLine(line);
    lastHttpCode = code;
    if (code == 200) {
      buffer.pop();
      ++sentOk;
    } else if (code == 422) {
      logReject(code, line);
      buffer.pop();
      ++rejected422;
    } else {
      if (code == 401) Serial.println("HTTP 401: check NODE01_KEY");
      else Serial.printf("HTTP %d: will retry\n", code);
      return;
    }
  }
}

// ---------------------------------------------------------------------------
// Serial commands
// ---------------------------------------------------------------------------
static void printHelp() {
  Serial.println(
      "Commands:\n"
      "  HELP                 this list\n"
      "  STATUS               Wi-Fi, clock, buffer and send counters\n"
      "  RAW                  take one reading now and print it (not sent)\n"
      "  CAL SHOW             print stored calibration constants\n"
      "  CAL SET <key> <val>  key: ph_m ph_c ec_g t_off v_clear\n"
      "  CAL DATE <text>      record the calibration date (e.g. 2026-12-07)\n"
      "  CAL CLEAR            erase all calibration constants\n"
      "  REJECTS              print the HTTP 422 reject log\n"
      "  REBOOT               restart the node");
}

static void printStatus() {
  Serial.printf(
      "STATUS fw=%s wifi=%s rssi=%d clock=%s buffer=%u dropped_for_cap=%u "
      "sent=%lu rejected=%lu last_http=%d skipped_no_clock=%lu ads=%s fs=%s "
      "uptime_s=%lu\n",
      FW_VERSION, WiFi.status() == WL_CONNECTED ? "up" : "down",
      WiFi.status() == WL_CONNECTED ? WiFi.RSSI() : 0,
      clockIsSet() ? "set" : "NOT SET", (unsigned)buffer.size(),
      (unsigned)buffer.droppedForCap(), sentOk, rejected422, lastHttpCode,
      skippedNoClock, adsOk ? "ok" : "FAIL", fsOk ? "ok" : "FAIL",
      millis() / 1000UL);
}

static void printRejectLog() {
  FILE* f = fsOk ? fopen(kRejectLog, "r") : nullptr;
  if (!f) {
    Serial.println("(no rejects)");
    return;
  }
  char line[OfflineBuffer::kMaxLine + 40];
  while (fgets(line, sizeof line, f)) Serial.print(line);
  fclose(f);
}

static void handleCommand(String cmd) {
  cmd.trim();
  if (cmd.length() == 0) return;
  String upper = cmd;
  upper.toUpperCase();
  if (upper == "HELP") {
    printHelp();
  } else if (upper == "STATUS") {
    printStatus();
  } else if (upper == "RAW") {
    Reading r = takeReading();
    char json[OfflineBuffer::kMaxLine + 2];
    toJson(r, json, sizeof json);
    Serial.printf("RAW v_ph=%.4f v_tds=%.4f v_turb=%.4f temp_c=%.2f%s\n",
                  r.v_ph, r.v_tds, r.v_turb, r.temp_c,
                  r.tempFault ? " (TEMP FAULT)" : "");
    if (!isnan(cal.v_clear) && !isnan(r.v_turb))
      Serial.printf("RAW turbidity_index=%.1f %%\n",
                    nodemath::turbidityIndex(r.v_turb, cal.v_clear));
    Serial.printf("RAW json=%s\n", json);
  } else if (upper == "CAL SHOW") {
    printCalibration();
  } else if (upper == "CAL CLEAR") {
    prefs.begin("cal", false);
    prefs.clear();
    prefs.end();
    loadCalibration();
    Serial.println("CAL cleared");
    printCalibration();
  } else if (upper.startsWith("CAL SET ")) {
    String rest = cmd.substring(8);
    rest.trim();
    int sp = rest.indexOf(' ');
    String key = sp > 0 ? rest.substring(0, sp) : "";
    String val = sp > 0 ? rest.substring(sp + 1) : "";
    val.trim();
    char* end = nullptr;
    float v = strtof(val.c_str(), &end);
    bool parsed = val.length() > 0 && end && *end == '\0';
    if (parsed && setCalibrationValue(key, v)) {
      Serial.printf("CAL stored %s=%.6f\n", key.c_str(), v);
    } else {
      Serial.println("CAL error: use CAL SET <ph_m|ph_c|ec_g|t_off|v_clear> "
                     "<number>");
    }
  } else if (upper.startsWith("CAL DATE ")) {
    String d = cmd.substring(9);
    d.trim();
    prefs.begin("cal", false);
    prefs.putString("date", d);
    prefs.end();
    loadCalibration();
    Serial.printf("CAL date=%s\n", cal.date.c_str());
  } else if (upper == "REJECTS") {
    printRejectLog();
  } else if (upper == "REBOOT") {
    Serial.println("rebooting");
    delay(100);
    ESP.restart();
  } else {
    Serial.println("unknown command; type HELP");
  }
}

static void pollSerial() {
  static String pending;
  while (Serial.available()) {
    char c = (char)Serial.read();
    if (c == '\n' || c == '\r') {
      if (pending.length()) handleCommand(pending);
      pending = "";
    } else if (pending.length() < 120) {
      pending += c;
    }
  }
}

// ---------------------------------------------------------------------------
// Arduino entry points
// ---------------------------------------------------------------------------
void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.printf("\nAqua Aegis %s fw %s\n", DEVICE_ID, FW_VERSION);
  watchdogBegin();

  pinMode(PIN_EC_POWER, OUTPUT);
  digitalWrite(PIN_EC_POWER, !EC_POWER_ON);
  pinMode(PIN_STATUS_LED, OUTPUT);

  loadCalibration();
  printCalibration();

  // Mount at /littlefs so plain C stdio (used by OfflineBuffer) works.
  fsOk = LittleFS.begin(true, "/littlefs");
  if (fsOk) {
    buffer.begin();
    Serial.printf("buffer: %u line(s) waiting\n", (unsigned)buffer.size());
  } else {
    Serial.println("ERROR: LittleFS mount failed; readings cannot be buffered");
  }

  Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL);
  Wire.setTimeOut(50);  // ms: a stuck bus returns instead of hanging
  adsOk = ads.begin(ADS_I2C_ADDR, &Wire);
  if (adsOk) ads.setGain(GAIN_ONE);  // +/-4.096 V, 0.125 mV per count
  else Serial.println("ERROR: ADS1115 not found at 0x48 (run bring-up step 2)");

  tempSensor.begin();
  tempSensor.setResolution(12);

  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  lastWifiAttemptMs = millis();
  configTime(0, 0, NTP_SERVER_1, NTP_SERVER_2);  // timestamps are UTC

  printHelp();
}

void loop() {
  feedWatchdog();
  pollSerial();
  maintainWifi();

  unsigned long now = millis();
  if (!firstReadingDone || now - lastReadingMs >= READING_PERIOD_MS) {
    if (!clockIsSet()) {
      // No trustworthy timestamp yet (needs Wi-Fi once after each boot).
      // Wait without consuming the slot; count it so STATUS shows the gap.
      static unsigned long lastWarn = 0;
      if (now - lastWarn >= READING_PERIOD_MS) {
        lastWarn = now;
        if (firstReadingDone) ++skippedNoClock;
        Serial.println("waiting for clock (NTP) before taking readings");
      }
    } else {
      lastReadingMs = now;
      firstReadingDone = true;
      digitalWrite(PIN_STATUS_LED, HIGH);
      Reading r = takeReading();
      digitalWrite(PIN_STATUS_LED, LOW);
      char json[OfflineBuffer::kMaxLine + 2];
      size_t n = toJson(r, json, sizeof json);
      if (n == 0 || n > OfflineBuffer::kMaxLine) {
        Serial.println("ERROR: reading did not fit in a buffer line");
      } else if (!fsOk || !buffer.append(json)) {
        // Last resort when flash is unusable: try to send directly.
        Serial.println("ERROR: buffer append failed; sending directly");
        if (WiFi.status() == WL_CONNECTED) {
          int code = postLine(json);
          if (code == 422) logReject(code, json);
        }
      }
      Serial.println(json);
    }
  }

  flushBuffer();
  delay(20);
}
