# Monitoring

This document describes the monitoring and observability strategy for the homelab — how metrics are collected, stored, and visualized.

**Current status:** ✅ Done — Fully deployed via Docker Compose with declarative provisioning.

## Overview

The monitoring stack runs within the `infra-stack` on the Infrastructure Node. Keeping it in the infrastructure layer ensures visibility into the entire cluster remains available even if the main application services go down.

## Components

### VictoriaMetrics

**Role:** Consolidated time-series database (TSDB) and metrics collector.

VictoriaMetrics acts as the unified metrics backbone for the entire homelab, replacing both Prometheus and InfluxDB:
- **Scraping (Pull):** Periodically scrapes defined Prometheus endpoints via `infra-stack/victoriametrics/scrape.yml`.
- **Ingestion (Push):** Accepts push metrics via InfluxDB Line Protocol (`/write` and `/api/v2/write`) from Home Assistant and Proxmox VE.
- **Long-term Storage:** Configured with a 36-month retention period (`-retentionPeriod=36M`) and high-efficiency compression while consuming minimal RAM (typically 50–150 MB).

| Scrape Target | Port | Description |
|---|---|---|
| VictoriaMetrics self | 8428 | Internal TSDB performance and ingestion telemetry |
| Comin nodes | 4243 | GitOps deployment status (pull success, current revision) |
| Docker daemon | 9323 | Engine-level container counts and daemon telemetry |
| cAdvisor | 9280 | Per-container Docker CPU, memory (working set, RSS, page cache), network, and disk I/O (`--docker_only=true`) |
| Node Exporters | 9100 | Hardware telemetry (CPU, RAM, disk) from all NixOS nodes (including `gpu-worker`) |

### Grafana

**Role:** Visualization and alerting.

Grafana connects to VictoriaMetrics as its primary Prometheus-compatible data source to provide real-time dashboards. Dashboards are declaratively provisioned via `infra-stack/grafana/provisioning/dashboards/`:

**Provisioned dashboards:**

| Dashboard | Data Source | Description |
|---|---|---|
| Node Exporter | VictoriaMetrics / Prometheus | CPU, memory, network, and disk usage across all NixOS VMs, plus hardware temperatures of the Proxmox hosts (`node_exporter.json`) |
| Docker Overview | VictoriaMetrics | Per-container CPU, memory (working set, RSS, page cache), network, disk I/O, and resource summary table via cAdvisor, filterable by host and container (`docker.json`) |
| NixOS Fleet Versions | VictoriaMetrics | Flake rollout across the Comin nodes: commit per node (latest or behind), Comin failures, pending reboots, NixOS release, nixpkgs revision and kernel, plus nodes per commit over time (`nixos_versions.json`) |
| Proxmox Cluster | VictoriaMetrics | Hypervisor resource allocation and VM metrics (`proxmox.json`) |
| Host Hardware | VictoriaMetrics | CPU usage, wall power draw, temperatures and fan speed of `vault`, `phil`, `nuc` and `gpu-worker`, one panel per metric (`proxmox_hardware.json`) |
| Commute Time | VictoriaMetrics | Travel time and route distance to work and home from the Home Assistant travel time sensors, plus a 30-day heatmap per 15-minute slot. Queries convert `min_value` to seconds and use the `clocks` unit (`decimals: 1`) to show hours and minutes (`Xh:YYm`). Needs the `marcusolsson-hourly-heatmap-panel` plugin, preinstalled through `GF_PLUGINS_PREINSTALL` (`commute_time.json`) |
| Homelab Logs | Loki | All logs from every node (systemd journal and Docker containers): volume per host, error and warning counts, and a searchable log stream. Filter by source, host, unit, container, level (Loki's `detected_level`) or a regex (`logs.json`) |

### Loki & Alloy

**Role:** Centralized Log Aggregation.

Loki provides log storage and indexing (similar to Prometheus/VictoriaMetrics but for logs). Grafana Alloy runs on every node as an agent (`services.alloy` in `NixOS/common.nix`) to collect and forward logs to Loki. It replaced Promtail, which was removed in nixos-26.05.

**Sources:**
- **systemd-journal** (`job="systemd-journal"`, labels `host`, `unit`, `level`): Captures all host-level logs from NixOS services (SSH, Comin, Node Exporter, Hermes, etc.).
- **Docker** (`job="docker"`, labels `host`, `container`): Captures logs from all running containers via the Docker socket. Docker's journald log driver also writes container output to the journal (stderr as priority `err`), so the journal source drops entries with a container name to avoid duplicates and false errors.

Loki runs with `log_level: warn`; at `info` it logs every query, and those lines would be shipped back into Loki.

Logs are retained for 14 days by default. Agents access Loki read-only through Executor's `homelab-logs` app (`agent-tools-stack/executor-apps/homelab-logs/`), which queries the Loki HTTP API at `http://10.1.23.184:3100` and exposes `health`, `labels`, `labelValues`, `summary` (per-host/source counts with 7-day rolling baseline averages/maxes), `detectAnomalies` (per-source normalized error/warning signature novelty detection against a 7-day baseline), `queryLogs` (with deduplication and stable `signatureId`s), and `queryRaw`. On `agent-node`, the daily `homelab-log-review` systemd timer (`NixOS/modules/homelab-log-review.nix`, 07:00 Europe/Berlin) runs `agy` (`gemini-4-neon-medium`) with `.agents/skills/homelab-log-review/` (`known-noise.md`) and the `homelab-log-baseline` CLI (90-day rolling pattern history and local quick-mutes in `/home/kay/.local/state/homelab-log-review`) to surface genuinely new or spiking issues in the `Homelab Logs` Matrix room, where thread replies continue investigations or mute recurring patterns via `agy-matrix-bridge`.

## Setup Guide

### 1. Deploy Services

Deploy VictoriaMetrics, Grafana, and Loki in `infra-stack/docker-compose.yml`. All run as Docker containers orchestrated by Dockhand.

### 2. Configure Scrape Targets

Maintain `infra-stack/victoriametrics/scrape.yml` defining:
- Scrape intervals
- Job definitions for each target (VictoriaMetrics self, Comin, Docker, Node Exporters)
- Target addresses for all nodes in the cluster

### 3. Enable Node Exporters

On each NixOS VM, enable `node_exporter` (port 9100) and `services.cadvisor` (port 9280, avoiding `:8080` collisions with `llama-swap`, with `--docker_only=true`, `--containerd=/run/docker/containerd/containerd.sock`, and `--store_container_labels=false`; leave `--containerd-namespace` at its default `k8s.io` so cAdvisor's Docker factory—which hardcodes `moby` internally—claims containers with their real names rather than the containerd factory claiming them by hex ID) via `NixOS/common.nix`. Docker daemon engine metrics are also exposed on port 9323.

VMs cannot see the host's sensors, so the Proxmox hosts `phil` and `vault` run their own `node_exporter` for CPU, board, NVMe and disk temperatures (`node_hwmon_temp_celsius`). This is set up by hand on each host, not GitOps-managed:

```bash
apt update && apt install -y prometheus-node-exporter lm-sensors
sensors-detect --auto                                   # detects board sensor chips
echo drivetemp > /etc/modules-load.d/drivetemp.conf     # SATA disk temperatures
systemctl restart systemd-modules-load
```

`sensors-detect` only prints the chip drivers it found (e.g. `nct6775`) and does not persist them. Add each one to `/etc/modules-load.d/sensors.conf` so the board sensors survive a reboot (`/etc/modules` is obsolete). `coretemp` and NVMe temperatures load on their own.

On `vault`, node_exporter skips the SATA drives. Reading a drive's temperature can reset its spin-down timer (see the [drivetemp docs](https://docs.kernel.org/hwmon/drivetemp.html)), and with a scrape every 15 seconds the HDDs never went to standby. The exclusion is set in `/etc/default/prometheus-node-exporter`:

```bash
ARGS="--collector.hwmon.chip-exclude=^target"
```

Both hosts are listed in the `node_exporter` job in `scrape.yml` and show up in the Node Exporter dashboard under "Hardware temperature monitor".

The bare-metal `nuc` needs no manual setup: the node_exporter from `common.nix` sees its sensors directly. `nodes/nuc/configuration.nix` loads `drivetemp` for a SATA drive and installs `lm_sensors`. Intel NUCs often expose no fan to Linux; if `sensors` on the node lists none, the fan panel stays empty. The bare-metal `gpu-worker` also needs no setup: k10temp gives its CPU temperature and the NZXT Kraken X53 its coolant temperature and pump speed.

The "Power draw" panel in the Host Hardware dashboard shows wall power from each smart plug. Home Assistant writes each power sensor to VictoriaMetrics through its InfluxDB integration. The panel queries `W_value{db="homeassistant", entity_id="..."}` for `vault` (`plug_vault_leistung`), `phil` (`phil_leistung`), `nuc` (`lumi_lumi_plug_maeu01_leistung_3`), and `gpu-worker` (`lumi_lumi_plug_maeu01_leistung_2`); see [home-assistant.md](home-assistant.md). To add another machine, add its sensor entity ID without the `sensor.` prefix to the panel queries.

### 4. Provision Grafana

Use Grafana's declarative provisioning YAMLs (`infra-stack/grafana/provisioning/datasources/datasources.yml`) to pre-configure:
- VictoriaMetrics as default Prometheus-compatible data source (`http://victoriametrics:8428`)
- Prometheus alias datasource for backward compatibility with community dashboards
- Loki data source for logs

### 5. Connect Home Assistant & Proxmox

- **Home Assistant:** Configure Home Assistant's `influxdb` integration (or native `prometheus:` integration) to push sensor data to `http://10.1.23.184:8428/write` for long-term storage and Grafana visualization.
- **Proxmox VE:** Configure Datacenter → Metric Server → InfluxDB (v1) pointing to `10.1.23.184:8428` to export cluster telemetry.

### 6. Enable Logging

Grafana Alloy is deployed natively via the NixOS `common.nix` module to automatically ship journald and Docker logs from all nodes. Loki runs alongside the other monitoring services in the `infra-stack` and is pre-provisioned as a Grafana datasource.

## Notifications

Cluster-wide push notifications are handled by a self-hosted [ntfy](https://ntfy.sh/) instance running in the `infra-stack`. ntfy provides a simple HTTP-based pub-sub API — any service can send a notification with a single `curl` call, and subscribers receive instant push notifications on Android, iOS, or the web UI.

**Why self-hosted instead of ntfy.sh?** The public ntfy.sh service imposes a 250 messages/day cap, which is easily exceeded by Grafana alerts, document consumption events, and workflow completions combined. Self-hosting removes all rate limits and keeps notification payloads entirely on the LAN.

### Topic Convention

| Topic | Source | Description |
|---|---|---|
| `homelab-alerts` | Grafana / btrfs scrub | Infrastructure alerts (CPU, disk, container health), scrub results |
| `homelab-deployments` | Comin / Dockhand / GitHub Actions | Deployment status events |
| `homelab-backups` | ZeroByte | Backup success/failure reports |
| `homelab-documents` | Paperless-ngx (via n8n) | New document consumption events |
| `homelab-workflows` | n8n / Kestra | Workflow completion/failure events |
| `homelab-security` | Frigate / fail2ban | Motion detection, intrusion attempts |
| `homelab-system` | Proxmox / General | Hypervisor events, container restarts, system events |

### Integration Points

- **Proxmox → ntfy:** ✅ Native webhook target in Datacenter → Notifications. See [proxmox-setup.md](proxmox-setup.md#notifications-ntfy).
- **Comin → ntfy:** ✅ `postDeploymentCommand` hook in `modules/comin.nix`. Reports deployment success/failure with node hostname and commit info to `homelab-deployments`.
- **Dockhand → ntfy:** ✅ Configured via the Dockhand web UI. Reports deployment events to `homelab-deployments`.
- **ZeroByte → ntfy:** ✅ Built-in ntfy notification provider, configured via the ZeroByte dashboard to publish to `homelab-backups`.
- **GitHub Actions → ntfy:** ✅ `nixos-check.yml` sends failure notifications to `homelab-deployments` on CI build failures.
- **btrfs scrub → ntfy:** ✅ `ExecStopPost` hook on the scrub service in `nodes/storage-node/configuration.nix`. Reports each monthly scrub of `/mnt/backup` to `homelab-alerts`: low priority when it passes, high when it finds errors, default when it was cancelled.
- **Knowledgebase maintenance & backup timers → ntfy:** ✅ The `ExecStopPost` hook covers `kb-create-daily-note`, `kb-triage-daily-notes`, `kb-enrich-my-inbox`, `kb-vault-health-check`, and `kb-git-backup` in `nodes/agent-node/configuration.nix`. It sends a high-priority alert to `homelab-alerts` when a scheduled run fails.
- **Weekly NixOS flake updater (`nixos-flake-updater`) → ntfy:** ✅ `ExecStopPost` hook in `modules/nixos-flake-updater.nix` (plus warning if `agy` analysis falls back to a raw diff). Sends a high-priority alert to `homelab-alerts` on runtime errors; normal weekly PR summaries go to the `Homelab` Matrix room via `@agy`.
- **Daily homelab log review (`homelab-log-review`) → Matrix / ntfy:** ✅ Configured in `modules/homelab-log-review.nix` on `agent-node` (daily 07:00). Posts English log review reports (or an all-clear heartbeat) to the `Homelab Logs` Matrix room via `@agy`, and sends high-priority job failure alerts to `ntfy` (`homelab-alerts`).
- **Twice-daily product deal finder (`product-deal-finder`) → Matrix / ntfy:** ✅ Configured in `modules/product-deal-finder.nix` on `agent-node` (daily at `07:00` and `17:00`). Posts matching new or cheaper deals as `m.thread` replies inside each product's thread in `Product Deals` via `@agy` (silent when no deals match). Sends high-priority job failure alerts to `ntfy` (`homelab-alerts`).
- **Matrix capture bridge (`agy-matrix-bridge`) → ntfy:** ✅ Configured in `modules/agy-matrix-bridge.nix`. Sends a high-priority alert to `homelab-alerts` when voice transcription, media download, or `agy -p` processing fails.
- **Obsidian tag watcher (`kb-tag-watcher`) → ntfy:** 🔲 Planned (`modules/kb-tag-watcher.nix`). High-priority failure alerts to `homelab-alerts` (optional completion notifications TBD).
- **Grafana → ntfy:** 🔲 Planned. Webhook contact point targeting `homelab-alerts`.
- **Home Assistant → ntfy:** 🔲 Planned. Will likely use Telegram instead.

