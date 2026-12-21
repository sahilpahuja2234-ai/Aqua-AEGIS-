// Bring-up step 1: the ESP32 board alone (nothing else connected).
// PASS when: the chip info prints, the LED blinks, and the Wi-Fi scan lists
// the network the node will use, with RSSI better than about -75 dBm at the
// planned install spot.
#include <Arduino.h>
#include <WiFi.h>

#include "config.h"

void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println("\n== Step 1: board ==");
  Serial.printf("chip %s rev %d, %d core(s), %lu MHz, flash %lu bytes\n",
                ESP.getChipModel(), ESP.getChipRevision(), ESP.getChipCores(),
                (unsigned long)ESP.getCpuFreqMHz(),
                (unsigned long)ESP.getFlashChipSize());
  pinMode(PIN_STATUS_LED, OUTPUT);
  WiFi.mode(WIFI_STA);
  WiFi.disconnect();
}

void loop() {
  digitalWrite(PIN_STATUS_LED, HIGH);
  Serial.println("scanning Wi-Fi...");
  int n = WiFi.scanNetworks();
  digitalWrite(PIN_STATUS_LED, LOW);
  for (int i = 0; i < n; ++i)
    Serial.printf("  %-32s %4d dBm  ch %d\n", WiFi.SSID(i).c_str(),
                  WiFi.RSSI(i), WiFi.channel(i));
  if (n <= 0) Serial.println("  no networks found");
  WiFi.scanDelete();
  delay(5000);
}
