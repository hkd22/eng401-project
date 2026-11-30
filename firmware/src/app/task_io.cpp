// Consumer and housekeeping tasks: SD logging and the user interface.
// Telemetry lives in task_net.cpp.

#include <Arduino.h>

#include <cstdio>
#include <cstring>

#include "config.h"
#include "pins.h"
#include "debouncer.h"
#include "shared_state.h"
#include "survey_logger.h"
#include "tasks.h"

namespace app {

namespace {
constexpr uint64_t kLongPressUs = 2000000ULL;  // 2 s hold stops/resumes SD logging

void writeI2cSummary(hal::Storage& storage, const logger::SurveyLogger& log, const SensorHealth& h,
                     uint64_t nowUs) {
  if (!storage.open("/I2C_STATS.TXT")) return;
  char msg[192];
  const uint32_t totalErr = h.imu.errors() + h.env.errors() + h.range.errors();
  int n = std::snprintf(
      msg, sizeof(msg),
      "file=%s up_s=%lu written=%lu i2c_err=%lu imu_err=%lu env_err=%lu range_err=%lu\n",
      log.fileName(), static_cast<unsigned long>(nowUs / 1000000ULL),
      static_cast<unsigned long>(log.stats().recordsWritten), static_cast<unsigned long>(totalErr),
      static_cast<unsigned long>(h.imu.errors()), static_cast<unsigned long>(h.env.errors()),
      static_cast<unsigned long>(h.range.errors()));
  if (n > 0) {
    storage.write(msg, static_cast<size_t>(n));
    storage.flush();
  }
  storage.close();
}
}  // namespace

void logTask(void*) {
  hal::Devices& d = hal::devices();
  logger::Config cfg;
  cfg.flushIntervalUs = 1000000;  // 1 s flush so power loss loses at most 1 s
  logger::SurveyLogger log(d.storage, d.clock, cfg);
  log.begin();
  storageOk = log.ok();
  serialPrintf("# LOG file %s %s", log.fileName(), log.ok() ? "OK" : "FAIL (will retry)");
  if (config::kEchoCsvToSerial) serialPrintf("%s", record::csvHeader());

  record::Record r;
  char line[record::kMaxCsvLen];
  for (;;) {
    // Wait for a record, but wake up at least every 500 ms so time-based
    // flushes and SD retries still happen when no data arrives.
    if (xQueueReceive(logQueue, &r, pdMS_TO_TICKS(500)) == pdTRUE) {
      if (!loggingStopped.load()) {
        log.append(r);
        lastLogUs = d.clock.nowUs();
        ++recordsLogged;
      }
      if (config::kEchoCsvToSerial && record::toCsv(r, line, sizeof(line)) > 0) serialPrintf("%s", line);
    }

    if (toggleLoggingRequested.exchange(false)) {
      if (!loggingStopped.load()) {
        log.stop();
        writeI2cSummary(d.storage, log, shared.health(), d.clock.nowUs());
        loggingStopped = true;
        storageOk = false;
        serialPrintf("# LOG stopped safely (%s closed; safe to power off)", log.fileName());
      } else {
        loggingStopped = false;
        log.begin();
        storageOk = log.ok();
        serialPrintf("# LOG resumed file %s %s", log.fileName(), log.ok() ? "OK" : "FAIL (will retry)");
      }
    }

    if (!loggingStopped.load()) {
      if (flushRequested.exchange(false)) log.flushNow();
      log.tick();
      if (storageOk.load() != log.ok()) {
        storageOk = log.ok();
        serialPrintf("# LOG %s file %s", log.ok() ? "recovered," : "ERROR, retrying;", log.fileName());
      }
    } else {
      flushRequested = false;
    }

    shared.lock();  // struct copy shared with monitorTask
    loggerStats = log.stats();
    shared.unlock();
  }
}

void uiTask(void*) {
  hal::Devices& d = hal::devices();
  pinMode(pins::kLedFix, OUTPUT);
  pinMode(pins::kLedLog, OUTPUT);
  pinMode(pins::kLedError, OUTPUT);
  pinMode(pins::kButton, INPUT_PULLUP);

  rt::Debouncer button;
  uint16_t markCounter = 0;
  bool wasPressed = false;
  bool longPressHandled = false;
  uint64_t pressStartUs = 0;
  TickType_t lastWake = xTaskGetTickCount();
  for (;;) {
    const uint64_t now = d.clock.nowUs();
    button.update(digitalRead(pins::kButton) == LOW, now);
    const bool pressed = button.isPressed();
    if (pressed && !wasPressed) {
      pressStartUs = now;
      longPressHandled = false;
    } else if (pressed && !longPressHandled && (now - pressStartUs >= kLongPressUs)) {
      longPressHandled = true;
      toggleLoggingRequested = true;
    } else if (!pressed && wasPressed && !longPressHandled) {
      pendingMark = ++markCounter;
      serialPrintf("# MARK %u", markCounter);
    }
    wasPressed = pressed;

    // Green: solid = GNSS fix, slow blink = time known but no fix, off = nothing.
    nmea::GnssData g;
    uint64_t gUs;
    shared.getGnss(g, gUs);
    bool blink = (now / 500000) % 2;
    digitalWrite(pins::kLedFix, g.posValid ? HIGH : (g.timeValid && blink ? HIGH : LOW));
    // Blue: short flash for every record written; off when logging is stopped.
    digitalWrite(pins::kLedLog, !loggingStopped.load() && (now - lastLogUs.load() < 80000) ? HIGH : LOW);
    // Red: any sensor failed or unexpected storage problem.
    SensorHealth h = shared.health();
    bool error = !h.imu.ok() || !h.env.ok() || !h.range.ok() || (!loggingStopped.load() && !storageOk.load());
    digitalWrite(pins::kLedError, error ? HIGH : LOW);

    vTaskDelayUntil(&lastWake, pdMS_TO_TICKS(config::kUiLoopMs));
  }
}

}  // namespace app
