"""Dashboard view model: turns receiver snapshots and records into display text,
status levels and plot series. No Qt here, so it is unit-tested."""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

from . import protocol as p

OK, WARN, BAD, NONE = "ok", "warn", "bad", "none"

FIX_NAMES = {0: "No fix", 1: "GPS fix", 2: "DGPS", 4: "RTK fixed", 5: "RTK float", 6: "Dead reckoning"}

SENSOR_FLAGS = [
    ("GNSS fix", p.FLAG_GNSS_FIX),
    ("IMU", p.FLAG_IMU_OK),
    ("BME280", p.FLAG_ENV_OK),
    ("Distance", p.FLAG_DIST_OK),
    ("SD card", p.FLAG_SD_OK),
    ("Wi-Fi", p.FLAG_WIFI),
    ("UTC sync", p.FLAG_UTC_SYNCED),
]


@dataclass(frozen=True)
class Field:
    text: str
    level: str = NONE


def fmt(value, decimals: int, unit: str = "") -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "—"
    return f"{value:.{decimals}f}{(' ' + unit) if unit else ''}"


def hdop_level(hdop: float | None) -> str:
    """Rule-of-thumb HDOP classes: <=2 good, <=5 moderate, worse = poor."""
    if hdop is None:
        return NONE
    return OK if hdop <= 2.0 else WARN if hdop <= 5.0 else BAD


def connection_field(snap: dict) -> Field:
    age = snap.get("seconds_since_rx")
    if age is None:
        return Field("Waiting for device…", NONE)
    if age < 3.0:
        return Field(f"Connected {snap['device'][0]} ({age:.1f} s)", OK)
    return Field(f"No data for {age:.0f} s", BAD)


def completeness_field(snap: dict) -> Field:
    pct = snap.get("completeness_pct", 0.0)
    if not snap.get("received"):
        return Field("—")
    level = OK if pct >= 99.0 else WARN if pct >= 95.0 else BAD
    return Field(f"{pct:.1f} %  (rx {snap['received']}, lost {snap['lost']})", level)


def latency_field(snap: dict) -> Field:
    lat = snap.get("latency_ms")
    if not lat:
        return Field("waiting for clock sync")
    unc = snap.get("sync_uncertainty_ms") or 0.0
    level = OK if lat["mean"] < 200 else WARN if lat["mean"] < 1000 else BAD
    return Field(f"{lat['last']:.0f} ms (min {lat['min']:.0f} / mean {lat['mean']:.0f} / max {lat['max']:.0f}) "
                 f"±{unc:.1f}", level)


def gnss_fields(rec: dict | None) -> dict[str, Field]:
    if rec is None:
        return {k: Field("—") for k in ("fix", "sats", "hdop", "position", "utm", "alt", "speed", "utc")}
    fix = rec.get("fix") or 0
    has_fix = bool((rec.get("flags") or 0) & p.FLAG_GNSS_FIX)
    sats = rec.get("sats")
    utm = "—"
    if rec.get("utm_zone") is not None:
        utm = f"{rec['utm_zone']}{rec['utm_hemi']}  E {rec['easting']:.2f}  N {rec['northing']:.2f}"
    return {
        "fix": Field(FIX_NAMES.get(fix, f"quality {fix}"), OK if has_fix else BAD),
        "sats": Field(str(sats) if sats is not None else "—",
                      NONE if sats is None else OK if sats >= 6 else WARN if sats >= 4 else BAD),
        "hdop": Field(fmt(rec.get("hdop"), 2), hdop_level(rec.get("hdop"))),
        "position": Field(f"{rec['lat']:.7f}, {rec['lon']:.7f}" if has_fix else "—"),
        "utm": Field(utm),
        "alt": Field(fmt(rec.get("alt"), 1, "m")),
        "speed": Field(fmt(rec.get("spd"), 1, "km/h")),
        "utc": Field(rec.get("utc") or "not synced", OK if rec.get("utc") else WARN),
    }


def sensor_fields(rec: dict | None) -> dict[str, Field]:
    if rec is None:
        return {k: Field("—") for k in ("temp", "pres", "hum", "dist", "accel", "gyro")}
    flags = rec.get("flags") or 0
    acc = [rec.get(k) for k in ("ax", "ay", "az")]
    gyr = [rec.get(k) for k in ("gx", "gy", "gz")]
    return {
        "temp": Field(fmt(rec.get("temp"), 2, "°C"), OK if flags & p.FLAG_ENV_OK else BAD),
        "pres": Field(fmt(rec.get("pres"), 2, "hPa"), OK if flags & p.FLAG_ENV_OK else BAD),
        "hum": Field(fmt(rec.get("hum"), 1, "%RH"), OK if flags & p.FLAG_ENV_OK else BAD),
        "dist": Field(f"{rec['dist']} mm" if flags & p.FLAG_DIST_OK else "no target",
                      OK if flags & p.FLAG_DIST_OK else WARN),
        "accel": Field(" ".join(fmt(v, 2) for v in acc) + " m/s²", OK if flags & p.FLAG_IMU_OK else BAD),
        "gyro": Field(" ".join(fmt(v, 1) for v in gyr) + " °/s", OK if flags & p.FLAG_IMU_OK else BAD),
    }


def flag_fields(rec: dict | None) -> list[tuple[str, Field]]:
    flags = 0 if rec is None else (rec.get("flags") or 0)
    out = [(name, Field("OK" if flags & bit else "—", OK if flags & bit else BAD if rec else NONE))
           for name, bit in SENSOR_FLAGS]
    if rec is not None and flags & p.FLAG_MOCK:
        out.append(("Mode", Field("MOCK sensors", WARN)))
    return out


NO_FIX_HDOP = 99.0

SERIES = ("temp", "pres", "hum", "dist", "az", "hdop", "sats", "latency")


@dataclass(frozen=True)
class MarkedPoint:
    """Permanent observation point recorded when the hardware button is pressed."""

    index: int  # sequential map label: 1 -> P1, 2 -> P2, ...
    mark_id: int  # raw mark counter from firmware
    seq: int | None
    utc: str | None
    t_s: float
    lat: float
    lon: float
    alt: float | None
    utm_zone: int | None
    utm_hemi: str | None
    easting: float | None
    northing: float | None
    fix: int | None
    sats: int | None
    hdop: float | None
    spd: float | None
    temp: float | None
    pres: float | None
    hum: float | None
    dist: int | None
    ax: float | None
    ay: float | None
    az: float | None
    gx: float | None
    gy: float | None
    gz: float | None
    flags: int = 0

    @property
    def label(self) -> str:
        return f"P{self.index}"

    def detail_rows(self) -> list[tuple[str, str]]:
        """Formatted (caption, value) rows shown when clicking a point on the map."""
        time_str = self.utc if self.utc else f"t+{self.t_s:.1f} s (UTC bekleniyor)"
        utm_str = (
            f"{self.utm_zone}{self.utm_hemi}  E {self.easting:.2f}  N {self.northing:.2f}"
            if self.utm_zone is not None and self.easting is not None and self.northing is not None
            else "—"
        )
        fix_name = FIX_NAMES.get(self.fix or 0, f"kalite {self.fix}")
        sats_str = str(self.sats) if self.sats is not None else "—"
        hdop_str = fmt(self.hdop, 2) if (self.hdop is not None and self.hdop < NO_FIX_HDOP) else "—"
        env_ok = bool(self.flags & p.FLAG_ENV_OK)
        dist_str = f"{self.dist} mm" if (self.flags & p.FLAG_DIST_OK and self.dist is not None) else "hedef yok"
        accel_str = (
            f"{fmt(self.ax, 2)}, {fmt(self.ay, 2)}, {fmt(self.az, 2)} m/s²"
            if self.flags & p.FLAG_IMU_OK
            else "—"
        )
        gyro_str = (
            f"{fmt(self.gx, 1)}, {fmt(self.gy, 1)}, {fmt(self.gz, 1)} °/s"
            if self.flags & p.FLAG_IMU_OK
            else "—"
        )
        seq_str = str(self.seq) if self.seq is not None else "—"
        if self.mark_id != self.index:
            seq_str = f"{seq_str} (buton #{self.mark_id})"
        return [
            ("Kayıt Zamanı", time_str),
            ("Kayıt #", seq_str),
            ("Koordinat", f"{self.lat:.7f}, {self.lon:.7f}"),
            ("UTM", utm_str),
            ("Rakım", fmt(self.alt, 1, "m")),
            ("GNSS", f"{fix_name} · {sats_str} uydu · HDOP {hdop_str}"),
            ("Sıcaklık", fmt(self.temp, 2, "°C") if env_ok else "—"),
            ("Basınç", fmt(self.pres, 2, "hPa") if env_ok else "—"),
            ("Nem", fmt(self.hum, 1, "%RH") if env_ok else "—"),
            ("Mesafe", dist_str),
            ("İvme (x,y,z)", accel_str),
            ("Jiroskop (x,y,z)", gyro_str),
        ]


@dataclass
class DashboardModel:
    """Rolling plot series, UTM track, WGS84 route and permanent marked points."""

    history: int = 600
    t: deque = field(init=False)
    series: dict[str, deque] = field(init=False)
    track_e: list[float] = field(default_factory=list)
    track_n: list[float] = field(default_factory=list)
    track_latlon: list[tuple[float, float]] = field(default_factory=list)
    last_cog: float | None = None
    marks: list[tuple[int, float, float]] = field(default_factory=list)
    marked_points: list[MarkedPoint] = field(default_factory=list)
    origin: tuple[float, float] | None = None
    zone: str | None = None
    _t0_us: int | None = None
    _seen_mark_keys: set[tuple[int | None, int]] = field(default_factory=set)

    def __post_init__(self) -> None:
        self.t = deque(maxlen=self.history)
        self.series = {k: deque(maxlen=self.history) for k in SERIES}

    def add(self, rec: dict, latency_ms: float | None = None) -> None:
        if self._t0_us is None or rec["t_us"] < self._t0_us:  # first record or device reboot
            self._t0_us = rec["t_us"]
        self.t.append((rec["t_us"] - self._t0_us) / 1e6)
        flags = rec.get("flags") or 0
        for k in ("temp", "pres", "hum", "az", "hdop", "sats"):
            v = rec.get(k)
            self.series[k].append(math.nan if v is None else float(v))
        if self.series["hdop"][-1] >= NO_FIX_HDOP:  # receivers report 99.99 = "no value"
            self.series["hdop"][-1] = math.nan
        self.series["dist"].append(float(rec["dist"]) if flags & p.FLAG_DIST_OK else math.nan)
        self.series["latency"].append(math.nan if latency_ms is None else latency_ms)

        if flags & p.FLAG_GNSS_FIX and rec.get("easting") is not None:
            zone = f"{rec['utm_zone']}{rec['utm_hemi']}"
            if self.origin is None or zone != self.zone:  # new zone: restart the track
                self.origin = (math.floor(rec["easting"] / 100) * 100, math.floor(rec["northing"] / 100) * 100)
                self.zone = zone
                self.track_e.clear()
                self.track_n.clear()
            e, n = rec["easting"] - self.origin[0], rec["northing"] - self.origin[1]
            self.track_e.append(e)
            self.track_n.append(n)
            if rec.get("mark"):
                self.marks.append((rec["mark"], e, n))

        if flags & p.FLAG_GNSS_FIX and rec.get("lat") is not None and rec.get("lon") is not None:
            lat, lon = float(rec["lat"]), float(rec["lon"])
            if math.isfinite(lat) and math.isfinite(lon):
                self.track_latlon.append((lat, lon))
                cog = rec.get("cog")
                if cog is not None and math.isfinite(float(cog)):
                    self.last_cog = float(cog)
                mark = rec.get("mark")
                if mark:
                    mark_int = int(mark)
                    key = (rec.get("seq"), mark_int)
                    if key not in self._seen_mark_keys:
                        self._seen_mark_keys.add(key)
                        self.marked_points.append(
                            MarkedPoint(
                                index=len(self.marked_points) + 1,
                                mark_id=mark_int,
                                seq=rec.get("seq"),
                                utc=rec.get("utc"),
                                t_s=self.t[-1],
                                lat=lat,
                                lon=lon,
                                alt=rec.get("alt"),
                                utm_zone=rec.get("utm_zone"),
                                utm_hemi=rec.get("utm_hemi"),
                                easting=rec.get("easting"),
                                northing=rec.get("northing"),
                                fix=rec.get("fix"),
                                sats=rec.get("sats"),
                                hdop=rec.get("hdop"),
                                spd=rec.get("spd"),
                                temp=rec.get("temp"),
                                pres=rec.get("pres"),
                                hum=rec.get("hum"),
                                dist=rec.get("dist"),
                                ax=rec.get("ax"),
                                ay=rec.get("ay"),
                                az=rec.get("az"),
                                gx=rec.get("gx"),
                                gy=rec.get("gy"),
                                gz=rec.get("gz"),
                                flags=flags,
                            )
                        )
