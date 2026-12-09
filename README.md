> [!IMPORTANT]
> This is a solution to a DevOps interview exercise for BioSimulytics Limited.
> **Private repository: please do not share it publicly.** The original brief is in [ASSIGNMENT.md](ASSIGNMENT.md).

# Weather API: crash investigation and observability

An observability stack for the `weather-api` container. It captures **memory, CPU, network I/O, restart rate and logs**, and was used to find out why the service keeps crashing.

## Root cause in brief

The weather-api is not crashing on its own. **The Linux kernel OOM-kills it** when a single request needs more memory than the container's `mem_limit: 64m`.
- The kernel logs `Memory cgroup out of memory: Killed process ... (weather-predict)` with `anon-rss` of about 64.9 MB, and Docker records exit code **137** (SIGKILL).
- The service's memory per request **grows with the square of the number of readings**. Measured with the kernel's own `memory.peak` counter, peak memory ~ 1.8 MiB + 9 bytes x n^2. The quadratic fits the data with exponent 2.0. Growth on this scale is consistent with an n x n matrix of 64-bit values being built per request. That last part is an inference: the source code is not available.
- So 2,500 readings (~300 KB of JSON) need 56 MiB, and from about **2,700 readings (~330 KB)** a request exceeds 64 MiB and the process is killed mid-request. The supplied `test_endpoint.py` doubles the payload each iteration: 2,560 readings pass, and 5,120 (~620 KB, ~226 MiB predicted) and everything larger kill the container.
- `restart: always` brings the container back within seconds, and Docker resets `State.OOMKilled`/`ExitCode` on each restart. So `docker ps` shows "Up" and `docker inspect` shows `OOMKilled=false`, which is why the crashes looked mysterious.
- It is **not a memory leak**. 15 back-to-back requests of a safe size did not accumulate memory and caused no restarts. Go's lazy garbage collection does reduce the headroom under sustained load: peak 55 MiB for requests that need 34 MiB alone.

The full evidence and the recommended fixes are [below](#root-cause-analysis).

---

## Architecture

```
Docker host
  compose.yaml (original, unchanged)        monitoring/compose.yaml (separate project)

  weather-api  <-- cgroup stats ----------- cAdvisor ---------------+
  (mem 64m,    <-- Docker API (events) ---- docker-state-exporter --+--> Prometheus --+
   restart:                                                                (alerts)    |
   always)     --- stdout/stderr --+                                                   +--> Grafana :3000
  kernel log ----------------------+--> Alloy --> Loki ------------------------------+     (Prometheus :9090)
  test_endpoint.py -> logs/*.log --+
```

| Component | Image | Provides |
|---|---|---|
| **cAdvisor** | `gcr.io/cadvisor/cadvisor:v0.55.1` | Per-container **memory** (working set, RSS, limit), **CPU** and **network I/O**, read from cgroups every 1 s |
| **docker-state-exporter** | `python:3.12-alpine` running [`exporter.py`](monitoring/docker-state-exporter/exporter.py) (standard library only) | **Restart count**, running state, and counters of Docker `oom`/`die`/`kill`/`start` events and of exit codes. Events are needed because Docker resets `OOMKilled`/`ExitCode` on auto-restart. |
| **Prometheus** | `prom/prometheus:v3.5.0` | Stores metrics (2 s scrape) and evaluates the [alert rules](monitoring/prometheus/alerts.yml) |
| **Grafana Alloy** | `grafana/alloy:v1.10.2` | Ships **logs** to Loki: container stdout/stderr, the host **kernel log** (OOM-killer messages) and the load-test output |
| **Loki** | `grafana/loki:3.5.3` | Stores logs (7-day retention) |
| **Grafana** | `grafana/grafana:12.1.1` | The dashboard *Weather API - Crash Investigation*, provisioned as code and set as the home page |

Design choices:
- **The original application is untouched.** `compose.yaml`, `test_endpoint.py` and `WEATHER_API_DOCS.md` are as supplied. The monitoring stack is a separate Compose project that observes the app from the host (cgroups, Docker API, log files), so nothing is injected into the service.
- **Everything is configuration as code:** data sources, the dashboard and the alert rules are provisioned from files, with no manual clicking in Grafana. Image versions are pinned. Every container has a memory limit.
- **Only Grafana and Prometheus are published**, on `127.0.0.1` by default. No credentials are stored in the repository (see [Security](#security)).

## Repository layout

```
.
|-- ASSIGNMENT.md            original brief (the original README)
|-- WEATHER_API_DOCS.md      original API docs              (unchanged)
|-- compose.yaml             original application           (unchanged)
|-- test_endpoint.py         original load test             (unchanged)
|-- monitoring/
|   |-- compose.yaml         the observability stack
|   |-- .env.example         copy to .env (git-ignored)
|   |-- docker-state-exporter/exporter.py
|   |-- prometheus/{prometheus.yml,alerts.yml}
|   |-- loki/loki.yaml
|   |-- alloy/config.alloy
|   `-- grafana/{provisioning/,dashboards/weather-api.json}
|-- scripts/
|   |-- memory_probe.py      controlled experiment: peak memory per request size
|   `-- build_dashboard.py   generates the dashboard JSON
`-- evidence/                outputs and screenshots behind the root-cause analysis
```

## Prerequisites

- **Linux host with Docker Engine and Docker Compose v2.** Tested on Ubuntu (AWS EC2 t3.medium, 2 vCPU / 4 GiB) with Docker Engine 29.10, Compose v5.8 and cgroup v2.
- **Python 3.11+** for `test_endpoint.py`. The brief says 3.10+, but the script uses `datetime.UTC`, which was added in 3.11.
- At least 2 GB of RAM (tested with 4 GiB) and free ports **3000**, **9090** and **8080** (the app).
- The image `dummy-weather-api` is **linux/amd64 only**. On ARM hosts it runs under emulation.

> **Docker Desktop (macOS/Windows):** not tested. The app and most panels should work. The kernel-log panel will be empty, because there is no host `kern.log` to read, and cAdvisor may need adjusting for the Desktop VM.

## Setup

All commands run from the repository root.

**1. Create the local settings file** (git-ignored) with a random Grafana admin password:
```bash
cp monitoring/.env.example monitoring/.env
sed -i "s/^GRAFANA_ADMIN_PASSWORD=.*/GRAFANA_ADMIN_PASSWORD=$(openssl rand -hex 16)/" monitoring/.env
chmod 600 monitoring/.env
mkdir -p logs
```

**2. Start the monitoring stack first,** so it records the app's first start:
```bash
docker compose -f monitoring/compose.yaml up -d
docker compose -f monitoring/compose.yaml ps
```
All 6 services should show `Up` within about 30 s.

**3. Start the weather-api** with the original, unchanged compose file:
```bash
docker compose up -d
curl -s -o /dev/null -w '%{http_code}\n' -X POST localhost:8080/predict \
  -H 'Content-Type: application/json' \
  -d '{"readings":[{"timestamp":"2024-01-01T00:00:00Z","temperature":20,"humidity":50,"pressure":1013,"wind_speed":10}]}'
```
Expect `200`.

**4. Open the dashboards:**

| | URL | Login |
|---|---|---|
| Grafana dashboard | http://localhost:3000 | None needed for viewing (anonymous read-only). Admin: `admin` / the password in `monitoring/.env`. |
| Prometheus | http://localhost:9090 (alerts: `/alerts`, targets: `/targets`) | None |

> **On a cloud VM:** the ports are bound to `127.0.0.1`. Either use an SSH tunnel (`ssh -L 3000:localhost:3000 -L 9090:localhost:9090 <user>@<host>`), or set `MONITORING_BIND_ADDRESS=0.0.0.0` in `monitoring/.env`, run `docker compose -f monitoring/compose.yaml up -d` again, and **restrict ports 3000/9090 to your own IP** in the firewall or security group.

## Reproduce the crash

**1. Run the supplied load test.** Its output is also written to `logs/`, where Alloy ships it to Loki for the *Request payload size* and *Load-test output* panels:
```bash
python3 -u test_endpoint.py 2>&1 | tee -a logs/load-test.log
```
Requests succeed up to 2,560 readings. From 5,120 readings every request fails with a connection error, and each one kills the container. Stop it with `Ctrl+C`, or let it finish.

**2. Measure peak memory per request size** (one request at a time, using the kernel's `memory.peak`):
```bash
export CONTAINER=$(docker compose ps -q weather-api)
python3 scripts/memory_probe.py sweep 250 500 1000 1500 2000 2500 2750 3000 3250 3500 4000 5120
python3 scripts/memory_probe.py repeat 2000 15      # leak test
```

**3. Confirm the kills from the host:**
```bash
docker inspect "$CONTAINER" --format 'restarts={{.RestartCount}} oomkilled={{.State.OOMKilled}} exit={{.State.ExitCode}}'
sudo journalctl -k -o short-iso | grep 'Memory cgroup out of memory'
docker events --since 30m --until "$(date +%s)" --filter container="$CONTAINER" --filter event=die \
  --format '{{.Time}} {{.Action}} exitCode={{.Actor.Attributes.exitCode}}'
```

## Reading the dashboard

| Row / panel | What it tells you |
|---|---|
| **Health at a glance** | Status, total restarts, restarts in the selected range, OOM events, **exits by exit code**, and memory used / limit. Any `exit code 137` means the process was SIGKILLed. |
| **Active alerts** | Firing Prometheus rules: `ContainerOOMKilled`, `ContainerRestarting`, `ContainerCrashed`, `ContainerMemoryNearLimit`, `ContainerDown`, `ContainerHighCPU`, `MonitoringTargetDown`. Most use a 5-minute window, so they clear about 5 minutes after the last crash. |
| **Memory usage vs limit** | Working set, RSS and usage (1-second samples), with the 64 MiB limit as a dashed red line. Red vertical markers are *container died* annotations. |
| **Request payload size** | Readings per request, taken from the load-test log. It lines up the payload with each death. |
| **CPU / Network I/O** | CPU cores used and bytes received/sent per second by the container. |
| **Restart rate & lifecycle events** | Restarts per minute and Docker `oom`/`die`/`kill`/`start` events. |
| **Logs** | App stdout (`Processing N readings...`), Docker lifecycle events, **kernel OOM-killer messages**, and load-test output. |

The `Compose service` drop-down at the top switches the dashboard to any other Compose service on the host.

## Root-cause analysis

Run on 2026-12-09 on an EC2 t3.medium, with the unchanged `compose.yaml` (`mem_limit: 64m`, `memswap_limit: 64m`, `restart: always`). Raw outputs are in [`evidence/`](evidence/).

### 1. What happens: the kernel kills the process for exceeding its memory limit

| Signal | Observation | Evidence file |
|---|---|---|
| Kernel log | 13 x `Memory cgroup out of memory: Killed process ... (weather-predict) ... anon-rss:~64.9 MB`, `constraint=CONSTRAINT_MEMCG` | `run1-kernel-oom.txt`, `all-kernel-oom.txt` |
| Docker events | 13 x `die exitCode=137` (128 + SIGKILL), each paired with a kernel kill at the same second | `run1-docker-events.txt`, `all-docker-die-events.txt` |
| `docker inspect` | `RestartCount` rises, but `OOMKilled=false ExitCode=0`, because Docker resets them on auto-restart | `run1-inspect.txt` |
| App logs | No Go panic or error. The log stops after `Processing N readings...` (large requests die before even logging). | `run1-app-logs.txt` |
| Dashboard | Exits by exit code: 137 x 13. Restarts: 13. | `screenshots/` |

A separate alerting test (run 4: one 3,000-reading request, kill 14) confirmed the alerting end to end: ContainerOOMKilled, ContainerRestarting and ContainerCrashed (exit code 137) fired in Prometheus and in the dashboard's *Active alerts* table, and every panel shows the same kill (screenshots `15a`-`15d`).

The service is idle at about 1.6 MiB and stable. Small requests and both documented timestamp formats return `200`, so this is not a crash at start-up, a bad-input panic or an idle leak.

### 2. Why: memory grows quadratically with request size

The load test passed 2,560 readings and died at 5,120, so a ~620 KB request needed more than 64 MiB, about 100 times its own size. To find out why, [`scripts/memory_probe.py`](scripts/memory_probe.py) sends one request at a time and reads the cgroup's `memory.peak` (the kernel high-water mark, which cannot miss a spike):

| Readings | JSON size | Peak memory | Model: 1.8 MiB + 9 B x n^2 |
|---:|---:|---:|---:|
| 500 | 61 KB | 4.6 MiB | 4.0 MiB |
| 1,000 | 121 KB | 10.5 MiB | 10.4 MiB |
| 1,500 | 182 KB | 20.8 MiB | 21.1 MiB |
| 2,000 | 243 KB | 34.5 MiB | 36.0 MiB |
| 2,500 | 303 KB | 56.3 MiB | 55.3 MiB |
| 2,750 | 334 KB | **OOM-killed** | 66.5 MiB (> 64) |
| 3,000 - 5,120 | 364 - 621 KB | **OOM-killed** | 79 - 226 MiB |

Doubling the readings roughly quadruples the memory (fitted exponent 2.0). The model predicted the limit at about 2,700 readings before it was tested, and 2,500 survived while 2,750 was killed. About 8 bytes x n^2 matches an n x n `float64` matrix, for example comparing every reading with every other. The exact algorithm can't be confirmed without the source code. *(Evidence: `run2-memory-sweep.txt`.)*

**Not a leak:** 15 consecutive requests of 2,000 readings caused no restarts, and memory did not climb. "Memory now" swung between 34 and 55 MiB as Go's GC ran, and the peak levelled off at 55.5 MiB. With `GOGC=100` the heap may grow to about 2x live data before collection, so under sustained or concurrent traffic, requests below 2,700 readings can also tip the container over the limit. *(Evidence: `run3-leak-test.txt`.)*

### 3. Why it looked mysterious

`restart: always` restarts the container within 1-2 s (with growing back-off), so it shows `Up`. Docker overwrites `OOMKilled` and `ExitCode` on each restart, the client sees only a dropped connection (`RemoteDisconnected`) rather than an HTTP error, and the app never logs anything because SIGKILL can't be caught. The evidence only survives in the kernel log and in the Docker event stream, which is why the monitoring stack records both.

### Recommended fixes

**Application (root cause):**
1. **Remove the quadratic memory use.** Compute the prediction in O(n) memory: stream or aggregate instead of building an n x n structure, or process in fixed-size windows.
2. **Validate input size.** Reject requests over a documented maximum number of readings with `413`/`400` (`http.MaxBytesReader` plus a count check), so a client error can't crash the server. Paginate or batch on the client side.
3. **Set `GOMEMLIMIT`** (for example `56MiB`, below the cgroup limit) so the Go runtime collects garbage before the kernel kills the process. This is a safety net: it doesn't help a single request that really needs 200 MiB.

**Operations:**

4. **Size `mem_limit` from measurements.** With the current code, each extra 1,000 readings above 2,700 needs tens of MiB more, and raising the limit only moves the cliff. Fix the code first, then set the limit from load-test peaks plus headroom.
5. **Keep the alerts** (`ContainerOOMKilled`, `ContainerCrashed` on exit 137, `ContainerRestarting`) routed to an on-call channel through Alertmanager, so restarts are noticed instead of hidden by `restart: always`.
6. **Add a load test with increasing payloads to CI** that fails on any restart or 5xx.

### Limitations of this monitoring

- **Sampled metrics miss sub-second spikes.** Even at 1 s / 2 s sampling, none of the fatal spikes above 64 MiB, which last under 0.1 s, was captured: the highest sampled value during the load test was 2.9 MiB, and the overall maximum (55 MiB) came from the safe 2,000-reading leak test. The kernel's `memory.peak` and OOM log are the authoritative sources. The dashboard shows memory together with the kill markers and the kernel log for that reason.
- **Docker sometimes drops `oom` events.** 10 were recorded for 13 kills. The dashboard therefore also counts exit code 137 and shows the kernel log.
- Restart and exit counters start when the exporter starts. Events from before it ran are visible only in the kernel log or with `docker events --since`.

## Security

- **No secrets in git.** The Grafana admin password lives only in `monitoring/.env` (git-ignored, `chmod 600`). `monitoring/compose.yaml` refuses to start without it.
- No IP addresses, hostnames or credentials are hard-coded. The bind address is configurable and defaults to `127.0.0.1`.
- Anonymous Grafana access is read-only (Viewer). Loki, cAdvisor and the exporter are not published outside the Docker network.
- cAdvisor runs privileged and the exporter and Alloy mount the Docker socket or host logs read-only. That is standard for host-level monitoring, but it means this stack should only run on hosts you control.

## Stop and clean up

```bash
docker compose down                                   # stop the weather-api
docker compose -f monitoring/compose.yaml down        # stop monitoring, keep data
docker compose -f monitoring/compose.yaml down -v     # ...and delete metrics/logs volumes
```

## AI usage disclosure

I carried out this investigation myself, using an AI assistant (Anthropic's Claude, via Claude Code) as a pair-programming and review tool.

**My work:**
- Set up and secured the AWS EC2 environment: the instance, a security group restricted to my IP, Docker Engine and Compose.
- Set the requirements for the solution: keep the monitoring separate from the original application, change none of the original files, no hard-coded credentials or IP addresses, no secrets in the repository, and no fabricated results.
- Deployed the original service and the monitoring stack, and ran every command, test and experiment on my instance.
- Reproduced the crash, collected all the evidence (kernel log, Docker events, `docker inspect` output, application logs, memory measurements) and took all the screenshots.
- Verified every file and every result on the instance, and worked through the problems that came up during deployment.

**Where AI helped:**
- Drafting the configuration files, the exporter and measurement scripts, the dashboard and this README, which I then checked and ran on my instance.
- Suggesting fixes while troubleshooting, for example the cAdvisor version that could not see containers on Docker 29, and Docker resetting `OOMKilled` on auto-restart.
- Fitting the memory measurements to the quadratic model and checking the analysis.
- Committing the final README, the evidence index and the screenshots to this repository at my request.

All results in this repository come from real runs on my instance; none were generated by AI. I understand every component and can explain and change any part of it.
