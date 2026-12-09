"""Minimal Prometheus exporter for Docker container lifecycle state.

Why this exists
---------------
cAdvisor gives us memory / CPU / network, but it does not expose a container's
restart count, exit code or whether it was OOM-killed. `docker inspect` has
those fields, but with `restart: always` Docker resets `State.OOMKilled` and
`State.ExitCode` as soon as the container is started again (often <1 s later),
so polling inspect alone misses most crashes.

This exporter therefore uses two sources:
  1. Docker's event stream (/events) - every `oom`, `die` (with exitCode) and
     `start` event is counted the moment it happens, and printed as a JSON log
     line so it also lands in Loki as a crash timeline.
  2. `docker inspect` at scrape time - authoritative RestartCount, running
     state and the last exit code / OOMKilled flag.

Standard library only; talks to the Docker Engine API over the unix socket.
"""

import calendar
import http.client
import http.server
import json
import os
import socket
import sys
import threading
import time
import urllib.parse

DOCKER_SOCKET = os.environ.get("DOCKER_SOCKET", "/var/run/docker.sock")
LISTEN_PORT = int(os.environ.get("LISTEN_PORT", "9417"))
TRACKED_ACTIONS = ("oom", "die", "start", "kill")

_lock = threading.Lock()
# (container_name, compose_service, action) -> count
_event_counts: dict[tuple[str, str, str], int] = {}
# (container_name, compose_service, exit_code) -> count
_exit_counts: dict[tuple[str, str, str], int] = {}
_stream_up = 0


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float | None = 5.0):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        if self.timeout is not None:
            self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)


def docker_get(path: str):
    conn = UnixHTTPConnection(DOCKER_SOCKET)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        body = resp.read()
        if resp.status != 200:
            raise RuntimeError(f"GET {path} -> HTTP {resp.status}")
        return json.loads(body)
    finally:
        conn.close()


def log(event: dict):
    print(json.dumps(event, separators=(",", ":")), flush=True)


def watch_events():
    """Follow Docker's event stream forever, reconnecting on failure."""
    global _stream_up
    filters = urllib.parse.quote(
        json.dumps({"type": ["container"], "event": list(TRACKED_ACTIONS)})
    )
    while True:
        conn = UnixHTTPConnection(DOCKER_SOCKET, timeout=None)
        try:
            conn.request("GET", f"/events?filters={filters}")
            resp = conn.getresponse()
            if resp.status != 200:
                raise RuntimeError(f"/events -> HTTP {resp.status}")
            _stream_up = 1
            log({"msg": "subscribed to docker events", "actions": TRACKED_ACTIONS})
            while True:
                line = resp.readline()
                if not line:
                    raise RuntimeError("event stream closed")
                handle_event(json.loads(line))
        except Exception as exc:  # noqa: BLE001 - keep the watcher alive
            _stream_up = 0
            log({"msg": "docker event stream error, retrying in 2s", "error": str(exc)})
            time.sleep(2)
        finally:
            conn.close()


def handle_event(ev: dict):
    action = ev.get("Action") or ev.get("status", "")
    attrs = ev.get("Actor", {}).get("Attributes", {})
    name = attrs.get("name", "")
    service = attrs.get("com.docker.compose.service", "")
    with _lock:
        key = (name, service, action)
        _event_counts[key] = _event_counts.get(key, 0) + 1
        if action == "die":
            code = attrs.get("exitCode", "unknown")
            k2 = (name, service, code)
            _exit_counts[k2] = _exit_counts.get(k2, 0) + 1
    entry = {
        "msg": "container event",
        "action": action,
        # Field names chosen not to collide with Loki stream labels
        # ("container", "service") that Alloy attaches to every log line.
        "container_name": name,
        "compose_service": service,
        "time": ev.get("timeNano", 0) / 1e9 or ev.get("time"),
    }
    if action == "die":
        entry["exit_code"] = attrs.get("exitCode")
    if action == "kill":
        entry["signal"] = attrs.get("signal")
    log(entry)


def esc(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def render_metrics() -> str:
    out = []

    def metric(name, mtype, help_text, samples):
        out.append(f"# HELP {name} {help_text}")
        out.append(f"# TYPE {name} {mtype}")
        for labels, value in samples:
            lbl = ",".join(f'{k}="{esc(str(v))}"' for k, v in labels.items())
            out.append(f"{name}{{{lbl}}} {value}")

    inspect_ok = 1
    restart, running, oom, exitc, started, info = [], [], [], [], [], []
    try:
        for c in docker_get("/containers/json?all=1"):
            d = docker_get(f"/containers/{c['Id']}/json")
            st = d.get("State", {})
            name = d.get("Name", "").lstrip("/")
            labels = d.get("Config", {}).get("Labels") or {}
            base = {"name": name, "service": labels.get("com.docker.compose.service", "")}
            # Seed event counters at 0 so Prometheus sees the 0 -> 1 step of the
            # first event (increase() cannot count a series that is born at 1).
            with _lock:
                for action in TRACKED_ACTIONS:
                    _event_counts.setdefault((name, base["service"], action), 0)
            restart.append((base, d.get("RestartCount", 0)))
            running.append((base, 1 if st.get("Running") else 0))
            oom.append((base, 1 if st.get("OOMKilled") else 0))
            exitc.append((base, st.get("ExitCode", 0)))
            started.append((base, iso_to_epoch(st.get("StartedAt", ""))))
            info.append((
                {**base,
                 "image": d.get("Config", {}).get("Image", ""),
                 "restart_policy": d.get("HostConfig", {}).get("RestartPolicy", {}).get("Name", ""),
                 "memory_limit_bytes": d.get("HostConfig", {}).get("Memory", 0)},
                1,
            ))
    except Exception as exc:  # noqa: BLE001
        inspect_ok = 0
        log({"msg": "docker inspect failed", "error": str(exc)})

    metric("docker_container_restart_count", "gauge",
           "RestartCount reported by docker inspect (restarts done by the restart policy).", restart)
    metric("docker_container_running", "gauge", "1 if the container is currently running.", running)
    metric("docker_container_last_oom_killed", "gauge",
           "State.OOMKilled from docker inspect. NOTE: reset to 0 when the container restarts.", oom)
    metric("docker_container_last_exit_code", "gauge",
           "State.ExitCode from docker inspect. NOTE: reset to 0 when the container restarts.", exitc)
    metric("docker_container_started_at_seconds", "gauge", "Unix time the container last started.", started)
    metric("docker_container_info", "gauge", "Static container metadata.", info)

    with _lock:
        ev = [({"name": n, "service": s, "action": a}, v) for (n, s, a), v in _event_counts.items()]
        ex = [({"name": n, "service": s, "exit_code": c}, v) for (n, s, c), v in _exit_counts.items()]
    metric("docker_container_events_total", "counter",
           "Docker container events seen since the exporter started (oom, die, start, kill).", ev)
    metric("docker_container_exits_total", "counter",
           "Container exits (die events) by exit code since the exporter started.", ex)
    metric("docker_state_exporter_event_stream_up", "gauge",
           "1 if the exporter is connected to the Docker event stream.", [({}, _stream_up)])
    metric("docker_state_exporter_inspect_up", "gauge",
           "1 if the last docker inspect sweep succeeded.", [({}, inspect_ok)])
    return "\n".join(out) + "\n"


def iso_to_epoch(ts: str) -> float:
    if not ts or ts.startswith("0001"):
        return 0
    # Docker uses RFC3339 with nanoseconds, e.g. 2024-01-01T12:00:00.123456789Z
    main, _, frac = ts.rstrip("Z").partition(".")
    t = time.strptime(main, "%Y-%m-%dT%H:%M:%S")
    return round(calendar.timegm(t) + float("0." + (frac or "0")[:6]), 3)


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path not in ("/metrics", "/"):
            self.send_error(404)
            return
        body = render_metrics().encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # silence per-request access logs
        pass


if __name__ == "__main__":
    threading.Thread(target=watch_events, daemon=True).start()
    log({"msg": "docker-state-exporter listening", "port": LISTEN_PORT})
    try:
        http.server.ThreadingHTTPServer(("", LISTEN_PORT), Handler).serve_forever()
    except KeyboardInterrupt:
        sys.exit(0)
