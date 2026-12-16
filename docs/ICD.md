# Interface Control Document (ICD) — v0.1 draft

Single source of truth for the SD CSV format and the ESP32 ↔ PC telemetry protocol.
Firmware (`firmware/lib/record`) and PC codec (`pc/surveypc/protocol.py`) must match this file.

## 1. Sampling model
- One **record** per sampling tick. Default period `SAMPLE_PERIOD_MS = 1000` (configurable, e.g. 200).
- Each record carries the latest value of every sensor plus its validity flag and age.
- `seq` increments by 1 every tick, including ticks where sensors failed → gaps in `seq` at
  the PC = lost packets; `missed` = ticks the firmware itself could not service on time.
- Completeness (handout §9) = rows with `fix>0` and all sensor flags OK / expected ticks × 100,
  expected ticks = (t_last − t_first) / period + 1.

## 2. CSV data dictionary (SD card, file `/SURVEY_NNN.CSV`, header row included)
| # | Column | Type | Unit | Description |
|---|--------|------|------|-------------|
| 1 | seq | uint32 | – | Record sequence number since boot, starts at 0 |
| 2 | t_us | uint64 | µs | `esp_timer` time when the tick was sampled (monotonic) |
| 3 | utc | string | ISO 8601 | `YYYY-MM-DDThh:mm:ss.sssZ`, empty until first GNSS time sync |
| 4 | fix | uint8 | – | 0 = no fix, 1 = GPS fix, 2 = DGPS (from GGA quality) |
| 5 | sats | uint8 | – | Satellites used |
| 6 | hdop | float | – | Horizontal dilution of precision |
| 7 | lat | double | deg | WGS84 latitude, + = North (8 decimals) |
| 8 | lon | double | deg | WGS84 longitude, + = East (8 decimals) |
| 9 | alt | float | m | Altitude above MSL (GGA) |
| 10 | spd | float | km/h | Speed over ground (VTG/RMC) |
| 11 | cog | float | deg | Course over ground |
| 12 | gnss_age_ms | uint32 | ms | Age of the GNSS solution at sample time |
| 13 | utm_zone | uint8 | – | UTM zone 1–60 |
| 14 | utm_hemi | char | – | `N` / `S` |
| 15 | easting | double | m | UTM Easting (3 decimals) |
| 16 | northing | double | m | UTM Northing (3 decimals) |
| 17–19 | ax, ay, az | float | m/s² | Accelerometer |
| 20–22 | gx, gy, gz | float | deg/s | Gyroscope |
| 23 | temp | float | °C | BME280 temperature |
| 24 | pres | float | hPa | BME280 pressure |
| 25 | hum | float | %RH | BME280 humidity |
| 26 | dist | uint16 | mm | VL53L0X range (0 if invalid) |
| 27 | flags | uint16 | bitmask | Sensor validity, see §2.1 |
| 28 | missed | uint32 | – | Cumulative missed ticks |
| 29 | mark | uint16 | – | Observation-point id (button press), 0 = none |

Invalid numeric values are written as empty fields (not 0), except `dist` (see flags).

### 2.1 `flags` bits
| Bit | Meaning when 1 |
|-----|----------------|
| 0 | GNSS fix valid |
| 1 | IMU read OK |
| 2 | BME280 read OK |
| 3 | VL53L0X range valid |
| 4 | SD write OK (previous flush) |
| 5 | Wi-Fi connected |
| 6 | UTC synced |
| 7 | Running with MOCK sensors |

### 2.2 Example rows (= `shared/golden/record_example.csv`, a test fixture)
Row 1: full fix in Ankara. Row 2: no fix, no UTC, BME280 failed, ToF invalid.
```
seq,t_us,utc,fix,sats,hdop,lat,lon,alt,spd,cog,gnss_age_ms,utm_zone,utm_hemi,easting,northing,ax,ay,az,gx,gy,gz,temp,pres,hum,dist,flags,missed,mark
42,43012345,2026-11-02T10:15:42.000Z,1,9,0.92,39.92077000,32.85411000,938.4,3.60,87.2,180,36,N,487532.490,4418973.710,0.120,-0.050,9.790,0.30,-0.10,0.00,18.40,912.30,41.0,1532,127,0,0
43,44012001,,0,3,25.50,,,,,,,,,,,0.110,-0.040,9.810,0.20,0.00,-0.10,,,,0,50,2,1
```

### 2.3 Number formatting (decimals)
hdop 2, lat/lon 8, alt 1, spd 2, cog 1, easting/northing 3, ax/ay/az 3, gx/gy/gz 2, temp 2, pres 2, hum 1.
Firmware (`lib/record`) and PC (`surveypc.protocol`) are tested to produce these files byte for byte.

## 3. Telemetry protocol (Wi-Fi, UDP)
Why UDP: no head-of-line blocking or hidden retransmissions, so loss and latency are measured
honestly; `seq` exposes every lost datagram. Full dataset is always on SD anyway.

- ESP32 → PC: UDP port 5005. PC → ESP32: UDP port 5006 (the device sends from 5006 too).
- **Discovery:** the device sends to `TELEMETRY_DEFAULT_HOST` (default broadcast 255.255.255.255) until
  the first ping arrives, then unicast to the pinging address. If no ping arrives for 5 s (dashboard
  closed, laptop got a new address, another laptop takes over) it falls back to the default host, so any
  PC can discover it again without a device reboot. The PC learns the device address from the source of
  the first packet. No IP addresses need to be configured.
- Wi-Fi credentials: `firmware/include/secrets.h` (git-ignored; template `secrets.example.h`).
- Payload: one UTF-8 JSON object per datagram, `"v": 1` protocol version, `"type"` field.

### 3.1 `data` (every tick, or every N-th tick if `TELEM_DECIMATE > 1`)
Keys are the CSV column names (§2) in the same order, invalid values are `null`
(`shared/golden/record_example.jsonl`):
```json
{"v":1,"type":"data","seq":42,"t_us":43012345,"utc":"2026-11-02T10:15:42.000Z","fix":1,"sats":9,"hdop":0.92,"lat":39.92077000,"lon":32.85411000,"alt":938.4,"spd":3.60,"cog":87.2,"gnss_age_ms":180,"utm_zone":36,"utm_hemi":"N","easting":487532.490,"northing":4418973.710,"ax":0.120,"ay":-0.050,"az":9.790,"gx":0.30,"gy":-0.10,"gz":0.00,"temp":18.40,"pres":912.30,"hum":41.0,"dist":1532,"flags":127,"missed":0,"mark":0}
```

### 3.2 `hb` heartbeat (1 Hz, independent of data)
```json
{"v":1,"type":"hb","t_us":43100000,"uptime_s":43,"heap":182344,"rssi":-61,"sd_free_mb":7420,"q_drop":0,"sd_err":1,"net_drop":2,"fw":"0.2.0"}
```
`q_drop` = records dropped because a consumer queue was full, `sd_err` = SD write errors,
`net_drop` = records not sent because Wi-Fi was down (they are still on the SD card).

### 3.3 Latency measurement: `ping` / `pong` (NTP-style)
1. PC sends `{"v":1,"type":"ping","id":7,"t1":<pc_time_us>}` in exactly this compact form
   (`shared/golden/ping_example.json`; firmware since 0.2.1 also tolerates JSON whitespace, 0.2.0 does not).
2. ESP32 replies `{"v":1,"type":"pong","id":7,"t1":…,"t2":<esp rx t_us>,"t3":<esp tx t_us>}`.
3. PC records `t4` on receive. Then
   `rtt = (t4 − t1) − (t3 − t2)`, `offset = ((t2 − t1) + (t3 − t4)) / 2`  (ESP clock − PC clock).
4. Offset estimate = value from the ping with the **smallest rtt** in a sliding window (≈1 Hz pings).
5. Sensor-to-PC latency for each data packet: `lat = pc_rx_us − (t_us − offset)`.
   Reported as min / mean / max (handout §9). Uncertainty ≈ rtt_min / 2 — reported alongside.
6. Device reboot: `t_us` restarts, so the offset must be re-estimated. The PC detects a reboot from
   `seq` (0, or far below the highest) **or** from the device clock: `pc_rx_us − t_us` is constant within
   one boot and jumps by the previous uptime after a restart (> 3 s threshold). This also catches reboots
   in the first ~100 records, whose new `seq` values overlap the old ones.

## 4. PC receiver log (`data/processed/telemetry_*.csv`)
All §2 columns + `pc_rx_us` (PC monotonic receive time) + `latency_ms`.
