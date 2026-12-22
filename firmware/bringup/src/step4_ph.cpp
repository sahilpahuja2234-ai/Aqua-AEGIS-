// Bring-up step 4: pH probe (SEN0161-V2) into ADS1115 A0.
// Before connecting the signal wire to A0, power the pH board and measure
// its signal pin with the multimeter: it must be between 0 and 3.0 V.
// PASS when: in 6.86 buffer, then 4.01 buffer (rinse between them), the
// voltage settles within about 2 minutes (vendor response time) and the two
// buffers give clearly different, steady voltages. Write both on the bench
// sheet; they are NOT calibration points yet (that is prompt 4C).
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
  Serial.println("\n== Step 4: pH voltage on A0 ==");
  Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL);
  if (!ads.begin(ADS_I2C_ADDR, &Wire)) {
    Serial.println("ADS1115 not found: go back to step 2");
    while (true) delay(1000);
  }
  ads.setGain(GAIN_ONE);
}

void loop() {
  float v = readMiddleHalf(ADS_CH_PH);
  Serial.printf("t=%lus  v_ph=%.4f V%s\n", millis() / 1000UL, v,
                (v < 0.0f || v > 3.05f) ? "  OUT OF 0-3.0 V: STOP" : "");
  delay(2000);
}
