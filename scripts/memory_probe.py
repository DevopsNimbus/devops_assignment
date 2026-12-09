#!/usr/bin/env python3
"""Controlled experiment: how much memory does weather-api need per request size?

Sends ONE request at a time (using the original test_endpoint.generate_readings)
and reads the container's cgroup `memory.peak` (the kernel's high-water mark of
the container's memory usage) after each request. Unlike Prometheus/cAdvisor,
memory.peak cannot miss a sub-second spike.

Two modes:
  sweep   - increasing sizes; shows how peak memory grows with request size and
            the size at which the container is OOM-killed.
            python3 scripts/memory_probe.py sweep 500 1000 2000 3000 4000 5120
  repeat  - the same size N times; peak/current memory staying flat means there
            is no leak across requests.
            python3 scripts/memory_probe.py repeat 2000 20

Must run on the Docker host (reads /sys/fs/cgroup). Read-only apart from the
HTTP requests it sends.
"""

import json
import os
import pathlib
import subprocess
import sys
import time
import urllib.error
import urllib.request

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from test_endpoint import generate_readings  # noqa: E402  (reuse the original generator)

URL = "http://localhost:8080/predict"
CONTAINER = os.environ.get("CONTAINER", "devops-interview-exercise-weather-api-1")
MIB = 1024 * 1024


def inspect():
    fmt = "{{.Id}} {{.RestartCount}} {{.State.Running}}"
    cid, restarts, running = subprocess.check_output(
        ["docker", "inspect", CONTAINER, "--format", fmt], text=True).split()
    return cid, int(restarts), running == "true"


def cgroup_file(cid, name):
    for base in (f"/sys/fs/cgroup/system.slice/docker-{cid}.scope",   # cgroup v2, systemd driver
                 f"/sys/fs/cgroup/docker/{cid}"):                      # cgroup v2, cgroupfs driver
        p = pathlib.Path(base, name)
        if p.exists():
            try:
                return int(p.read_text().split()[0])
            except (OSError, ValueError):
                return None
    return None


def post(n):
    body = json.dumps({"readings": generate_readings(n)}).encode()
    req = urllib.request.Request(URL, data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            r.read()
            result = f"HTTP {r.status}"
    except urllib.error.HTTPError as e:
        result = f"HTTP {e.code}"
    except Exception as e:  # noqa: BLE001
        result = type(e).__name__
    return len(body), result, time.time() - t0


def wait_ready(timeout=60):
    """Wait until the container is running and answers a 1-reading request."""
    end = time.time() + timeout
    while time.time() < end:
        try:
            if inspect()[2] and post(1)[1] == "HTTP 200":
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1)
    return False


def row(*cols):
    print("".join(str(c).ljust(w) for c, w in zip(cols, (10, 11, 22, 10, 14, 13, 9))), flush=True)


def measure(n):
    if not wait_ready():
        print("container not ready - aborting"); sys.exit(1)
    cid, restarts_before, _ = inspect()
    size, result, secs = post(n)
    # Let Docker register a death/restart. A failed request may be followed by
    # the OOM kill a little later, so wait longer for those.
    deadline = time.time() + (1.5 if result == "HTTP 200" else 15)
    while True:
        time.sleep(0.5)
        cid_after, restarts_after, _ = inspect()
        if restarts_after > restarts_before or time.time() > deadline:
            break
    crashed = restarts_after > restarts_before
    peak = None if crashed else cgroup_file(cid_after, "memory.peak")
    current = None if crashed else cgroup_file(cid_after, "memory.current")
    row(n, f"{size / 1024:.0f} KB", result, f"{secs:.2f}s",
        "OOM-KILLED" if crashed else f"{peak / MIB:.1f} MiB" if peak else "n/a",
        "-" if crashed else f"{current / MIB:.1f} MiB" if current else "n/a",
        restarts_after)
    return crashed


def main():
    if len(sys.argv) < 3 or sys.argv[1] not in ("sweep", "repeat"):
        print(__doc__); sys.exit(2)
    row("readings", "json size", "response", "time", "peak memory", "memory now", "restarts")
    if sys.argv[1] == "sweep":
        for n in map(int, sys.argv[2:]):
            measure(n)
    else:
        n, times = int(sys.argv[2]), int(sys.argv[3])
        for _ in range(times):
            measure(n)


if __name__ == "__main__":
    main()
