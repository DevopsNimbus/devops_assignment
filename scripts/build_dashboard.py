"""Generates monitoring/grafana/dashboards/weather-api.json.

The dashboard is kept as code so each panel's query and explanation is easy
to review. Re-run after editing:  python3 scripts/build_dashboard.py
"""
import json
import pathlib

PROM = {"type": "prometheus", "uid": "prometheus"}
LOKI = {"type": "loki", "uid": "loki"}
SVC = 'service="$service"'
_id = 0


def nid():
    global _id
    _id += 1
    return _id


def target(expr, legend="", ds=PROM, instant=False, fmt=None, ref="A"):
    t = {"datasource": ds, "expr": expr, "refId": ref, "legendFormat": legend}
    if instant:
        t["instant"] = True
        t["range"] = False
    if fmt:
        t["format"] = fmt
    return t


def panel(ptype, title, desc, x, y, w, h, targets, unit=None, **extra):
    p = {
        "id": nid(), "type": ptype, "title": title, "description": desc,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "datasource": targets[0]["datasource"] if targets else PROM,
        "targets": targets,
        "fieldConfig": {"defaults": {}, "overrides": []},
        "options": {},
    }
    if unit:
        p["fieldConfig"]["defaults"]["unit"] = unit
    for k, v in extra.items():
        if k == "defaults":
            p["fieldConfig"]["defaults"].update(v)
        elif k == "overrides":
            p["fieldConfig"]["overrides"] = v
        else:
            p[k] = v
    return p


def row(title, y):
    return {"id": nid(), "type": "row", "title": title, "collapsed": False,
            "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": []}


def thresholds(*steps):
    return {"mode": "absolute",
            "steps": [{"color": c, "value": v} for v, c in steps]}


def stat(title, desc, x, y, expr, unit="none", steps=((None, "green"),), mappings=None,
         legend="", w=4, h=4, instant=True, text_mode="auto"):
    d = {"thresholds": thresholds(*steps), "color": {"mode": "thresholds"}}
    if mappings:
        d["mappings"] = mappings
    return panel("stat", title, desc, x, y, w, h, [target(expr, legend, instant=instant)], unit,
                 defaults=d,
                 options={"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                          "colorMode": "background", "graphMode": "none", "textMode": text_mode,
                          "justifyMode": "center"})


def ts(title, desc, x, y, w, h, targets, unit, overrides=None, draw="line", stack=False, extra_defaults=None):
    custom = {"drawStyle": draw, "lineWidth": 2, "fillOpacity": 15 if draw == "line" else 80,
              "showPoints": "never", "spanNulls": False, "axisSoftMin": 0}
    if stack:
        custom["stacking"] = {"mode": "normal"}
    d = {"custom": custom, "color": {"mode": "palette-classic"}}
    if extra_defaults:
        d.update(extra_defaults)
    return panel("timeseries", title, desc, x, y, w, h, targets, unit, defaults=d,
                 overrides=overrides or [],
                 options={"legend": {"displayMode": "table", "placement": "bottom",
                                     "calcs": ["lastNotNull", "max"]},
                          "tooltip": {"mode": "multi", "sort": "desc"}})


def logs(title, desc, x, y, w, h, expr):
    return panel("logs", title, desc, x, y, w, h, [target(expr, ds=LOKI)],
                 options={"showTime": True, "wrapLogMessage": True, "sortOrder": "Descending",
                          "enableLogDetails": True, "dedupStrategy": "none",
                          "prettifyLogMessage": False})


def color_override(name, color, dashed=False, fill=None):
    props = [{"id": "color", "value": {"mode": "fixed", "fixedColor": color}}]
    if dashed:
        props.append({"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 6]}})
        props.append({"id": "custom.fillOpacity", "value": 0})
    if fill is not None:
        props.append({"id": "custom.fillOpacity", "value": fill})
    return {"matcher": {"id": "byName", "options": name}, "properties": props}


panels = []
y = 0

# ---------------- Row 1: health at a glance ----------------
panels.append(row("Health at a glance", y)); y += 1
panels += [
    stat("Container status", "Is the container running right now? (docker inspect State.Running)",
         0, y, f'max(docker_container_running{{{SVC}}})',
         steps=((None, "red"), (1, "green")),
         mappings=[{"type": "value", "options": {"0": {"text": "DOWN", "color": "red"},
                                                 "1": {"text": "RUNNING", "color": "green"}}}]),
    stat("Restarts (total)", "Docker RestartCount: how many times the restart policy has brought the container back since it was created.",
         4, y, f'max(docker_container_restart_count{{{SVC}}})',
         steps=((None, "green"), (1, "red"))),
    stat("Restarts in time range", "Restarts during the time range selected at the top right.",
         8, y, f'round(sum(increase(docker_container_restart_count{{{SVC}}}[$__range])))',
         steps=((None, "green"), (1, "red"))),
    stat("OOM events (since monitoring start)", "Docker 'oom' events: the kernel hit this container's memory limit and invoked the OOM killer. One crash can emit more than one event.",
         12, y, f'sum(docker_container_events_total{{{SVC},action="oom"}}) or vector(0)',
         steps=((None, "green"), (1, "red"))),
    stat("Exits by exit code (since monitoring start)", "Container exits (Docker 'die' events) grouped by exit code. 137 = SIGKILL (OOM killer), 2 = Go panic, 1 = fatal error, 143 = docker stop.",
         16, y, f'sum by (exit_code) (docker_container_exits_total{{{SVC}}})',
         legend="exit code {{exit_code}}", steps=((None, "orange"),), text_mode="value_and_name"),
]
g = panel("gauge", "Memory used / limit (now)",
          "Working-set memory as a share of the container memory limit (mem_limit). The kernel OOM-kills the process when usage reaches 100% and nothing can be reclaimed.",
          20, y, 4, 4,
          [target(f'max(container_memory_working_set_bytes{{{SVC}}}) / max(container_spec_memory_limit_bytes{{{SVC}}} > 0)', instant=True)],
          "percentunit",
          defaults={"min": 0, "max": 1, "thresholds": thresholds((None, "green"), (0.6, "orange"), (0.8, "red"))},
          options={"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                   "showThresholdMarkers": True})
panels.append(g)
y += 4
panels.append(panel(
    "table", "Active alerts",
    "Prometheus alerting rules currently pending/firing (monitoring/prometheus/alerts.yml). Also visible at http://localhost:9090/alerts.",
    0, y, 24, 5,
    [target('ALERTS{alertstate=~"firing|pending"}', instant=True, fmt="table")],
    transformations=[{"id": "organize", "options": {
        "excludeByName": {"Time": True, "Value": True, "__name__": True, "job": True,
                          "instance": True, "action": True},
        "indexByName": {"alertstate": 0, "severity": 1, "alertname": 2, "name": 3, "service": 4,
                        "exit_code": 5},
        "renameByName": {"alertstate": "State", "severity": "Severity", "alertname": "Alert",
                         "name": "Container", "service": "Service", "exit_code": "Exit code"}}}],
    defaults={"noValue": "-", "custom": {"cellOptions": {"type": "color-text"}}},
    overrides=[{"matcher": {"id": "byName", "options": "State"},
                "properties": [{"id": "mappings", "value": [{"type": "value", "options": {
                    "firing": {"color": "red", "text": "FIRING"},
                    "pending": {"color": "orange", "text": "pending"}}}]}]}],
    options={"showHeader": True, "cellHeight": "sm"}))
y += 5

# ---------------- Row 2: memory ----------------
panels.append(row("Memory  -  is the container hitting its limit?", y)); y += 1
panels.append(ts(
    "Memory usage vs limit",
    "Working set = memory that cannot be reclaimed (what the OOM killer looks at). RSS = Go heap + stacks. Usage includes page cache. The dashed red line is the 64 MiB mem_limit. Red vertical markers = container died. Note: samples are taken every 1-2 s, so a spike that ends in an OOM kill within a second may not be drawn all the way to the limit - the OOM events / exit code 137 / kernel log are the authoritative proof.",
    0, y, 16, 9,
    [target(f'max(max_over_time(container_memory_working_set_bytes{{{SVC}}}[$__interval]))', "working set", ref="A"),
     target(f'max(max_over_time(container_memory_rss{{{SVC}}}[$__interval]))', "rss", ref="B"),
     target(f'max(max_over_time(container_memory_usage_bytes{{{SVC}}}[$__interval]))', "usage (incl. cache)", ref="C"),
     target(f'max(container_spec_memory_limit_bytes{{{SVC}}} > 0)', "memory limit", ref="D")],
    "bytes",
    overrides=[color_override("memory limit", "red", dashed=True),
               color_override("working set", "orange", fill=25),
               color_override("rss", "yellow"),
               color_override("usage (incl. cache)", "blue", fill=0)]))
panels.append(ts(
    "Request payload size (load test)",
    "Number of readings test_endpoint.py sent in each request, parsed from the load-test log (Loki). It doubles every iteration; compare its timing with the memory graph on the left. Only populated when the test is started with `make test`.",
    16, y, 8, 9,
    [target('max(max_over_time({job="load-test"} |~ "Iteration \\\\d+: \\\\d+ readings" '
            '| regexp "Iteration (?P<iteration>\\\\d+): (?P<readings>\\\\d+) readings" '
            '| unwrap readings [$__auto]))', "readings per request", ds=LOKI)],
    "short", draw="points",
    extra_defaults={"custom": {"drawStyle": "points", "pointSize": 8, "showPoints": "always",
                               "scaleDistribution": {"type": "log", "log": 2}, "fillOpacity": 0}}))
y += 9

# ---------------- Row 3: CPU / network / restarts ----------------
panels.append(row("CPU, network and restarts", y)); y += 1
panels.append(ts(
    "CPU usage",
    "CPU time used per second, in cores (1.0 = one full vCPU). No CPU limit is set on the weather-api, so CPU cannot kill it; spikes show request parsing and garbage collection.",
    0, y, 8, 8,
    [target(f'sum(rate(container_cpu_usage_seconds_total{{{SVC}}}[10s]))', "cpu cores")],
    "none", extra_defaults={"decimals": 2}))
panels.append(ts(
    "Network I/O",
    "Bytes per second received (requests coming in) and transmitted (responses). Large receive spikes = large request payloads arriving.",
    8, y, 8, 8,
    [target(f'sum(rate(container_network_receive_bytes_total{{{SVC}}}[10s]))', "received", ref="A"),
     target(f'sum(rate(container_network_transmit_bytes_total{{{SVC}}}[10s]))', "transmitted", ref="B")],
    "Bps",
    overrides=[color_override("received", "green"), color_override("transmitted", "purple")]))
panels.append(ts(
    "Restart rate & lifecycle events",
    "Bars: Docker container events per 30s (oom, die, start). Line: cumulative restart count. A healthy service shows nothing here.",
    16, y, 8, 8,
    [target(f'sum by (action) (increase(docker_container_events_total{{{SVC},action=~"oom|die|start"}}[30s])) > 0', "{{action}}", ref="A"),
     target(f'max(docker_container_restart_count{{{SVC}}})', "restart count (total)", ref="B")],
    "short", draw="bars",
    overrides=[color_override("oom", "red"), color_override("die", "orange"), color_override("start", "green"),
               {"matcher": {"id": "byName", "options": "restart count (total)"},
                "properties": [{"id": "custom.drawStyle", "value": "line"},
                               {"id": "custom.axisPlacement", "value": "right"},
                               {"id": "custom.fillOpacity", "value": 0},
                               {"id": "color", "value": {"mode": "fixed", "fixedColor": "blue"}}]}]))
y += 8

# ---------------- Row 4: logs ----------------
panels.append(row("Logs", y)); y += 1
panels.append(logs("Application logs (weather-api stdout/stderr)",
                   "Everything the service writes to stdout/stderr, collected by Alloy from Docker.",
                   0, y, 12, 10, f'{{job="docker", {SVC}}}'))
panels.append(logs("Container lifecycle events (Docker)",
                   "oom / kill / die (with exit code) / start events for this service, from the Docker event stream.",
                   12, y, 12, 10,
                   f'{{job="docker", service="docker-state-exporter"}} |= "container event" |= `"compose_service":"$service"`'
                   ' | json | line_format `{{ .action | upper }}  container={{ .container_name }}'
                   '{{ if .exit_code }}  exit_code={{ .exit_code }}{{ end }}{{ if .signal }}  signal={{ .signal }}{{ end }}`'))
y += 10
panels.append(logs("Kernel OOM-killer messages (host kern.log)",
                   "The kernel's own record of OOM kills: which process was killed, in which memory cgroup, and its memory usage at the time.",
                   0, y, 12, 9,
                   '{job="kernel"} |~ "(?i)out of memory|oom-kill|oom_reaper|killed process|memory cgroup"'))
panels.append(logs("Load-test client output (test_endpoint.py)",
                   "Output of the load-test client when started with `make test`: payload size per iteration and the server's responses/errors.",
                   12, y, 12, 9, '{job="load-test"}'))

dashboard = {
    "uid": "weather-api",
    "title": "Weather API - Crash Investigation",
    "description": "Memory, CPU, network, restarts and logs for the weather-api container.",
    "tags": ["weather-api", "docker", "observability"],
    "timezone": "browser",
    "editable": True,
    "graphTooltip": 1,  # shared crosshair: hover one graph, see the same moment on all
    "refresh": "5s",
    "time": {"from": "now-15m", "to": "now"},
    "schemaVersion": 41,
    "templating": {"list": [{
        "name": "service", "label": "Compose service", "type": "query",
        "datasource": PROM,
        "query": {"query": "label_values(docker_container_info, service)", "refId": "service"},
        "definition": "label_values(docker_container_info, service)",
        "current": {"text": "weather-api", "value": "weather-api"},
        "refresh": 2, "includeAll": False, "multi": False, "sort": 1,
    }]},
    "annotations": {"list": [
        {"builtIn": 1, "datasource": {"type": "grafana", "uid": "-- Grafana --"}, "enable": True,
         "hide": True, "iconColor": "rgba(0, 211, 255, 1)", "name": "Annotations & Alerts",
         "type": "dashboard"},
        {"name": "Container died", "datasource": LOKI, "enable": True, "iconColor": "red",
         "expr": '{job="docker", service="docker-state-exporter"} |= `"action":"die"` |= `"compose_service":"$service"` | json',
         "titleFormat": "container died", "textFormat": "exit code {{exit_code}}",
         "instant": False},
    ]},
    "panels": panels,
}

out = pathlib.Path(__file__).resolve().parent.parent / "monitoring/grafana/dashboards/weather-api.json"
out.write_text(json.dumps(dashboard, indent=2) + "\n")
print(f"wrote {out} ({len(panels)} panels)")
