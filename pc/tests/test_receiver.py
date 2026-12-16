"""TelemetryReceiver behaviour that the real ESP32 depends on (no GUI)."""

import re
import socket

from surveypc.protocol import encode_data_json, parse_csv_line
from surveypc.receiver import TelemetryReceiver

ICD_PING = re.compile(rb'^\{"v":1,"type":"ping","id":\d+,"t1":\d+\}$')


def _record(golden, **overrides):
    row = (golden / "record_example.csv").read_text().splitlines()[1]
    return {**parse_csv_line(row), **overrides}


def test_ping_on_the_wire_is_compact_icd_json(golden):
    """A fake device announces itself; the ping it gets back must be the exact
    byte form the firmware's parsePing accepts (shared/golden/ping_example.json)."""
    device = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    device.bind(("127.0.0.1", 0))
    device.settimeout(3.0)
    try:
        with TelemetryReceiver(listen_port=0, ping_interval_s=0.1, bind_host="127.0.0.1") as rx:
            device.sendto(encode_data_json(_record(golden)).encode(), ("127.0.0.1", rx.listen_port))
            payload, _ = device.recvfrom(512)
    finally:
        device.close()
    assert ICD_PING.match(payload), payload


def _feed(rx, rec, seqs, boot_pc_us, latency_us=20_000):
    for seq in seqs:
        t_us = 1_000_000 + seq * 1_000_000  # one record per second, first one 1 s after boot
        payload = encode_data_json({**rec, "seq": seq, "t_us": t_us}).encode()
        rx.handle_datagram(payload, ("10.0.0.2", 5006), boot_pc_us + t_us + latency_us)


def test_early_reboot_is_detected_and_clock_sync_restarts(golden):
    """Device runs 50 s, reboots, and Wi-Fi comes back 5 s later: the new seq
    numbers (4, 5, ...) overlap the old ones, so only the device clock shows the
    restart. The old clock offset must not be applied to the new boot."""
    rx = TelemetryReceiver(listen_port=0)
    rec = _record(golden)
    boot1 = 1_000_000_000
    off = -boot1  # device clock - PC clock: the device clock read 0 at boot1
    rx.sync.add(t1=boot1, t2=boot1 + off + 1000, t3=boot1 + off + 1100, t4=boot1 + 2100)
    _feed(rx, rec, range(50), boot1)
    _feed(rx, rec, range(4, 8), boot1 + 52_000_000)

    s = rx.snapshot()
    assert s["reboots"] == 1
    assert s["duplicates"] == 0
    assert s["latency_ms"]["max"] < 100  # never the ~59 s of a stale offset
    assert s["latency_ms"]["last"] is None  # waiting for a pong from the new boot
