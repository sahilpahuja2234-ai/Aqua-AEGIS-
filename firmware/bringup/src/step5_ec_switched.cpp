// Bring-up step 5: EC/TDS board (SEN0244) behind the signal isolator, on a
// switched supply, into ADS1115 A1. pH probe stays on A0.
// Put both probes in the same cup of tap water.
// The program repeats: EC board OFF -> read pH; EC board ON -> log the EC
// voltage every 250 ms for 10 s, and read pH again while EC is on.
// PASS when: the EC voltage stays within 0-2.3 V, it settles (note how many
// ms that takes and set EC_SETTLE_MS in config.h), the board is really off
// when switched off (A1 near 0 V), and you have written down the pH voltage
// with EC off and on (the report's H5 check wants the pH shift <= 0.05 pH).
#include <Adafruit_ADS1X15.h>
#include <Arduino.h>
#include <Wire.h>

#include "NodeMath.h"
#include "config.h"

static Adafruit_ADS1115 ads;

static float readMiddleHalf(uint8_t ch) {
  float s[SAMPLES_PER_CHANNEL];
  for (int i = 0; i < SAMPLES_PER_CHANNEL; ++i)
    s[i] = ads.computeVolts(ads.readADC_SingleEnded(ch));
  return nodemath::middleHalfMean(s, SAMPLES_PER_CHANNEL);
}

void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println("\n== Step 5: switched EC board and pH interference ==");
  pinMode(PIN_EC_POWER, OUTPUT);
  digitalWrite(PIN_EC_POWER, !EC_POWER_ON);
  Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL);
  if (!ads.begin(ADS_I2C_ADDR, &Wire)) {
    Serial.println("ADS1115 not found: go back to step 2");
    while (true) delay(1000);
  }
  ads.setGain(GAIN_ONE);
}

void loop() {
  digitalWrite(PIN_EC_POWER, !EC_POWER_ON);
  delay(3000);
  float phOff = readMiddleHalf(ADS_CH_PH);
  float ecOff = ads.computeVolts(ads.readADC_SingleEnded(ADS_CH_TDS));
  Serial.printf("EC OFF: v_ph=%.4f V  v_tds=%.4f V (should be near 0)\n",
                phOff, ecOff);

  digitalWrite(PIN_EC_POWER, EC_POWER_ON);
  unsigned long t0 = millis();
  while (millis() - t0 < 10000UL) {
    float v = ads.computeVolts(ads.readADC_SingleEnded(ADS_CH_TDS));
    Serial.printf("  +%5lu ms  v_tds=%.4f V%s\n", millis() - t0, v,
                  v > 2.35f ? "  ABOVE 2.3 V: STOP" : "");
    delay(250);
  }
  float phOn = readMiddleHalf(ADS_CH_PH);
  float ecOn = readMiddleHalf(ADS_CH_TDS);
  Serial.printf("EC ON:  v_ph=%.4f V (shift %+.4f V)  v_tds=%.4f V\n\n", phOn,
                phOn - phOff, ecOn);
  digitalWrite(PIN_EC_POWER, !EC_POWER_ON);
  delay(5000);
}
