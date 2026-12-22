// Bring-up step 3: DS18B20 waterproof temperature probe.
// Wiring: red to 3.3 V, black to GND, yellow (data) to PIN_ONEWIRE, with a
// 4.7 kOhm pull-up resistor from data to 3.3 V.
// PASS when: one sensor is found, it reads room temperature (compare with a
// thermometer), never shows -127 or 85.00, and rises when you hold the tip.
#include <Arduino.h>
#include <DallasTemperature.h>
#include <OneWire.h>

#include "NodeMath.h"
#include "config.h"

static OneWire oneWire(PIN_ONEWIRE);
static DallasTemperature sensors(&oneWire);

void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println("\n== Step 3: DS18B20 ==");
  sensors.begin();
  sensors.setResolution(12);
  Serial.printf("found %d sensor(s) on GPIO %d\n", sensors.getDeviceCount(),
                PIN_ONEWIRE);
}

void loop() {
  sensors.requestTemperatures();
  float t = sensors.getTempCByIndex(0);
  if (nodemath::tempIsFault(t))
    Serial.printf("T=%.2f C  FAULT (-127 = not connected, 85 = power-on "
                  "value): check data wire and pull-up\n", t);
  else
    Serial.printf("T=%.2f C\n", t);
  delay(1000);
}
