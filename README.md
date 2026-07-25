# low-latency-sensor-service

A lightweight Linux background service that reads from a camera or microphone,
timestamps every capture at the moment it happens, keeps the freshest reading in
a tiny in-memory buffer, and serves it over a local HTTP endpoint. Ships with a
mock self-test (no hardware needed) and a latency benchmark that reports the
service's own responsiveness.

## Why I built this

I wanted to understand what "low latency" actually costs once you're close to
the OS layer — where a value spends its time between a sensor producing it and a
consumer getting it. Sensor input is a good lens for that: the interesting
numbers aren't the happy-path averages, they're the tail (p95/p99) and the
*freshness* of the value you read. Working on this meant thinking about the
monotonic vs. wall clock distinction, capturing timestamps as close to the read
as possible, a single-slot buffer instead of a queue that adds staleness, and
the real overhead of a naive request/response transport. It's a personal
exploration of systems-level programming, not tied to any product.

## How it works

- **`sensor_service.py`** runs a background capture thread that calls a *source*
  in a loop, stamps each reading with `time.monotonic()` (for latency math) and
  `time.time()` (for humans), and stores only the most recent one in a
  lock-guarded single-slot buffer. A small `http.server` endpoint returns the
  latest reading as JSON, including an `age_ms` field showing how stale it was
  at read time.
- The sensor **source is pluggable** — a plain callable returning
  `(data, meta)`. That keeps the core (timestamp + buffer + retrieval) fully
  testable with a synthetic source, and lets a real camera/mic drop in without
  touching the service logic.

The core, the self-test, and the benchmark use **only the Python standard
library** — nothing to install to run them. OpenCV / PyAudio are needed *only*
for real hardware capture.

## Setup

```bash
git clone https://github.com/rishithangada/low-latency-sensor-service.git
cd low-latency-sensor-service

# Optional: only needed for real camera/mic capture
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
```

## Run the service

```bash
python3 sensor_service.py --mock              # synthetic source, no hardware
python3 sensor_service.py --camera 0          # webcam index 0 (needs opencv)
python3 sensor_service.py --mic               # microphone (needs pyaudio)

# read the latest reading:
curl http://127.0.0.1:8080/latest
# {"seq": 1423, "capture_monotonic": ..., "capture_wall": ...,
#  "size_bytes": 4096, "meta": {"kind": "mock"}, "available": true,
#  "age_ms": 0.12}
```

Flags: `--host`, `--port`, `--interval` (min seconds between captures; `0` =
capture as fast as possible).

## Run the mock self-test

Confirms timestamping, buffering, single-slot retention, sequence monotonicity,
retrieval payload shape/freshness, and thread-safe buffer access — no
camera/mic required. Exits non-zero on failure.

```bash
python3 test_sensor_service_mock.py
```

```
  PASS  test_background_loop_populates_buffer
  PASS  test_buffer_holds_latest_only
  PASS  test_buffer_thread_safety_smoke
  PASS  test_empty_buffer_before_start
  PASS  test_retrieval_payload_shape_and_freshness
  PASS  test_sequence_monotonic_and_time_nondecreasing
  PASS  test_single_capture_timestamps_and_size

7/7 tests passed
```

## Run the latency benchmark

Reports **mean / p50 / p95 / p99 / max** in milliseconds for two metrics:
`retrieval latency` (time from issuing a read to holding the data) and
`reading freshness` (the reported `age_ms` of the value you got back).

```bash
# in-process against the mock source (pure buffer path):
python3 benchmark_latency.py -n 2000

# against a running HTTP service:
python3 sensor_service.py --mock --port 8080 &
python3 benchmark_latency.py --http http://127.0.0.1:8080/latest -n 500
```

Representative in-process run (Apple Silicon, mock source):

```
[retrieval latency]  n=2000
  mean_ms     0.001 ms
  p50_ms      0.001 ms
  p95_ms      0.002 ms
  p99_ms      0.002 ms

[reading freshness (age)]  n=2000
  mean_ms     1.572 ms
  p95_ms      2.869 ms
  p99_ms      2.991 ms
```

Over HTTP the retrieval latency jumps to ~25 ms because stdlib `http.server` +
`urllib` open a fresh TCP connection per request (no keep-alive) — that number
is transport overhead, not buffer overhead. Freshness over HTTP stays
sub-millisecond, which is the point: the buffer is always current; the cost is
in how you ship the value out.

## Current limitations

- **Transport is naive.** One TCP connection per request dominates HTTP
  latency. A real low-latency setup would use keep-alive, a Unix domain socket,
  or shared memory. The in-process path shows what the core is actually capable
  of (~1 µs).
- **Single-slot buffer** — by design. Consumers only ever see the freshest
  reading; there's no history/replay. Add a ring buffer if you need a window.
- **Frame payloads aren't served**, only metadata + size + timestamps. Shipping
  raw frames/audio over the endpoint would need encoding and is out of scope.
- **No true real-time guarantees.** Python's GIL and the stock scheduler mean
  the tail is best-effort. Hard real-time would want `SCHED_FIFO`, CPU pinning,
  and a lower-level language.
- Hardware capture (camera/mic) is wired but only lightly exercised; timing
  characteristics will differ per device and driver.
