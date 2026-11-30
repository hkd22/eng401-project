// Real sensor drivers, compiled only for USE_MOCK=0.
#if !USE_MOCK

#include "real_devices.h"

#include <Arduino.h>
#include <FS.h>
#include <SD.h>
#include <SPI.h>
#include <Wire.h>

#include <cmath>

#include "pins.h"

namespace drivers {

namespace {
constexpr uint32_t kTofPeriodMs = 100;
constexpr uint32_t kSdSpiHz = 4000000;
constexpr uint32_t kSdSpiFallbackHz = 1000000;
constexpr size_t kGnssRxBuffer = 2048;  // ~1-2 s of NMEA at 115200 baud
constexpr float kGravity = 9.80665f;
constexpr float kMpuAccelScale = kGravity / 8192.0f;  // +/-4 g (AFS_SEL = 1)
constexpr float kMpuGyroScale = 1.0f / 65.5f;       // +/-500 deg/s (FS_SEL = 1)
File gFile;  // SD.h keeps file objects by value

bool writeI2cReg(uint8_t addr, uint8_t reg, uint8_t val) {
  Wire.beginTransmission(addr);
  Wire.write(reg);
  Wire.write(val);
  return Wire.endTransmission() == 0;
}

bool readI2cRegs(uint8_t addr, uint8_t reg, uint8_t* buf, size_t len) {
  Wire.beginTransmission(addr);
  Wire.write(reg);
  if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom(addr, static_cast<uint8_t>(len)) != len) return false;
  for (size_t i = 0; i < len; ++i) buf[i] = static_cast<uint8_t>(Wire.read());
  return true;
}

int16_t be16(const uint8_t* p) {
  return static_cast<int16_t>((static_cast<uint16_t>(p[0]) << 8) | p[1]);
}
}  // namespace

// ---------------------------------------------------------------- GNSS

bool UartGnss::begin(uint32_t baud) {
  port_.end();
  port_.setRxBufferSize(kGnssRxBuffer);  // must precede begin()
  port_.begin(baud, SERIAL_8N1, pins::kGnssRx, pins::kGnssTx);
  return true;
}

size_t UartGnss::read(char* buf, size_t maxLen) {
  size_t n = 0;
  while (n < maxLen && port_.available() > 0) buf[n++] = static_cast<char>(port_.read());
  return n;
}

// ---------------------------------------------------------------- MPU6050 (incl. 0x70 clones)

hal::Status Mpu6050Imu::begin() {
  ready_ = false;
  addr_ = 0;
  whoAmI_ = 0;

  for (uint8_t candidate : {uint8_t{0x68}, uint8_t{0x69}}) {
    uint8_t who = 0;
    if (readI2cRegs(candidate, 0x75, &who, 1) && (who == 0x68 || who == 0x70)) {
      addr_ = candidate;
      whoAmI_ = who;
      break;
    }
  }
  if (addr_ == 0) return hal::Status::NotFound;

  // Raw register configuration works for both original MPU6050 (0x68) and clones (0x70).
  bool ok = writeI2cReg(addr_, 0x6B, 0x00) &&  // PWR_MGMT_1: wake up
            writeI2cReg(addr_, 0x1A, 0x04) &&  // CONFIG: DLPF ~20 Hz
            writeI2cReg(addr_, 0x1B, 0x08) &&  // GYRO_CONFIG: +/-500 deg/s
            writeI2cReg(addr_, 0x1C, 0x08);    // ACCEL_CONFIG: +/-4 g (8192 LSB/g)
  if (!ok) return hal::Status::NotFound;
  ready_ = true;
  return hal::Status::Ok;
}

hal::Status Mpu6050Imu::read(hal::ImuSample& s) {
  if (!ready_) return hal::Status::NotFound;
  uint8_t raw[14];
  if (!readI2cRegs(addr_, 0x3B, raw, sizeof(raw))) return hal::Status::ReadError;

  const int16_t axRaw = be16(&raw[0]);
  const int16_t ayRaw = be16(&raw[2]);
  const int16_t azRaw = be16(&raw[4]);
  const int16_t tempRaw = be16(&raw[6]);
  const int16_t gxRaw = be16(&raw[8]);
  const int16_t gyRaw = be16(&raw[10]);
  const int16_t gzRaw = be16(&raw[12]);

  // All-zero accel indicates the chip reset to sleep mode (e.g., brownout) or bus glitch.
  if (axRaw == 0 && ayRaw == 0 && azRaw == 0) return hal::Status::ReadError;

  s.ax = static_cast<float>(axRaw) * kMpuAccelScale;
  s.ay = static_cast<float>(ayRaw) * kMpuAccelScale;
  s.az = static_cast<float>(azRaw) * kMpuAccelScale;
  s.gx = static_cast<float>(gxRaw) * kMpuGyroScale;
  s.gy = static_cast<float>(gyRaw) * kMpuGyroScale;
  s.gz = static_cast<float>(gzRaw) * kMpuGyroScale;
  s.tempC = (whoAmI_ == 0x70) ? (static_cast<float>(tempRaw) / 333.87f + 21.0f)
                              : (static_cast<float>(tempRaw) / 340.0f + 36.53f);
  return hal::Status::Ok;
}

// ---------------------------------------------------------------- BME280

hal::Status Bme280Env::begin() {
  ready_ = bme_.begin(0x76, &Wire) || bme_.begin(0x77, &Wire);
  if (!ready_) return hal::Status::NotFound;
  // Normal mode: the chip measures continuously, reads never wait.
  bme_.setSampling(Adafruit_BME280::MODE_NORMAL, Adafruit_BME280::SAMPLING_X2,
                   Adafruit_BME280::SAMPLING_X16, Adafruit_BME280::SAMPLING_X1,
                   Adafruit_BME280::FILTER_X4, Adafruit_BME280::STANDBY_MS_62_5);
  return hal::Status::Ok;
}

hal::Status Bme280Env::read(hal::EnvSample& s) {
  if (!ready_) return hal::Status::NotFound;
  s.tempC = bme_.readTemperature();
  s.pressureHpa = bme_.readPressure() / 100.0f;
  s.humidityPct = bme_.readHumidity();
  // A disconnected chip reads back as NAN or garbage: reject implausible values.
  bool ok = std::isfinite(s.tempC) && s.tempC > -40 && s.tempC < 85 && s.pressureHpa > 300 &&
            s.pressureHpa < 1100 && s.humidityPct >= 0 && s.humidityPct <= 100;
  return ok ? hal::Status::Ok : hal::Status::ReadError;
}

// ---------------------------------------------------------------- VL53L0X

hal::Status Vl53l0xRange::begin() {
  // Open-drain style XSHUT control: module pull-up keeps it at 2.8 V; never drive HIGH.
  digitalWrite(pins::kTofXshut, LOW);
  pinMode(pins::kTofXshut, OUTPUT);
  vTaskDelay(pdMS_TO_TICKS(2));
  pinMode(pins::kTofXshut, INPUT);
  vTaskDelay(pdMS_TO_TICKS(5));

  tof_.setBus(&Wire);
  tof_.setTimeout(50);
  ready_ = tof_.init();
  if (!ready_) return hal::Status::NotFound;
  tof_.startContinuous(kTofPeriodMs);
  return hal::Status::Ok;
}

// Non-blocking replacement for readRangeContinuousMillimeters(), which waits
// for the measurement: check the interrupt flag and return NotReady if unset.
hal::Status Vl53l0xRange::poll(hal::RangeSample& s) {
  if (!ready_) return hal::Status::NotFound;
  uint8_t irq = tof_.readReg(VL53L0X::RESULT_INTERRUPT_STATUS);
  if (tof_.last_status != 0) return hal::Status::ReadError;
  if ((irq & 0x07) == 0) return hal::Status::NotReady;
  uint16_t mm = tof_.readReg16Bit(VL53L0X::RESULT_RANGE_STATUS + 10);
  tof_.writeReg(VL53L0X::SYSTEM_INTERRUPT_CLEAR, 0x01);
  if (tof_.last_status != 0) return hal::Status::ReadError;
  s.valid = mm > 0 && mm < 8190;  // 8190/8191 = no target
  s.mm = s.valid ? mm : 0;
  return hal::Status::Ok;
}

// ---------------------------------------------------------------- SD card

bool SdStorage::begin() {
  SD.end();  // allows re-mounting after the card was pulled out
  SPI.begin(pins::kSdSck, pins::kSdMiso, pins::kSdMosi, pins::kSdCs);
  if (SD.begin(pins::kSdCs, SPI, kSdSpiHz) && SD.cardType() != CARD_NONE) return true;
  SD.end();
  return SD.begin(pins::kSdCs, SPI, kSdSpiFallbackHz) && SD.cardType() != CARD_NONE;
}

bool SdStorage::exists(const char* path) { return SD.exists(path); }

bool SdStorage::open(const char* path) {
  if (gFile) gFile.close();
  gFile = SD.open(path, FILE_APPEND);
  return static_cast<bool>(gFile);
}

size_t SdStorage::write(const char* data, size_t len) {
  if (!gFile) return 0;
  return gFile.write(reinterpret_cast<const uint8_t*>(data), len);
}

bool SdStorage::flush() {
  if (!gFile) return false;
  gFile.flush();
  return true;
}

void SdStorage::close() {
  if (gFile) gFile.close();
}

uint64_t SdStorage::freeBytes() { return SD.totalBytes() - SD.usedBytes(); }

}  // namespace drivers

#endif  // !USE_MOCK
