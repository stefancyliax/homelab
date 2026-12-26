# Monitoring

This document describes metrics, logs and notifications. All components are in the `infra-stack` on `infra-node`. Thus monitoring continues when the applications fail.

| Component | Function | Configuration |
|---|---|---|
| VictoriaMetrics | Keeps metrics for 36 months | `infra-stack/victoriametrics/scrape.yml` |
| Loki | Keeps logs for 14 days | `infra-stack/loki/loki-config.yml` |
| Grafana | Shows metrics and logs | `infra-stack/grafana/provisioning/` |
| ntfy | Sends notifications | `infra-stack/ntfy/` |

## Metrics

VictoriaMetrics reads these targets every 15 seconds:

| Target | Port | Data |
|---|---|---|
| VictoriaMetrics | 8428 | Its own status |
| Comin | 4243 | Deployment status and commit of each node |
| node_exporter | 9100 | CPU, RAM, disks and temperatures |
| Docker | 9323 | Status of the Docker engine |
| cAdvisor | 9280 | CPU, RAM, network and disk I/O of each container |

`NixOS/common.nix` installs the exporters on all NixOS nodes. For a new node, add its address to `scrape.yml`.

Do not set `--containerd-namespace` for cAdvisor. With the default value, the containers keep their correct names.

Two systems push their metrics to VictoriaMetrics with the InfluxDB protocol:

- **Home Assistant:** The `influxdb` integration writes to `http://10.1.23.184:8428/write`.
- **Proxmox:** **Datacenter → Metric Server → InfluxDB** uses `10.1.23.184:8428`.

### Proxmox Hosts

A VM cannot read the sensors of its host. Thus `phil` and `vault` have their own node_exporter. Install it manually:

1. Run these commands on the host:
   ```bash
   apt update && apt install -y prometheus-node-exporter lm-sensors
   sensors-detect --auto
   echo drivetemp > /etc/modules-load.d/drivetemp.conf
   ```
2. Add each driver that `sensors-detect` shows, for example `nct6775`, to `/etc/modules-load.d/sensors.conf`.
3. Load the drivers:
   ```bash
   systemctl restart systemd-modules-load
   ```
4. On `vault` only, set this line in `/etc/default/prometheus-node-exporter`. Without it, the temperature readings prevent the [HDD spin-down](proxmox-setup.md#hdd-spin-down).
   ```bash
   ARGS="--collector.hwmon.chip-exclude=^target"
   ```
5. On `vault`, restart the exporter:
   ```bash
   systemctl restart prometheus-node-exporter
   ```

The physical nodes `nuc` and `gpu-worker` do not have manual steps. If `sensors` on `nuc` does not show a fan, the fan panel stays empty.

### Power Data

Smart plugs measure the power of `vault`, `phil`, `nuc` and `gpu-worker`. Home Assistant writes the values to VictoriaMetrics as `W_value`. To add a host, add the entity ID of its plug to the queries of the "Power draw" panel. Do not include the prefix `sensor.`.

## Dashboards

Grafana loads the dashboards from `infra-stack/grafana/provisioning/dashboards/`:

| Dashboard | File | Content |
|---|---|---|
| Node Exporter | `node_exporter.json` | CPU, memory, network and disks of each node |
| Docker Overview | `docker.json` | Resources of each container |
| NixOS Fleet Versions | `nixos_versions.json` | Commit, failures, necessary restarts and versions of each node |
| Proxmox Cluster | `proxmox.json` | Resources of the hosts and VMs |
| Host Hardware | `proxmox_hardware.json` | CPU, power, temperatures and fans of the physical hosts |
| Commute Time | `commute_time.json` | [Travel time](home-assistant.md#commute-time) from Home Assistant |
| Homelab Logs | `logs.json` | Logs of all nodes, with filters |

## Logs

Grafana Alloy (`services.alloy` in `NixOS/common.nix`) sends the logs of each node to Loki:

| Source | Labels |
|---|---|
| systemd journal | `job="systemd-journal"`, `host`, `unit`, `level` |
| Docker containers | `job="docker"`, `host`, `container` |

- Docker also writes container logs to the journal. Alloy ignores these entries in the journal, thus there are no duplicates.
- Loki uses `log_level: warn`. At `info`, Loki writes a log line for each query and then reads this line again.

Agents read the logs through [Executor](ai-agents.md#executor). An agent examines the logs each day. See [Log Review](ai-agents.md#log-review).

## Notifications

[ntfy](https://ntfy.sh/) sends messages to the phone. Services on the LAN use `http://10.1.23.184:2586/<topic>` without a login.

| Topic | Source | Content |
|---|---|---|
| `homelab-alerts` | btrfs scrub, [agent jobs](ai-agents.md#scheduled-jobs), Matrix bridge | Failures and scrub results |
| `homelab-deployments` | Comin, Dockhand, `nixos-check.yml` | Deployment results and CI failures |
| `homelab-backups` | ZeroByte | Backup results |
| `homelab-system` | [Proxmox](proxmox-setup.md#notifications) | Host events |
| `homelab-security` | 🔲 Frigate | Detected movement |

- Each month, `storage-node` sends the scrub results of `/mnt/data` and `/mnt/backup`. If there is no message, the scrub did not run.
- Set the notifications of Dockhand and ZeroByte in their web pages.
- 🔲 Planned: alerts from Grafana to `homelab-alerts`.
- 🔲 Planned: notifications from Home Assistant, possibly with Telegram.
