# Evidence

Raw outputs behind the root-cause analysis in the main README. All of it was
captured on 2026-12-09 on an EC2 t3.medium running the unchanged `compose.yaml`.
Times are UTC.

| File | What it is |
|---|---|
| `run1-load-test-output.txt` | Output of the supplied `test_endpoint.py`: OK up to 2,560 readings, connection errors from 5,120 |
| `run1-inspect.txt` | `docker inspect` after the load test: RestartCount=7 but `OOMKilled=false ExitCode=0` (reset by the auto-restart) |
| `run1-docker-events.txt` | Docker `oom` / `die` / `start` events during the load test: 7 x `die exitCode=137`, 6 `oom` events |
| `run1-kernel-oom.txt` | Kernel OOM-killer messages for the 7 load-test kills (`CONSTRAINT_MEMCG`, anon-rss ~64.9 MB) |
| `run1-app-logs.txt` | weather-api logs: `Processing N readings...`, no panic or error before each death |
| `run1-prometheus.txt` | Prometheus queries after the load test (restarts, exit codes, sampled memory) |
| `run2-memory-sweep.txt` | `scripts/memory_probe.py sweep`: peak memory per request size, killed from 2,750 readings |
| `run3-leak-test.txt` | `scripts/memory_probe.py repeat 2000 15`: no restarts, no growth, so no leak |
| `all-kernel-oom.txt` | Kernel OOM-killer messages for all 13 kills (load test 11:20, sweep 11:28) |
| `all-docker-die-events.txt` | Docker `die` events for all 13 kills, every one `exitCode=137` (epoch timestamps) |
| `run4-alert-test.txt` | Separate alerting test (kill 14): one 3,000-reading request, OOM-killed; used for the "alerts firing" screenshots |

## Screenshots (`screenshots/`)

Grafana shows times in the browser's time zone (IST, UTC+5:30): 16:50 on a screenshot = 11:20 UTC in the text files.

| File | What it proves |
|---|---|
| `00-baseline-healthy.png` | Before any test: running, 0 restarts, memory ~2% of the limit |
| `01-health-after-sweep-15m.png` | After the memory sweep: 13 restarts, 6 in the last 15 min, all exit code 137; Docker recorded only 10 `oom` events |
| `02-health-memory-payload-1h.png` | Both runs in one hour: kill markers on the memory and payload panels |
| `03-memory-payload-cpu-network.png` | Memory vs limit (leak-test plateau), payload size per request up to 655K readings, CPU and network |
| `04-cpu-network-restarts-logs.png` | CPU max 0.02 cores and network max 126 kB/s (not the cause), restart steps 7 then 13, app and lifecycle logs |
| `05-kernel-oom-loadtest-logs.png` | Kernel `Memory cgroup out of memory ... CONSTRAINT_MEMCG` lines and the load test's connection errors |
| `08a`-`08d-prometheus-alert-rules.png` | The 7 Prometheus alert rules loaded (inactive between tests) |
| `15a-alerts-firing-health.png` | Run 4: ContainerOOMKilled, ContainerRestarting and ContainerCrashed (exit 137) firing; restarts 14 |
| `15b-cpu-network-restarts.png` | Run 4: the single kill on the CPU, network and restart panels; memory sampling misses the spike (max 3.3 MiB) |
| `15c-logs-one-kill.png` | Run 4: `Processing 3000 readings...`, then OOM, DIE exit 137, START, `listening on :8080` |
| `15d-kernel-oom.png` | Run 4: the kernel OOM-kill for the same request |
