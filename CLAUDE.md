# ENG401 — Portable Smart Surveying & Environmental Mapping System

## Purpose
Hand-carried survey device: ESP32 + GNSS + IMU + BME280 + VL53L0X + microSD.
Chain that MUST work end-to-end at the final demo (handout §12):
`Power ON → GNSS → multi-sensor acquisition → timestamping → UTM → SD logging → Wi-Fi telemetry → PC dashboard → GIS map`

Binding sources (in `reference/`): `eng401_handout.pdf` (R1–R11, weekly milestones, D1–D8,
required tests, grading), `ENG401_Satin_Alinacak_Malzemeler.docx` (parts list = hardware baseline; pending instructor approval).
`old_role_table.jpeg` is historical only.

## Team & division of work
- 12 students: 6 Computer Eng. (CE) + 6 Geomatics Eng. (GE).
- **Software owner (remote, NO hardware access):** all firmware, drivers, FreeRTOS, timestamping,
  SD logging, telemetry, PC receiver, dashboard, UTM implementation, analysis/validation scripts.
- **CE hardware team ("hands"):** soldering, wiring, power board, enclosure/pole; flash firmware,
  send back serial logs and test results; field measurements.
- **GE team (after CE part is done):** route design, reference points, independent UTM check,
  GNSS accuracy analysis, GIS maps (QGIS). Software owner supplies the Python scripts they run.
- Communication with the user: Turkish. Code, comments, commit messages: English.
  Everything under `docs/hardware-team/` is Turkish, step-by-step, for non-experts.

## Architecture
```
            ┌──────────── ESP32 (FreeRTOS, Arduino-ESP32) ─────────────┐
 NEO GNSS ─UART2─► gnssTask ──┐                                         │
 MPU6050 ─┐                   ├─► sampleTask (fixed period, seq#, t_us) │
 BME280  ─┼─I²C─► sensorTask ─┘        │  builds Record, UTM convert    │
 VL53L0X ─┘                            ├─► Queue ─► logTask ─► SD (buffered CSV)
                                       └─► Queue ─► netTask ─► UDP ───────┼──► PC
 LEDs/button ◄─► uiTask                                                   │
            └─────────────────────────────────────────────────────────────┘
 PC: receiver (UDP) → CSV + dashboard (PyQt/pyqtgraph) ; analysis scripts → GeoJSON/CSV → QGIS
```
- **Tasks** (`firmware/src/app/`, priorities/stacks in `include/config.h`): gnssTask (UART→parser→SharedState),
  sensorTask (ToF poll 50 Hz, IMU 10 Hz averaged per record, BME 1 Hz; `rt::Supervisor` re-inits failed
  sensors with back-off), sampleTask (highest prio, `vTaskDelayUntil`, seq#, timestamps, UTM, zero-timeout
  queue sends), logTask / netTask (queue consumers), uiTask (button marks, LEDs), monitorTask (`# STAT` lines).
  Serial lines starting with `#` are diagnostics, everything else is CSV.
- **Time base:** `esp_timer_get_time()` (µs, monotonic) stamps every sample. `rt::TimeBase` keeps
  max(utc − local_rx) over a 32-sample window (least-delayed NMEA sentence) → `utc = t_us + offset`.
  No PPS assumed (see unknowns).
- **UTM:** computed on-device with our own Transverse Mercator (Krüger series, WGS84);
  PC re-derives with `pyproj` as independent verification (handout §9).
- **Telemetry:** UDP JSON (see `docs/ICD.md`). Latency via NTP-style ping/pong clock-offset estimate.
- **Dashboard:** PySide6 + pyqtgraph (`pc/surveypc/dashboard.py`); logic in `dashboard_model.py` (tested). Receiver thread →
  queue → 5 Hz GUI timer; telemetry starts after the window is shown.

## Folder layout
```
firmware/           PlatformIO project (env: esp32 real, esp32-mock, diag, native tests)
  src/app/ src/diag/  survey application / diagnostic firmware (selected by build_src_filter)
  include/ src/     app code; lib/ = our portable libs (nmea, utm, record, timebase) – no Arduino deps
  test/             PlatformIO native (host) unit tests for lib/
wokwi/              Wokwi simulator config (diagram.json, wokwi.toml)
pc/surveypc/        receiver, dashboard, virtual_esp32, replay, protocol codec
pc/tests/           pytest
analysis/           CLIs: run_all.py (all required tests + GIS export → report.md/results.json/figures/gis), verify_utm.py
pc/surveypc/analysis/  analysis library (data loading, stats, tests, gis, plots, report) — tested in pc/tests/test_analysis.py
docs/geomatics-team/   Turkish field procedure + analysis/QGIS guide for the GE team
data/raw|processed|replay   field logs (large files not committed)
data/sample/        mock 10-min survey + ground truth from firmware test_pipeline_sim (committed; regenerate with
                    `cd firmware && SIM_OUT=$PWD/../data/sample ../.venv/bin/pio test -e native -f test_pipeline_sim`)
docs/ICD.md         telemetry + CSV data dictionary (single source of truth for formats)
docs/PINOUT.md      pin table (sent to hardware team)
docs/hardware-team/ Turkish step-by-step guides: flashing, wiring, test procedures
shared/golden/       cross-language test fixtures (UTM vectors from pyproj, NMEA sample, record CSV/JSON)
tools/              release script, golden-vector generator
reference/          handout, parts list
```

## Rules
1. **Mock vs real:** interfaces in `firmware/lib/hal/src/hal.h` (Clock, GnssSerial, Imu, EnvSensor,
   RangeSensor, Storage). `hal::devices()` comes from `src/app/hal_real.cpp` (USE_MOCK=0) or
   `src/app/hal_mock.cpp` (USE_MOCK=1, env `esp32-mock`). Sensor libraries may be included only in
   `src/app/drivers/real_devices.*` (and the standalone diag firmware). Mocks (`lib/hal/src/mock_*`)
   are Arduino-free and deterministic per seed; they model noise, GNSS cold start / fix outages /
   HDOP drift, sensor not-found / flaky / fail-after-N-s, SD full / removed. The mock GNSS emits real
   NMEA, so the real parser is always exercised. MockRoute provides ground truth for analysis tests.
2. **Non-blocking:** no `delay()` in app tasks; use `vTaskDelayUntil`, queues, timeouts.
   No unbounded waits on I²C/UART/SD.
3. Pure logic (NMEA parser, UTM, record/CSV/JSON encoding, timebase) lives in `firmware/lib/`
   with no Arduino includes, so it runs under `pio test -e native`.
4. Formats change only together with `docs/ICD.md`, `shared/golden/*`, firmware `lib/record` and `pc/surveypc/protocol.py` (both are tested byte-exact against the golden files).
5. A step is done only when `pio run` (all envs) and tests (`pio test -e native`, `pytest`) pass.
6. Never invent hardware details. Unverified assumptions go into the Unknowns list below.
7. Releases for the hardware team are git-tagged (`v0.1-diag`, …) with a prebuilt `.bin`.
8. After each milestone, explain the code to the user (they must defend it orally).

## Commands
Tooling lives in the repo venv `.venv/` (PlatformIO, pytest, pyproj). Setup:
`python3 -m venv .venv && .venv/bin/pip install platformio && .venv/bin/pip install -e "pc[dev,gui]"`
- Firmware: `cd firmware && ../.venv/bin/pio run` (builds esp32, esp32-mock, diag) | `../.venv/bin/pio test -e native`
- PC: `cd pc && ../.venv/bin/pytest`
- Dashboard: `.venv/bin/python -m surveypc.dashboard` (real device) or `--demo` (built-in virtual ESP32);
  headless check: `QT_QPA_PLATFORM=offscreen ... --demo --screenshot out.png --after 20`
- Telemetry without hardware: `.venv/bin/python -m surveypc.receiver` + `.venv/bin/python -m surveypc.virtual_esp32 [--loss 0.05 --delay-ms 25]`
- All required tests on sample data: see header of `analysis/run_all.py` (outputs to data/processed/, not committed)
- Logs from the hardware team → survey CSV: `.venv/bin/python -m surveypc.replay <log.txt> --out data/raw/x.csv [--send]`
  (raw NMEA or survey-firmware serial output; `surveypc.serial_log` records the serial port with PC timestamps)
- Device Wi-Fi is configured at run time over serial (`wifi "<ssid>" "<pass>"`, `reboot`; stored in NVS,
  `src/app/settings_store.cpp`, parser `lib/console`). secrets.h is optional.
- Releases: v0.1.1-diag, v0.2-app (real), v0.2-app-mock (bare ESP32, Wi-Fi/dashboard test).
- Release for hardware team: `tools/make_release.sh <env> <tag>` → `dist/<tag>/eng401-<tag>.bin` (flash at 0x0), then `git tag <tag>`

## Unknowns / assumptions (keep updated)
| # | Item | Current status (verified 30.11.2026) | Source / next step |
|---|------|--------------------------------------|--------------------|
| U1 | GNSS model | **Verified: u-blox M8N** (HW 00080000, SW 2.01), **115200 baud**, 8N1, 1 Hz, `$GN` talkers (`$GPGSV`/`$GLGSV`) | E5 test (B5); open-sky fix test pending |
| U2 | M8N connector (J3 header) | **Verified:** 1=5V (red), 2=GND (black), 3=GNSS TX→GPIO16 (green, 3.3V), 4=GNSS RX←GPIO17 (yellow, 3.3V); compass wires (orange/white) unconnected | Hardware handoff doc (30.11) |
| U3 | GNSS & microSD supply voltage | **Verified: 5 V rail** (both have onboard 3.3 V regulators; signal lines are 3.3 V safe). Sensors (GY-521, BME280, VL53L0X) run off ESP32 **3V3** | Lehim El Kitabı rev. 19.11 |
| U4 | PPS pin availability | No PPS → UTC is biased by the receiver's NMEA output latency (tens–~100 ms, not observable without PPS); jitter removed by TimeBase | Module hardware |
| U5 | I²C bus devices (SDA=21, SCL=22, 100 kHz) | **Verified (0 errors / 2000+ reads):** GY-521 MPU clone `0x68` (`WHO_AM_I=0x70`, raw register driver), GY-BME280 `0x76` (CSB=3V3, SDO=GND), GY-530 VL53L0X `0x29` (XSHUT=GPIO25 open-drain) | E3 / B3 / B3b tests |
| U6 | ToF sensor | **Verified: VL53L0X** (`0x29`, Pololu library). Never drive XSHUT HIGH (2.8 V side) | E3 test |
| U7 | Power source | **Verified: Option A (USB-C powerbank, 5 V)**, no separate LDO/PTC. Keep SW1 OFF when laptop USB is plugged into ESP32 | Lehim El Kitabı rev. 19.11 |
| U8 | Field Wi-Fi | ESP32 joins a phone/laptop hotspot (STA, 2.4 GHz only), credentials via serial console; broadcast + ping discovery | Field test pending |
| U9 | ESP32 board & USB chip | **Verified: ESP32 DevKit V1 (30 pin), CH340** | Aşama C / B1 test |
| U10 | Wokwi support for BME280 / VL53L0X / GNSS | Not supported → mocks in sim (`wokwi/diagram.json` synced to rev. 19.11 pins) | Verified |
| U11 | Pending hardware tests | microSD SPI speed (E4: 4 MHz / 1 MHz fallback), open-sky GNSS fix, E2 LED/button log, Stage G power/current, Stage I enclosure IMU axes | Hardware team |
