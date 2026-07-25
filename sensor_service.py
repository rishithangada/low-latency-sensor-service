"""Low-latency sensor service.

Continuously reads from a sensor source (camera/mic, or a synthetic mock),
timestamps each reading at the moment of capture, keeps the most recent one in
an in-memory buffer, and exposes it over a tiny HTTP endpoint.

The capture logic is decoupled from the hardware via a `source` callable so the
core (timestamp + buffer + retrieval) is testable with no camera/mic present.

Run:
    python sensor_service.py --mock            # synthetic source, no hardware
    python sensor_service.py --camera 0        # real webcam via OpenCV
    python sensor_service.py --mic             # real mic via PyAudio
"""

import argparse
import threading
import time
from dataclasses import dataclass, asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json


@dataclass
class Reading:
    seq: int
    # monotonic clock for latency math (not affected by wall-clock jumps),
    # wall clock for human-readable timestamps.
    capture_monotonic: float
    capture_wall: float
    size_bytes: int
    meta: dict


class LatestBuffer:
    """Holds only the most recent reading. A ring buffer of size 1 is all a
    low-latency 'give me the freshest value' service needs."""

    def __init__(self):
        self._lock = threading.Lock()
        self._reading: Reading | None = None

    def put(self, reading: Reading):
        with self._lock:
            self._reading = reading

    def get(self) -> Reading | None:
        with self._lock:
            return self._reading


class SensorService:
    def __init__(self, source, interval: float = 0.0):
        """source: callable -> (bytes-like data, meta dict). Called in a loop.
        interval: min seconds between captures (0 = as fast as possible)."""
        self.source = source
        self.interval = interval
        self.buffer = LatestBuffer()
        self._seq = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _capture_once(self) -> Reading:
        # Timestamp as close to the read as possible: read, then stamp.
        data, meta = self.source()
        mono = time.monotonic()
        wall = time.time()
        self._seq += 1
        r = Reading(
            seq=self._seq,
            capture_monotonic=mono,
            capture_wall=wall,
            size_bytes=len(data) if data is not None else 0,
            meta=meta or {},
        )
        self.buffer.put(r)
        return r

    def _loop(self):
        while not self._stop.is_set():
            self._capture_once()
            if self.interval:
                self._stop.wait(self.interval)

    def start(self):
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)


def latest_payload(service: SensorService) -> dict:
    r = service.buffer.get()
    if r is None:
        return {"available": False}
    d = asdict(r)
    d["available"] = True
    d["age_ms"] = (time.monotonic() - r.capture_monotonic) * 1000.0
    return d


def make_handler(service: SensorService):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.rstrip("/") in ("/latest", ""):
                body = json.dumps(latest_payload(service)).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, *args):
            pass  # quiet; this runs hot under the benchmark

    return Handler


# --- Sensor sources -------------------------------------------------------

def mock_source():
    """Synthetic source: a fixed-size payload, no hardware needed."""
    return b"\x00" * 4096, {"kind": "mock"}


def camera_source(index: int):
    import cv2  # imported lazily so mock/tests don't need OpenCV
    cap = cv2.VideoCapture(index)
    if not cap.isOpened():
        raise RuntimeError(f"cannot open camera {index}")

    def read():
        ok, frame = cap.read()
        if not ok:
            return b"", {"kind": "camera", "ok": False}
        return frame.tobytes(), {"kind": "camera", "shape": list(frame.shape)}

    return read


def mic_source(rate: int = 16000, chunk: int = 1024):
    import pyaudio  # lazy import
    pa = pyaudio.PyAudio()
    stream = pa.open(format=pyaudio.paInt16, channels=1, rate=rate,
                     input=True, frames_per_buffer=chunk)

    def read():
        data = stream.read(chunk, exception_on_overflow=False)
        return data, {"kind": "mic", "rate": rate, "chunk": chunk}

    return read


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--mock", action="store_true", help="synthetic source")
    src.add_argument("--camera", type=int, metavar="INDEX", help="webcam index")
    src.add_argument("--mic", action="store_true", help="microphone input")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--interval", type=float, default=0.0,
                    help="min seconds between captures (0 = max rate)")
    args = ap.parse_args()

    if args.camera is not None:
        source = camera_source(args.camera)
    elif args.mic:
        source = mic_source()
    else:
        source = mock_source  # default to mock

    service = SensorService(source, interval=args.interval)
    service.start()

    httpd = ThreadingHTTPServer((args.host, args.port), make_handler(service))
    print(f"serving latest reading on http://{args.host}:{args.port}/latest")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        service.stop()


if __name__ == "__main__":
    main()
