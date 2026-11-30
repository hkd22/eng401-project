# Bağlantı (Pin) Tablosu — v1.0 As-Built (Lehim El Kitabı rev. 19.11)

Kart: **ESP32 DevKit V1 (30 pin, CH340)**. Aşama C ve E1–E5 testleriyle doğrulanmış gerçek kart pin haritasıdır.

> ⚠️ **Güvenlik ve güç kuralları**
> 1. Laptop USB'si ESP32'ye takılıyken güç anahtarı (**SW1**) **kapalı** olmalı.
> 2. Sensör kartlarının **VCC** pini **3V3**'e (ESP32 3V3 regülatörü) bağlanır, **5V'a bağlamayın**.
> 3. **microSD** ve **GNSS** modülleri **5 V** barasından beslenir (kendi regülatörleri vardır; sinyal hatları 3.3 V seviyesindedir).
> 4. **VL53L0X XSHUT (GPIO 25)** açık-drain gibi sürülür: reset için `OUTPUT + LOW`, çalıştırmak için `INPUT` (HIGH yazılmaz, sensör tarafı 2.8 V).
> 5. Boş pinler (2, 5, 12, 13, 14, 15, 36, 39, TX0, RX0) hiçbir yere bağlı değildir; strapping pinleri (2, 5, 12, 15) açılışta sürülmemelidir.

## 1. I²C hattı (3 sensör aynı iki kabloyu paylaşır, 100 kHz)
| Sensör kartı | Kart pini | → ESP32 pini | Not |
|---|---|---|---|
| GY-521 (MPU6050 klonu) | VCC | 3V3 | |
| | GND | GND | |
| | SDA | **GPIO 21** | |
| | SCL | **GPIO 22** | |
| | INT | **GPIO 34** | Giriş (yalnız giriş, opsiyonel kesme) |
| | AD0, XDA, XCL | boş | AD0 kart üstündeki dirençle 0x68 |
| GY-BME280 (3.3 V, 6 pin) | VCC | 3V3 | |
| | GND | GND | |
| | SDA | **GPIO 21** | |
| | SCL | **GPIO 22** | |
| | CSB | 3V3 | I²C modu |
| | SDO | GND | Adres 0x76 |
| GY-530 (VL53L0X) | VIN | 3V3 | |
| | GND | GND | |
| | SDA | **GPIO 21** | |
| | SCL | **GPIO 22** | |
| | GPIO1 | **GPIO 35** | Giriş (yalnız giriş, opsiyonel kesme) |
| | XSHUT | **GPIO 25** | Açık-drain gibi (HIGH yazılmaz) |

## 2. GNSS modülü (UART2 — 115200 baud, 8N1)
Modül: u-blox M8N (mantar tip, J3 header'ı). Pusula telleri (turuncu/beyaz) bağlı değildir ve kullanılmaz.

| J3 Pini / Tel | Görev | → ESP32 pini |
|---|---|---|
| 1 — Kırmızı | 5 V | 5 V barası |
| 2 — Siyah | GND | GND |
| 3 — Yeşil | GNSS TX → ESP32 RX2 | **GPIO 16** |
| 4 — Sarı | GNSS RX ← ESP32 TX2 | **GPIO 17** |
| 5–6 | Pusula SCL / SDA | Bağlı değil (boş) |

## 3. microSD modülü (VSPI — J7 header'ı)
| SD modülü pini | → ESP32 pini |
|---|---|
| VCC | **5 V** barası (kendi 3.3 V regülatörü var) |
| GND | GND |
| CS | **GPIO 4** |
| SCK | **GPIO 18** |
| MOSI | **GPIO 23** |
| MISO | **GPIO 19** |

Kart **FAT32** formatlı olmalı (8–16 GB önerilir).

## 4. LED'ler ve buton (J8–J11)
| Parça | Bağlantı |
|---|---|
| Yeşil LED (GNSS fix, J9) | **GPIO 26** → 330 Ω (R4) → LED (+) → GND |
| Mavi LED (kayıt, J10) | **GPIO 33** → 330 Ω (R5) → LED (+) → GND |
| Kırmızı LED (hata, J11) | **GPIO 32** → 330 Ω (R6) → LED (+) → GND |
| Buton (gözlem noktası / uzun basış kayıt durdur, J8) | **GPIO 27** ↔ GND (`INPUT_PULLUP`, aktif LOW, ≥ 30 ms debounce) |
| Kırmızı 3 mm güç LED'i (D1) | 5 V barası → 1 kΩ (R1) → LED → GND (yazılımla ilgisi yok) |

## 5. Kullanmayın
GPIO 0, 2, 12, 15 (strapping pinleri), GPIO 6–11 (dahili flash). GPIO 34–39 yalnız giriştir (dahili pull-up yok).

## Özet (tek bakışta)
```
GPIO21 SDA  (GY-521, BME280, VL53L0X)      GPIO16 ← GNSS TX (115200 baud)
GPIO22 SCL  (GY-521, BME280, VL53L0X)      GPIO17 → GNSS RX
GPIO25 VL53L0X XSHUT (open-drain)          GPIO4  SD CS
GPIO34 MPU INT   GPIO35 VL53L0X GPIO1      GPIO18 SD SCK  GPIO23 SD MOSI  GPIO19 SD MISO
GPIO26 yeşil LED  GPIO33 mavi LED  GPIO32 kırmızı LED
GPIO27 buton (→GND, INPUT_PULLUP)
```
