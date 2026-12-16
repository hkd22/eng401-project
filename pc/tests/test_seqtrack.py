from surveypc.seqtrack import SeqTracker


def feed(seqs):
    t = SeqTracker()
    results = [t.add(s) for s in seqs]
    return t, results


def test_continuous():
    t, _ = feed(range(10))
    assert (t.received, t.lost, t.completeness_pct) == (10, 0, 100.0)


def test_gap_counts_lost():
    t, r = feed([0, 1, 2, 5, 6])
    assert r[3] == "gap"
    assert (t.received, t.lost, t.expected) == (5, 2, 7)
    assert t.completeness_pct == 100 * 5 / 7


def test_late_packet_is_not_lost():
    t, r = feed([0, 1, 3, 2, 4])
    assert r[3] == "late"
    assert (t.received, t.lost, t.out_of_order) == (5, 0, 1)


def test_duplicate():
    t, r = feed([0, 1, 1, 2])
    assert r[2] == "dup"
    assert (t.received, t.duplicates) == (3, 1)


def test_reboot_restarts_counting():
    t, r = feed([500, 501, 502, 0, 1, 2])
    assert r[3] == "reboot"
    assert (t.reboots, t.received, t.lost) == (1, 6, 0)


def test_start_mid_stream():
    t, _ = feed([1000, 1001, 1003])
    assert (t.first_seq, t.lost) == (1000, 1)


def test_reboot_detected_from_device_clock_when_seqs_overlap():
    # boot_epoch = pc_rx_us - t_us: constant within one boot, jumps by the old
    # uptime when the device restarts (seq 4 after reboot looks like a duplicate).
    t = SeqTracker()
    for s in range(50):
        assert t.add(s, boot_epoch_us=10_000_000 + (s % 3) * 5_000) in ("ok", "gap")
    assert t.add(4, boot_epoch_us=62_000_000) == "reboot"
    assert t.add(5, boot_epoch_us=62_010_000) == "ok"
    assert (t.reboots, t.duplicates, t.first_seq) == (1, 0, 4)


def test_reboot_detected_when_new_seq_is_above_old_highest():
    # A very short first boot (seq 0-2), Wi-Fi back only at seq 4 of the new boot.
    t = SeqTracker()
    for s in range(3):
        t.add(s, boot_epoch_us=10_000_000)
    assert t.add(4, boot_epoch_us=18_000_000) == "reboot"
    assert t.lost == 0


def test_delayed_late_packet_is_not_a_reboot():
    t = SeqTracker()
    for s in (0, 1, 2, 4, 5):
        t.add(s, boot_epoch_us=10_000_000)
    assert t.add(3, boot_epoch_us=11_500_000) == "late"  # arrived 1.5 s late
    assert t.reboots == 0
