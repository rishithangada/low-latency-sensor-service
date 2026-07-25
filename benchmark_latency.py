"""Benchmark the sensor service's read latency.

Two things get measured, both in milliseconds:

  retrieval  - time from issuing a read request to having the data in hand
               (the service round-trip: HTTP GET /latest, or an in-process call)
  freshness  - reported age_ms of the returned reading, i.e. how stale the
               latest buffered value was when we read it

Reports mean / p50 / p95 / p99 over N iterations.

    python benchmark_latency.py                 # in-process, mock source
    python benchmark_latency.py --http URL      # against a running service
"""

import argparse
import json
import statistics
import time
import urllib.request

from sensor_service import SensorService, mock_source, latest_payload


def summarize(name, samples_ms):
    s = sorted(samples_ms)
    # statistics.quantiles gives cut points; grab p50/p95/p99 by index for
    # robustness on small N.
    def pct(p):
        if not s:
            return float("nan")
        k = min(len(s) - 1, int(round((p / 100.0) * (len(s) - 1))))
        return s[k]

    return {
        "metric": name,
        "n": len(s),
        "mean_ms": statistics.fmean(s) if s else float("nan"),
        "p50_ms": pct(50),
        "p95_ms": pct(95),
        "p99_ms": pct(99),
        "max_ms": s[-1] if s else float("nan"),
    }


def print_summary(summary):
    print(f"\n[{summary['metric']}]  n={summary['n']}")
    for k in ("mean_ms", "p50_ms", "p95_ms", "p99_ms", "max_ms"):
        print(f"  {k:<8} {summary[k]:8.3f} ms")


def run_inprocess(n):
    service = SensorService(mock_source)
    service.start()
    time.sleep(0.05)  # let the capture loop populate the buffer

    retrieval, freshness = [], []
    for _ in range(n):
        t0 = time.monotonic()
        payload = latest_payload(service)
        retrieval.append((time.monotonic() - t0) * 1000.0)
        if payload.get("available"):
            freshness.append(payload["age_ms"])
    service.stop()
    return retrieval, freshness


def run_http(url, n):
    retrieval, freshness = [], []
    for _ in range(n):
        t0 = time.monotonic()
        with urllib.request.urlopen(url) as resp:
            payload = json.loads(resp.read())
        retrieval.append((time.monotonic() - t0) * 1000.0)
        if payload.get("available"):
            freshness.append(payload["age_ms"])
    return retrieval, freshness


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("-n", "--iterations", type=int, default=2000)
    ap.add_argument("--http", metavar="URL",
                    help="benchmark a running service, e.g. "
                         "http://127.0.0.1:8080/latest")
    args = ap.parse_args()

    if args.http:
        print(f"benchmarking HTTP endpoint {args.http}, n={args.iterations}")
        retrieval, freshness = run_http(args.http, args.iterations)
    else:
        print(f"benchmarking in-process mock source, n={args.iterations}")
        retrieval, freshness = run_inprocess(args.iterations)

    print_summary(summarize("retrieval latency", retrieval))
    if freshness:
        print_summary(summarize("reading freshness (age)", freshness))


if __name__ == "__main__":
    main()
