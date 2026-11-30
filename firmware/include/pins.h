#pragma once

// Pin assignment for ESP32 DevKit V1 (30 pin) — matches Lehim El Kitabi (rev. 19.11)
// and docs/PINOUT.md.

#include <cstdint>

namespace pins {

// I2C bus shared by GY-521 (MPU6050 clone), GY-BME280, GY-530 (VL53L0X)
constexpr uint8_t kI2cSda = 21;
constexpr uint8_t kI2cScl = 22;
// VL53L0X XSHUT: open-drain style only (reset: OUTPUT+LOW, run: INPUT). Never drive HIGH (2.8V side).
constexpr uint8_t kTofXshut = 25;
// Optional sensor interrupt inputs (GPIO 34-39 are input-only, no internal pull-up)
constexpr uint8_t kMpuInt = 34;
constexpr uint8_t kTofGpio1 = 35;

// GNSS on UART2 (ESP RX <- GNSS TX green wire, ESP TX -> GNSS RX yellow wire)
constexpr uint8_t kGnssRx = 16;
constexpr uint8_t kGnssTx = 17;

// microSD on VSPI (GPIO 5 is an unused strapping pin)
constexpr uint8_t kSdCs = 4;
constexpr uint8_t kSdSck = 18;
constexpr uint8_t kSdMiso = 19;
constexpr uint8_t kSdMosi = 23;

// Status LEDs (active HIGH through 330 ohm) and marker button (INPUT_PULLUP, active LOW to GND)
constexpr uint8_t kLedFix = 26;    // green (J9)
constexpr uint8_t kLedLog = 33;    // blue  (J10)
constexpr uint8_t kLedError = 32;  // red   (J11)
constexpr uint8_t kButton = 27;    // button (J8)

}  // namespace pins
