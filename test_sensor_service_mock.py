"""Self-test for the sensor service core, against a synthetic source.

No camera/mic required. Confirms timestamping, buffering, and retrieval work.
Run:  python test_sensor_service_mock.py    (exits non-zero on failure)
"""

import time

from sensor_service import SensorService, LatestBuffer, Reading, latest_payload


def counting_source():
    """Deterministic mock: payload whose size encodes a growing counter, so we
    can prove the buffer holds the *latest* reading and sequence advances."""
    counting_source.n += 1
    return b"x" * counting_source.n, {"kind": "test", "n": counting_source.n}
counting_source.n = 0


def test_empty_buffer_before_start():
    svc = SensorService(counting_source)
    assert svc.buffer.get() is None, "buffer should start empty"
    assert latest_payload(svc) == {"available": False}


def test_single_capture_timestamps_and_size():
    counting_source.n = 0
    svc = SensorService(counting_source)
    before = time.monotonic()
    r = svc._capture_once()
    after = time.monotonic()

    assert isinstance(r, Reading)
    assert r.seq == 1
    assert before <= r.capture_monotonic <= after, "capture stamp within window"
    assert r.capture_wall > 0
    assert r.size_bytes == 1, "size reflects the mock payload"
    assert r.meta["n"] == 1


def test_buffer_holds_latest_only():
    counting_source.n = 0
    svc = SensorService(counting_source)
    svc._capture_once()
    svc._capture_once()
    r = svc._capture_once()
    latest = svc.buffer.get()
    assert latest.seq == 3, "buffer must hold the newest reading"
    assert latest.size_bytes == 3
    assert latest is r


def test_sequence_monotonic_and_time_nondecreasing():
    counting_source.n = 0
    svc = SensorService(counting_source)
    seqs, stamps = [], []
    for _ in range(20):
        r = svc._capture_once()
        seqs.append(r.seq)
        stamps.append(r.capture_monotonic)
    assert seqs == list(range(1, 21)), "sequence increments by 1"
    assert stamps == sorted(stamps), "monotonic timestamps never go backwards"


def test_background_loop_populates_buffer():
    svc = SensorService(counting_source, interval=0.0)
    svc.start()
    try:
        # poll until the loop fills the buffer (should be near-instant)
        deadline = time.monotonic() + 1.0
        while svc.buffer.get() is None and time.monotonic() < deadline:
            time.sleep(0.001)
        assert svc.buffer.get() is not None, "background loop should capture"
    finally:
        svc.stop()


def test_retrieval_payload_shape_and_freshness():
    counting_source.n = 0
    svc = SensorService(counting_source)
    svc._capture_once()
    p = latest_payload(svc)
    assert p["available"] is True
    assert p["seq"] == 1
    assert p["size_bytes"] == 1
    assert p["age_ms"] >= 0.0, "age is non-negative"
    assert p["age_ms"] < 1000.0, "just-captured reading should be fresh"


def test_buffer_thread_safety_smoke():
    """Concurrent put/get shouldn't crash or return a torn value."""
    import threading
    buf = LatestBuffer()
    stop = threading.Event()

    def writer():
        i = 0
        while not stop.is_set():
            i += 1
            buf.put(Reading(i, time.monotonic(), time.time(), i, {}))

    t = threading.Thread(target=writer, daemon=True)
    t.start()
    try:
        for _ in range(5000):
            r = buf.get()
            if r is not None:
                assert r.seq == r.size_bytes, "reading not torn across threads"
    finally:
        stop.set()
        t.join(timeout=1)


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    passed = 0
    for t in tests:
        t()
        print(f"  PASS  {t.__name__}")
        passed += 1
    print(f"\n{passed}/{len(tests)} tests passed")


if __name__ == "__main__":
    main()
