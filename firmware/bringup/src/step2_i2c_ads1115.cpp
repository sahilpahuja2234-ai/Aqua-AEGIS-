// Bring-up step 2: ADS1115 on I2C, with NO probes connected.
// Wiring: ADS1115 VDD to 3.3 V (not 5 V), GND, SDA, SCL, ADDR to GND.
// Test inputs: jumper A0 to GND and A1 to 3.3 V; leave A2 and A3 open.
// PASS when: address 0x48 is found, A0 reads about 0 V, and A1 agrees with
// your multimeter's 3.3 V reading to within about 1 % (the meter's own
// accuracy is the limit of this check).
#include <Adafruit_ADS1X15.h>
#include <Arduino.h>
#include <Wire.h>

#include "config.h"

static Adafruit_ADS1115 ads;
static bool adsOk = false;

void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println("\n== Step 2: I2C scan and ADS1115 ==");
  Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL);
  int found = 0;
  for (uint8_t a = 1; a < 127; ++a) {
    Wire.beginTransmission(a);
    if (Wire.endTransmission() == 0) {
      Serial.printf("  device at 0x%02X\n", a);
      ++found;
    }
  }
  if (found == 0)
    Serial.println("  nothing found: check SDA/SCL pins, 3.3 V and GND");
  adsOk = ads.begin(ADS_I2C_ADDR, &Wire);
  if (adsOk) {
    ads.setGain(GAIN_ONE);  // +/-4.096 V range, 0.125 mV per count
    Serial.println("ADS1115 OK at 0x48 (gain +/-4.096 V)");
  } else {
    Serial.println("ADS1115 NOT found at 0x48: STOP and check wiring");
  }
}

void loop() {
  if (!adsOk) {
    delay(1000);
    return;
  }
  for (uint8_t ch = 0; ch < 4; ++ch) {
    int16_t raw = ads.readADC_SingleEnded(ch);
    Serial.printf("A%u=%7.4f V (%6d)  ", ch, ads.computeVolts(raw), raw);
  }
  Serial.println();
  delay(1000);
}
