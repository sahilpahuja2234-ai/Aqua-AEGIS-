// Bring-up step 6: turbidity board (SEN0189) through the 10k/22k divider
// into ADS1115 A2. The board runs on 5 V and its output can reach 4.5 V, so
// it must NEVER reach A2 without the divider (ADS1115 input limit 3.6 V).
// Before connecting to A2: power the board, put the probe in clear water and
// measure the divider's middle point with the multimeter. It must be below
// 3.3 V (expected about 3.09 V at 4.5 V out). If it is higher: STOP.
// PASS when: the pin voltage stays below 3.3 V, the probe voltage is steady
// in clear water inside the opaque cup, and it falls when a little soil or
// kaolin is stirred in (output falls as turbidity rises).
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
  Serial.println("\n== Step 6: turbidity through the divider on A2 ==");
  Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL);
  if (!ads.begin(ADS_I2C_ADDR, &Wire)) {
    Serial.println("ADS1115 not found: go back to step 2");
    while (true) delay(1000);
  }
  ads.setGain(GAIN_ONE);
}

void loop() {
  float pin = readMiddleHalf(ADS_CH_TURB);
  Serial.printf("pin=%.4f V  probe=%.4f V%s\n", pin, pin / TURB_DIVIDER_RATIO,
                pin > 3.3f ? "  PIN ABOVE 3.3 V: STOP and check divider" : "");
  delay(2000);
}
