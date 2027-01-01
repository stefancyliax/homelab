# Architecture Overview

This document describes the physical and virtual infrastructure of the homelab, including hardware, networking, and how services are distributed across nodes.

## Hardware

### Proxmox Host `phil`

| Component | Spec |
|---|---|
| CPU | Intel Core i5-1235U |
| iGPU | Iris Xe (80 EU) — 🔲 planned passthrough to `frigate-node` |
| RAM | 32 GB |
| Storage | Boot SSD (`local`, `local-lvm`), a 500 GB Samsung 860 EVO passed through to `services-node`, and a 512 GB SanDisk Ultra 3D (🔲 for Frigate). See [proxmox-setup.md](proxmox-setup.md#storage-configuration) |

Runs the control plane and the light application VMs. See [proxmox-setup.md](proxmox-setup.md) for the hypervisor configuration details.

### Proxmox Host `vault`

| Component | Spec |
|---|---|
| CPU | Intel Core i5-12600K |
| iGPU | UHD 770 (32 EU) — ✅ passed through to `storage-node` for Jellyfin |
| RAM | 48 GB (32 GB + 16 GB) |
| Storage | NVMe SSD (Proxmox and VM disks), SATA SSD (Garage data, passed through to `agent-tools-node`); HDDs: 6 TB, 2 TB, 1 TB (9 TB total, passed through to `storage-node`) |

The NAS box: a standalone Proxmox host that holds the HDDs and runs the storage, media and compute-heavy VMs. The NAS shares run on the [`storage-node`](#storage-node-nixos-vm) VM, which has the 6 TB, 2 TB and 1 TB disks. Not clustered with `phil` — see [proxmox-setup.md](proxmox-setup.md#multi-host-management).

### GPU Worker (Physical Node)

| Component | Spec |
|---|---|
| CPU | Desktop-class (TBD) |
| GPU | Nvidia RTX 5060 Ti 16 GB |
| OS | NixOS (managed via Comin) |

A dedicated physical node for AI inference. Not always online — powers on when needed. See [gpu-worker.md](gpu-worker.md) for the full provisioning guide.

### Intel NUC (`nuc`, Physical Node)

| Component | Spec |
|---|---|
| CPU | Intel Core i3-8109U |
| iGPU | Iris Plus 655 |
| RAM | 16 GB |
| OS | NixOS (managed via `Comin`) |
| Network | Ethernet only (`10.1.23.5`). Wi-Fi is disabled because USB 3 interference dropped the link and broke routing next to Ethernet. |

`nuc` is a bare-metal NixOS node for development. NixOS installs `git`, `ethtool`, `lm_sensors`, and `Antigravity` (`agy`) from `nixpkgs-agents` (see [deployment.md](deployment.md#agent-cli-versions)). NixOS also runs `agy-remote-control.service` as `stefan` once `stefan` signs in with `agy`. A webcam and an ESP32 connect over USB. `stefan` belongs to the `video` and `dialout` groups for direct device access.

`NixOS/nodes/nuc/configuration.nix` includes two NUC8 stability workarounds:

- **Idle and PCIe power-state workarounds:** Sets `pcie_port_pm=off`, `pcie_aspm=off`, `intel_idle.max_cstate=1`, and `i915.enable_dc=0`. This prevents NUC8 idle freezes and empty-USB-C PCIe power-management errors.
- **Intel I219-V (`e1000e`) stability:** Sets `SmartPowerDownEnable=0` and runs `nuc-nic-disable-eee.service` (`ethtool --set-eee eno1 eee off`) before `NetworkManager`. This stops `eno1` from flapping between 1000 Mbps, 100 Mbps, and Link Down on Unifi switches.

✅ Running, managed via `Comin`. See [deployment.md](deployment.md#provisioning-the-nuc).

## Networking

| Concern | Solution |
|---|---|
| DHCP / DNS | Unifi networking system |
| IoT Isolation | Dedicated VLAN for IoT devices |
| Remote Access | Tailscale (MagicDNS for device name resolution) |
| Public Exposure | **None** — nothing is forwarded from the WAN router |
| SSL Certificates | Caddy with automatic ACME via Porkbun DNS challenge |

### DNS Configuration

All services are accessed via `*.home.stefancyliax.de` subdomains. DNS is configured at two levels:

| Level | Record | Target | Purpose |
|---|---|---|---|
| **Porkbun (Public DNS)** | `*.home.stefancyliax.de` → A record | `10.1.23.184` | Ensures all clients (LAN, Tailscale, any DNS resolver) resolve to the infra-node |
| **Unifi (Local DNS)** | `*.home.stefancyliax.de` → A record | `10.1.23.184` | Local override (optional, but provides faster resolution on LAN) |

> [!NOTE]
> The public A record points to a private RFC 1918 IP. This is intentional — the address is only reachable on the LAN or via Tailscale. External users get a valid DNS response but cannot connect.

### SSL / TLS

Caddy runs on the `infra-node` and automatically provisions wildcard TLS certificates for `*.home.stefancyliax.de` using the Porkbun DNS-01 ACME challenge. All service subdomains get trusted HTTPS without manual certificate management.

### Tailscale Configuration

The `infra-node` acts as a Tailscale Subnet Router, allowing remote devices to access internal subnets without opening WAN ports.

**Manual Setup Steps:**
1. **NixOS Configuration:** IP forwarding and `services.tailscale.enable = true` are defined declaratively in the `infra-node` flake.
2. **Apply Configuration:** Commit and push so Comin deploys the configuration onto the node.
3. **Advertise Routes:** SSH into the `infra-node` and run:
   ```bash
   sudo tailscale up --advertise-routes=10.1.23.0/24
   ```
4. **Approve in Dashboard:** Go to the Tailscale admin console, locate `infra-node`, select "Edit route settings", and toggle the subnet routes switch to "on".

Remote clients with Tailscale can then access all `*.home.stefancyliax.de` services — DNS resolves to `10.1.23.184` (via the public A record), and traffic reaches the infra-node through the Tailscale subnet route.

## Virtual Machine Landscape

Guests are spread over two standalone Proxmox hosts. Each VM is isolated to separate concerns.

| Guest | Host | Type | Status |
|---|---|---|---|
| `infra-node` | `phil` | NixOS VM | ✅ Running |
| `services-node` | `phil` | NixOS VM | ✅ Running |
| HAOS | `phil` | Appliance VM | ✅ Running |
| `frigate-node` | `phil` | NixOS VM (🔲 planned: Iris Xe + dedicated SSD passthrough) | ✅ Running |
| Proxmox Datacenter Manager | `phil` | Appliance VM | ✅ Running |
| `storage-node` | `vault` | NixOS VM with the UHD 770 and the 6 TB, 2 TB and 1 TB HDDs passed through | ✅ Running |
| `runner-node` | `vault` | NixOS VM | ✅ Running |
| `agent-node` | `vault` | NixOS VM | ✅ Running — supersedes retired `hermes-node` |
| `agent-tools-node` | `vault` | NixOS VM | ✅ Running |
| `dev-node` | `vault` | NixOS VM | ✅ Running — `agy` login pending |
| `canary-node` | `vault` | NixOS VM (on-demand, VMID `104`, `10.1.23.208`) | 🚧 Configured — powers on only for weekly flake update tests |

### Workload Placement

**Which host:**

- **`phil`** — control plane and light apps: ingress, SSO, monitoring, Home Assistant, the `services-stack`. Also Frigate, because its iGPU is the stronger one for OpenVINO detection and it sits next to HAOS.
- **`vault`** — anything that needs the HDDs, CPU for builds, or a device physically attached to it: NAS, Jellyfin, the scanner service, the GitHub runner, `agent-node`, `dev-node`, and `agent-tools-node` with the services the agents rely on (Speaches, Synapse, Garage and others).

`phil` has 32 GB of RAM, and `vault` has 48 GB. Always-on VMs on `vault` allocate 44 GB: `agent-node` (12 GB), `dev-node` (12 GB), `agent-tools-node` (10 GB), `storage-node` (6 GB), and `runner-node` (4 GB). That leaves 4 GB unallocated before host overhead, which covers the 4 GB that `canary-node` uses during an on-demand test run.

Each iGPU is passed through to exactly one VM, so Frigate (`phil`) and Jellyfin (`vault`) never compete for it.

**Which form:**

| Form | Use for | Examples |
|---|---|---|
| Docker Compose in a NixOS VM | Default for anything shipped as a container image. Deployed via Dockhand/Hawser. | Jellyfin, Frigate, BamBuddy, scanner service |
| Native NixOS service in a NixOS VM | Things tied to the OS, the disks or the hardware. | Samba, Garage, GitHub runner, llama-swap |
| Appliance VM | Software that ships its own OS. Not GitOps-managed, so kept to a minimum and documented manually. | HAOS, PDM |
| Proxmox CT | Not used. Only a fallback if iGPU passthrough to a VM fails. | — |

Docker is never run inside a CT.

### Node Details

#### Infrastructure Node (NixOS VM)

Hosts foundational services that must remain operational even if the application layer fails. It also acts as the **Tailscale Subnet Router** to provide secure remote access to the homelab.

| Service | Type | Status |
|---|---|---|
| [Dockhand](https://github.com/nicotsx/dockhand) | Native NixOS OCI container | ✅ Running |
| [Homepage](https://gethomepage.dev/) | Docker Compose (`infra-stack`) | ✅ Running |
| Tailscale Subnet Router | Native NixOS Service | ✅ Running |
| [ntfy](https://ntfy.sh/) | Docker Compose (`infra-stack`) | ✅ Running |
| VictoriaMetrics / Grafana / Loki | Docker Compose (`infra-stack`) | ✅ Running |

Dockhand is deployed natively via NixOS modules (`virtualisation.oci-containers`) to ensure it stays operational independently of Docker Compose. It orchestrates application deployments across the cluster by receiving webhooks from the CI pipeline.

#### Services Node (NixOS VM)

Hosts user-facing application workloads via Docker Compose, orchestrated by Dockhand through the [Hawser](https://github.com/nicotsx/hawser) agent. See [services.md](services.md) for the full list. Also hosts local Samba network shares (`paperless-consume` and `grimmory-bookdrop`) discoverable via WSDD.

NextExplorer has moved to [`storage-node`](#storage-node-nixos-vm). Speaches already runs on [`agent-tools-node`](#agent-tools-node-nixos-vm). Paperless, ZeroByte and Grimmory stay.

#### GitHub Runner (NixOS VM)

Executes GitHub Actions pipelines. Evaluates pull requests and commits with `NixOS/check-nodes.sh` and triggers Dockhand webhooks for application deployments. See [deployment.md](deployment.md#cicd-pipeline).

| Service | Type | Status |
|---|---|---|
| GitHub Actions Runner (`github-runner-homelab.service`) | Native NixOS Service | ✅ Running |

`runner-node` runs on `vault` as a NixOS VM declared in `NixOS/modules/github-runner.nix`. `Comin` manages `runner-node` like every other NixOS VM. It runs as a VM rather than a CT because it executes workflow code. `nixos-check.yml` triggers on `pull_request`, and the repository requires approval for all outside contributors. For defense in depth, `NixOS/nodes/runner-node/configuration.nix` restricts outbound LAN traffic through a `runner-egress` firewall chain. The chain allows internet egress, local `DHCP`/`DNS`/`NTP`, and three endpoints on `infra-node` (`10.1.23.184`): `Dockhand` webhooks (`:3000`), `ntfy` (`:2586`), and `Loki` (`:3100`). It rejects all other outbound traffic to RFC 1918, `Tailscale`/CGNAT (`100.64.0.0/10`), link-local (`169.254.0.0/16`), and IPv6 ULA (`fc00::/7`) ranges.

#### Storage Node (NixOS VM)

**Status:** ✅ Running on `vault`, with the Samba shares, Jellyfin, NextExplorer and the scanner service. The UHD 770 (see [proxmox-setup.md](proxmox-setup.md#igpu-passthrough)) and the 6 TB, 2 TB and 1 TB HDDs are passed through. 🔲 Planned: BamBuddy.

Managed NixOS rather than Unraid: with a 6 TB + 2 TB + 1 TB set, any parity scheme (Unraid or SnapRAID) needs the 6 TB disk as parity and leaves only 3 TB usable, so Unraid's mixed-size array brings no benefit here.

| Service | Type |
|---|---|
| Samba shares | Native NixOS service (`modules/nas-shares.nix`), ✅ running. See [services.md](services.md#file-sharing--ingestion) |
| [Jellyfin](https://jellyfin.org/) | Docker Compose (`storage-stack`), QuickSync via the passed-through UHD 770. Reads `/mnt/data/media` on the 6 TB disk |
| [NextExplorer](https://github.com/nxzai/explorer) | Docker Compose (`storage-stack`), ✅ moved. Serves `/mnt/data/shared` and `/mnt/data/media` on the 6 TB disk |
| [BamBuddy](https://bambuddy.cool/index.html) | Docker Compose (`storage-stack`) |
| Scanner service (HP ScanJet Pro 2600 f1) | Docker Compose (`storage-stack`), built from `storage-stack/scanner`. The scanner stands next to `vault` and is passed through by USB; scans are written to the `paperless-consume` share on `services-node`, mounted at `/mnt/paperless-consume` |

Disk roles (no parity; important shares are backed up instead, media is re-acquirable). All three HDDs are passed through by-id to `storage-node`. Garage lives on `agent-tools-node` and has its own SSD there, so the 1 TB disk is plain scratch:

| Disk | Role | Filesystem |
|---|---|---|
| 6 TB | Bulk storage: media and general shares, at `/mnt/data` (monthly scrub) | btrfs |
| 1 TB | Scratch, at `/mnt/scratch` | XFS |
| 2 TB | Local backup copy of the important shares, at `/mnt/backup` (monthly scrub). | btrfs |

btrfs is used where there is no second copy on the same disk set: its checksums reveal which file went bad so it can be restored. XFS is what Garage recommends for its data directory, since Garage checksums its own data; the Garage SSD on `agent-tools-node` uses it too.

Storage and Jellyfin share one VM because Jellyfin needs both the disks and the iGPU — this avoids NFS/virtiofs hops between VMs.

#### Agent Tools Node (`agent-tools-node`, NixOS VM)

**Status:** ✅ Running on `vault`, with the Compose services below (including the [Executor](https://executor.sh/) MCP gateway for the agents), Garage and artifact hosting. 🔲 Planned: pilot.

The services the AI agents and workflows rely on, kept apart from the general apps on `services-node` and from the agents themselves on `agent-node`.

| Service | Type |
|---|---|
| [Speaches (STT)](https://github.com/speaches-ai/speaches) | Docker Compose (`agent-tools-stack`). OpenAI-compatible STT API at `10.1.23.12:8000` for the agents, Whisper `deepdml/faster-whisper-large-v3-turbo-ct2` (int8, German and English, kept loaded; ~9 s per short message, ~2 GB RAM). The model sits in the `speaches_hf_cache` volume; on a fresh volume download it once with `curl -X POST http://10.1.23.12:8000/v1/models/deepdml/faster-whisper-large-v3-turbo-ct2` (the `latest-cpu` image has no preload option). Replaced Parakeet, whose int8 model returned empty text for short German voice messages |
| [Garage](https://garagehq.deuxfleurs.fr/) S3 (~100 GB, dev use) | Native NixOS service (`services.garage`, `modules/garage.nix`). Data on the SATA SSD passed through from `vault` (XFS, `/mnt/garage`), metadata on the VM disk |
| Artifact hosting (Claude/Gemini HTML artifacts) | One Garage website bucket behind one Caddy route on `infra-node`; each artifact is a path, published by an S3 upload. No authentication |
| [Synapse](https://github.com/element-hq/synapse) (Matrix homeserver) | Docker Compose (`agent-tools-stack`), `synapse` + `synapse-db` (Postgres), ✅ running. Chat with Hermes and Antigravity (`agy`) from Element on the phone and laptop. See [Matrix homeserver](#matrix-homeserver) |
| [Executor](https://executor.sh/) (MCP gateway) | Docker Compose (`agent-tools-stack`), ✅ running. One MCP endpoint for the agents in front of the connected accounts and local services, at `https://executor.home.stefancyliax.de/org/<org>/mcp` (port 4400; people sign in through Authelia OIDC, admins only; no `forward_auth`, since the agents send a bearer token). Pinned beta image; all state in the `executor_data` volume, except the session secret and the encryption key, which come from the Dockhand env (`BETTER_AUTH_SECRET`, `EXECUTOR_ENCRYPTION_KEY`). A restored volume is only usable with the same encryption key. `EXECUTOR_APPS_ALLOW_PRIVATE_FETCH=true` lets app code reach the LAN and Tailscale, for every app in the instance, so only self-written or reviewed apps get installed. Hosts `s3-publish` (Garage artifacts), `agent-browser` (Playwright MCP), `homelab-logs` (read-only Loki client for `http://10.1.23.184:3100` with 7-day rolling baseline and per-source pattern novelty detection; source tracked in `agent-tools-stack/executor-apps/homelab-logs/`), `home-assistant` (Home Assistant REST entity/service discovery, automation and script CRUD, and native MCP Server at `https://homeassistant.home.stefancyliax.de/api/mcp` with a shared app-level Long-Lived Access Token; source tracked in `agent-tools-stack/executor-apps/home-assistant/`), `grimmory` (read-only book search and EPUB chapter reading over Grimmory's OPDS catalog at `https://grimmory.home.stefancyliax.de/api/v1/opds` with a shared app-level OPDS user, separate from the Authelia login; source tracked in `agent-tools-stack/executor-apps/grimmory/`), and `homelab-canary` (Proxmox API lifecycle, snapshot rollback, and health verification for `canary-node` VMID `104` on `vault`; source tracked in `agent-tools-stack/executor-apps/homelab-canary/`) |
| Agent Browser ([LinuxServer Chromium](https://docs.linuxserver.io/images/docker-chromium/) + [Playwright MCP](https://github.com/microsoft/playwright-mcp)) | Docker Compose (`agent-tools-stack`), `chromium` + `playwright-mcp`. Shared headed Chromium with persistent profile (`chromium_config`), reached by the agents solely through Executor's `agent-browser` app (no CDP/MCP ports exposed on the LAN). See [Agent Browser](#agent-browser) |
| pilot | To be defined |

**Garage** is a single node without redundancy and without backup (dev data). The service, its disk and its RPC secret are declared in `modules/garage.nix`; layout, buckets and keys live in Garage's own metadata and are set by hand on the node:

| | |
|---|---|
| S3 API | `https://s3.home.stefancyliax.de` → port 3900, region `garage`, path-style |
| Website endpoint | `https://artifacts.home.stefancyliax.de` → port 3902; the host name selects the bucket (`artifacts`) |
| Bucket | `artifacts`, website access on. A file uploaded as `demo/index.html` is served at `https://artifacts.home.stefancyliax.de/demo/` |
| Keys | One read/write key per machine: `agent-node`, `desktop` |

```bash
sudo garage status                                            # node ID and health
sudo garage layout assign -z dc1 -c 230G <node-id>            # once, after the first start
sudo garage layout apply --version 1                          # the number is the layout revision: current + 1
sudo garage bucket create artifacts && sudo garage bucket website --allow artifacts
sudo garage key create <machine> && sudo garage bucket allow --read --write artifacts --key <machine>
sudo garage key info <machine> --show-secret                  # show a key's secret again
```

The `garage` package follows nixpkgs, so minor updates arrive with a `flake.lock` bump. A new major version is a deliberate change of `pkgs.garage_2` in the module and needs the upstream migration notes.

##### Matrix homeserver

A private Synapse for talking to Hermes and Antigravity (`agy`) in threads, with voice messages and media. `server_name` is `matrix.home.stefancyliax.de` (permanent; IDs look like `@stefan:matrix.home.stefancyliax.de`).

| Part | Notes |
|---|---|
| Access | Clients (Element, Element X) over LAN/Tailscale through the Caddy route `matrix.home.stefancyliax.de` → `10.1.23.12:8008`. Hermes and `agy-matrix-bridge` on `agent-node` connect directly to `http://10.1.23.12:8008`, so they keep running while `phil` is down |
| Lockdown | No federation (`federation_domain_whitelist: []`, client listener only), no registration; accounts are created with `register_new_matrix_user`. `user_directory.search_all_users: true` so local bot accounts show up in Element search. Rooms with Hermes and `@agy` stay unencrypted |
| Config | Public part inline in `agent-tools-stack/docker-compose.yml` (the `synapse_homeserver` config, mounted as `/config/homeserver.yaml`); Hawser deploys only the compose file, so stacks on remote nodes can't bind-mount files from the repo. `/data/secrets.yaml` in the `synapse_data` volume holds the `database:` block and `registration_shared_secret`, loaded as a second config file. Postgres password: `SYNAPSE_DB_PASSWORD` in the Dockhand stack env |
| Push | ntfy on `infra-node` is the Matrix push gateway (UnifiedPush): the ntfy app on Android registers `https://ntfy.home.stefancyliax.de/_matrix/push/v1/notify`, and Element hands it to Synapse. `ip_range_whitelist` allows `10.1.23.184`, since Synapse blocks private addresses by default |
| Voice | Hermes and `agy-matrix-bridge` transcribe Element voice messages via Speaches (`http://10.1.23.12:8000/v1`, model `deepdml/faster-whisper-large-v3-turbo-ct2`, no key needed for a private IP). For Hermes, set `stt.provider: openai`, `stt.openai.base_url` and `stt.openai.model` in `~/.hermes/config.yaml` |

One-time setup on `agent-tools-node`, before the first start (the image runs as UID 991):

```bash
# 1. secrets.yaml into the volume. The password must equal SYNAPSE_DB_PASSWORD in Dockhand
#    (no " or \ in it); read -s keeps it out of the history.
read -rsp "SYNAPSE_DB_PASSWORD: " DBPW; echo
REGSECRET=$(tr -dc 'A-Za-z0-9' </dev/urandom | head -c 64)
cat <<EOF | docker run --rm -i -v agent-tools-stack_synapse_data:/data alpine sh -c 'cat > /data/secrets.yaml && chmod 600 /data/secrets.yaml'
database:
  name: psycopg2
  args:
    user: synapse
    password: "$DBPW"
    dbname: synapse
    host: synapse-db
    cp_min: 5
    cp_max: 10
registration_shared_secret: "$REGSECRET"
EOF
# 2. signing key, then (re)start the stack in Dockhand
docker run --rm -v agent-tools-stack_synapse_data:/data --entrypoint generate_signing_key \
  ghcr.io/element-hq/synapse:latest -o /data/matrix.home.stefancyliax.de.signing.key
docker run --rm -v agent-tools-stack_synapse_data:/data alpine chown -R 991:991 /data
# 3. accounts
docker exec -it synapse register_new_matrix_user -c /data/secrets.yaml -u stefan --admin http://localhost:8008
docker exec -it synapse register_new_matrix_user -c /data/secrets.yaml -u hermes --no-admin http://localhost:8008
docker exec -it synapse register_new_matrix_user -c /data/secrets.yaml -u agy --no-admin http://localhost:8008
```

The volume name depends on the Compose project name Dockhand uses; check it with `docker volume ls`. Check push with `https://ntfy.home.stefancyliax.de/_matrix/push/v1/notify`, which should answer `{"unifiedpush":{"gateway":"matrix"}}`.

##### Agent Browser

A shared **headed** Chromium instance for Antigravity (`agy`) and Hermes (once set up), so `agent-node` stays headless while avoiding headless-browser blocks.

| Part | Notes |
|---|---|
| Human UI | Selkies web UI on `10.1.23.12:3010`, exposed behind Caddy + Authelia at `https://browser.home.stefancyliax.de`. Open it to log in once, complete 2FA/verification, or watch an agent live |
| Persistent profile | Stored in the `chromium_config` volume at `/config/chrome-profile` (`--user-data-dir` is required since Chromium 136+, otherwise `--remote-debugging-port` is ignored). Fixed `hostname: chromium` keeps Chromium's `SingletonLock` tied to a stable hostname so container recreates unlock the profile automatically. Cookies and logins persist across restarts |
| CDP & Playwright MCP (internal only) | Chromium's CDP (`127.0.0.1:9222`) and `playwright-mcp` (`:8931`) are **not** published on the LAN. `playwright-mcp` (`mcr.microsoft.com/playwright/mcp`) shares `chromium`'s network namespace, attaches to `http://127.0.0.1:9222` with `--shared-browser-context`, and serves Streamable HTTP only on the internal `agent-tools-stack` Docker network (`http://chromium:8931/mcp`) |
| Agent access (via Executor) | Executor wraps `http://chromium:8931/mcp` as its `agent-browser` app, so Antigravity (`agy`) and Hermes authenticate through Executor (with tool call logging) rather than hitting an unauthenticated browser port on the LAN |

#### ~~Work Tools Node (NixOS VM)~~ — Retired

> [!NOTE]
> `work-tools-node` is retired and deleted. The VM only ran the work Hindsight instance, which we removed.

#### Frigate Node (NixOS VM)

**Status:** ✅ Running on `phil` as a bare VM. 🔲 Planned: the passthrough and Frigate itself, as described below.

Runs [Frigate](https://frigate.video/) as its own Docker Compose stack (`frigate-stack`) via Hawser.

- **iGPU:** Iris Xe passed through for hardware decoding and OpenVINO detection.
- **Storage:** dedicated 512 GB SanDisk Ultra 3D passed through for recordings and the database, so NVR writes don't touch the other VMs' disks. It is already installed in `phil`.
- **Network:** second NIC on the IoT VLAN to reach the cameras, like HAOS.
- **Scope:** 1–2 cameras. Retention is motion/event-based with only a short continuous window, since every 1 Mbit/s of camera bitrate recorded around the clock costs about 11 GB per day.

**Why a dedicated VM instead of `services-node`:** that VM is SeaBIOS, GPU passthrough is better trodden on OVMF, and passthrough problems stay isolated from the other apps.

**Why a VM instead of a CT:** a CT would share the iGPU with the host instead of taking it whole, but nothing else on `phil` needs it. Frigate ships as a Docker image, its docs recommend a VM on Proxmox and do not officially support LXC, and a VM keeps it in the NixOS/Hawser GitOps flow. A CT with `/dev/dri` remains the fallback if passthrough fails. Memory ballooning must be disabled on the VM.

#### Agent Node (NixOS VM)

**Status:** ✅ Running on `vault`, with Antigravity (connected to the shared browser), the Matrix bridge, the GitHub issue worker, the weekly NixOS flake updater, Obsidian Sync and the knowledge base timers. 🔲 Planned: Hermes (not set up yet) and the Obsidian tag watcher. Claude Code will not be used on this node.

Home of the AI agents and the knowledge base; superseded the retired `hermes-node`. Nobody works on the node in a shell. The two agents, Antigravity and Hermes (🔲 not set up yet), run all the time and are reached from the phone or the laptop:

| Agent | Reached through |
|---|---|
| Antigravity (`agy`) | Antigravity Remote Control, Matrix (`agy-matrix-bridge`, room-routed skills/projects with voice/text/image/file support), and GitHub issue-to-PR automation (`agy-github-worker`) |
| Hermes | Its messaging gateway: Matrix, on the private [Synapse](#matrix-homeserver) on `agent-tools-node` (threads, voice messages) |

Both run as the shared user `kay`, so they share repo checkouts and the Obsidian vault. `stefan` stays the admin account. `kay` has no local `sudo` or Docker access, but connects over SSH as `agent` to all NixOS nodes.

| Component | Notes |
|---|---|
| `kay` | Normal user with its own private group (no other members), lingering so its processes run without a login |
| Hermes | 🔲 Not in the NixOS config: installed upstream as `kay` (`scripts/install.sh`, into `/home/kay/.hermes`) and self-managing. The Nix package seals its Python venv, so plugins with their own Python dependencies could not be installed with `hermes plugins install`; the upstream install keeps that and `hermes update` working. Its uv-managed Python runs through nix-ld (`modules/hermes.nix`). The gateway runs as `kay`'s systemd user service (`hermes gateway install`), kept alive by linger. LLM provider: Nous Portal (`hermes auth add nous` once). Matrix login (`MATRIX_HOMESERVER=http://10.1.23.12:8008`, the `hermes` bot's access token, `MATRIX_ALLOWED_USERS`) goes into `~/.hermes/.env` |
| Antigravity (`agy`) | ✅ NixOS installs `pkgs-agents.antigravity-cli` declaratively from `nixpkgs-agents`. NixOS runs `agy-remote-control.service` (`modules/agy-remote-control.nix`) as `kay`, guarded by `~/.gemini/antigravity-cli/antigravity-oauth-token*`. Weekly `Comin` deployments restart it on the new binary. All `agent-node` services point `AGY_BIN` to this Nix store binary. `environment.localBinInPath = true` stays enabled for Hermes and `uv`. |
| Global writing rule (`ASD-STE100`) | ✅ `systemd.tmpfiles.rules` in `nodes/agent-node/configuration.nix` symlinks `nodes/agent-node/agy-rules/asd-ste100.md` to `/home/kay/.gemini/config/rules/asd-ste100.md`. This `always_on` rule applies pragmatic ASD-STE100 rules and a homelab glossary to all `agy` outputs on `agent-node`. English outputs use active voice, 20-word procedural limits, 25-word descriptive limits, one instruction per sentence, and noun clusters of 3 nouns or fewer. German outputs stay in German and use short active sentences, one idea per sentence, and consistent terms. The rule exempts `Knowledgebase Input`, `kb-*` vault jobs, `Kleinanzeigen`, and `Food Tracker`. Repo docs follow `.agents/rules/guide.md`: write new text with these rules, and convert an existing section only when an implementation edits it |
| Matrix bridge (`agy-matrix-bridge`) | ✅ Native NixOS service (`modules/agy-matrix-bridge.nix`, `bridge.py`), running as `kay`. Connects directly to Synapse (`http://10.1.23.12:8008`) as `@agy:matrix.home.stefancyliax.de` (allowlisted to `@stefan:matrix.home.stefancyliax.de` in unencrypted rooms). Routes messages strictly by Matrix Room ID via `rooms` in `modules/agy-matrix-bridge.nix` (generated as `ROUTES_FILE`), with per-room `project`, `workingDir`, `addDirs`, `readOnlyDirs` (kernel-enforced read-only bind-mounts via `bwrap`), `model`, `timeout`, `skill`, `prompt`, and `attachmentPrompt` overrides (default model `gemini-helium-medium`; configured for `Knowledgebase Input` → `capture-to-knowledgebase`, `Ask` → read-only Q&A across `/home/kay/knowledgebase` and `/home/kay/workspace` via `bwrap` with `gemini-helium-medium`, `Kleinanzeigen` → `kleinanzeigen` in `/home/kay/workspace/Kleinanzeigen`, `Homelab` → `homelab-idea-to-issue` in `/home/kay/workspace/homelab` with `gemini-4-neon-high`, read-only on the repo, creating/updating English GitHub issues directly with repo context and an `Entropy` 0–10 score updated on every ticket edit, `Homelab Logs` → `homelab-log-review` in `/home/kay/workspace/homelab` with `gemini-4-neon-medium`, read-only on the repo, querying Loki via Executor's `homelab-logs` tools and managing local mutes/90-day baseline via `homelab-log-baseline`, and `Food Tracker` → `food-logging` with `gemini-helium-medium`: meals, drinks and symptoms go into one Markdown table per month under `70 Food Log/` in the vault, written only by the skill's `food_log.py`, and `Product Deals` (`!k0SHjtydwY1hXPK4Di1F2cHKK6AD1rlIiI-pbhvEHrw`) → `product-deal-finder` in `/home/kay/workspace/homelab` with `gemini-helium-medium` and `timeout = "10m"`, read-only on the repo via `bwrap`. It searches the cheapest current offer immediately on product intake, records the initial offer and baseline price via the `product-deal-finder` CLI under `/home/kay/.local/state/product-deal-finder/`, stores lookup-only posts as `paused`, and activates twice-daily checks on demand when the user requests a price limit or `"billiger"`). Messages in unconfigured rooms are ignored; on invite to a new room, `@agy` joins and posts the room's internal ID once so it can be added to the config. The bridge exports `MATRIX_ROOM_ID`, `MATRIX_THREAD_ROOT`, and `MATRIX_EVENT_ID` to `agy` subprocesses so skills can bind state to the active Matrix thread. Transcribes voice messages via Speaches (`http://10.1.23.12:8000/v1`), downloads images and files to `/home/kay/.local/state/agy-matrix-bridge/media` (passed via `--add-dir` and pruned after 24 h), and dispatches sequentially to `agy -p --output-format json`. Thread and direct replies resume the corresponding `agy` session via `--conversation <id>` (including scheduled reports seeded via `external_threads/`). Markdown output across all `@agy` Matrix senders (`agy-matrix-bridge`, `homelab-log-review`, `product-deal-finder`, `agy-github-worker`, `nixos-flake-updater`) is converted into strict Matrix-spec `org.matrix.custom.html` by the shared `modules/lib/matrix_format.py` (`modules/lib/matrix-format.nix`, using `markdown-it-py` + `nh3`), keeping readable Markdown in plain-text `body`, preserving voice-transcript blockquotes, avoiding spurious `.md` auto-linking, and rewriting `/home/kay/knowledgebase/...` file paths (outside fenced code blocks and inline commands) into clickable HTTPS links targeting the Caddy Obsidian URI opener (`https://obsidian.home.stefancyliax.de/open?vault=Knowledgebase&file=...`, static page in `infra-stack/caddy/obsidian/index.html`) so Matrix/Element clients on macOS and Android can open synced notes and attachments directly in Obsidian. Token from Agenix (`secrets/agy-matrix-token.age`); service stays skipped via `ConditionPathExists` until the secret is created; failures alert `ntfy` (`homelab-alerts`) |
| GitHub issue worker (`agy-github-worker`) | ✅ Native NixOS service (`modules/agy-github-worker.nix`, `worker.py`) running as `kay`. `ConditionPathExists` guards the service on `/home/kay/.config/gh/hosts.yml`, `/home/kay/workspace/homelab/.git`, and `/run/agenix/agy-matrix-token`. The worker polls `stefancyliax/homelab` through the GitHub REST API with ETag caching and no public ingress. It accepts triggers only from `stefancyliax` and uses native GitHub issue states (`Draft`, `Backlog`, `Todo`, `In progress`, `In review`, `Done`). `worker.py` orchestrates three modular role skills under `.agents/skills/` (also reusable on `dev-node`) plus deterministic checks: **1. Spec (`homelab-spec`, `gemini-4-neon-high`, `bwrap` read-only, `bot-stefancyliax`)** clarifies requirements, updates the issue body, and scores `Entropy` (`0–10`) on unassigned `@bot-stefancyliax` mentions and assigned issues; open questions stay in GitHub comments (never Matrix). **2. Implementation (`homelab-implement`, `gemini-4-neon-high`, isolated worktree, `bot-stefancyliax`)** runs automatically once `Entropy` reaches `0/10`, updates `docs/` and `README.md`, commits, pushes, and opens a PR (`Closes #<n>`). PR ownership follows the assignee: Ready-for-Review bot PRs are assigned to `bot-stefancyliax` (and stay assigned after `APPROVE`), while Draft PRs needing manual pre-merge repo additions (such as `Agenix` secrets, SSH keys, or `.github/workflows/*` edits) are assigned to `stefancyliax` with a missing-items comment and Matrix handoff notice (`STATUS: PR_NEEDS_USER_ACTION`). Assigning `bot-stefancyliax` to any open PR triggers Implementation immediately. Every PR or inline review comment from `stefancyliax` on a PR assigned to `bot-stefancyliax` triggers Implementation without `@mention`; other PRs require `@bot-stefancyliax`. **3. Deterministic checks (`worker.py`)** run `./NixOS/check-nodes.sh`, `pytest`, `python3 -m py_compile`, and `bash -n`, feeding failures back to Implementation within `MAX_FIX_LOOPS` (`3`); live `canary-node` tests stay in `nixos-flake-updater`. **4. Review & Risk (`homelab-review-risk`, `claude-opus-5-5-high` with `gemini-4-neon-xhigh` quota fallback, fresh `bwrap` read-only context)** polls `pr.head.sha` (`last_reviewed_sha` in `state.json`) and audits every new commit on open PRs. It signs local JWTs from the guarded `Agenix` key (`secrets/gh-app-reviewer.age`) to mint 1-hour installation tokens for `homelab-reviewer[bot]`, submits native PR reviews (`APPROVE`, `REQUEST_CHANGES`, `COMMENT`), and emits a `Review & Risk` Check Run with an independent `Risk` score (`0–10`). On PRs assigned to `bot-stefancyliax`, `REQUEST_CHANGES` runs up to `3` automatic fix loops before escalating and reassigning to `@stefancyliax`. Opened, updated, handoff, or escalated PRs and worker errors post to the `Homelab` Matrix room via `@agy`. The worker also provisions the yellow `needs-manual-steps` (`#fbca04`) label if missing. It deterministically syncs `needs-manual-steps` across all open PRs from `stefancyliax` and `bot-stefancyliax`. It adds the label when `## Manual Steps` or `## Operational Notes / Manual Steps` lists substantive steps or pending reboots. It removes the label when a later edit clears those sections. The worker removes finished worktrees and local branches after PRs or issues close. Independent of the `Pilot` evaluation on `agent-tools-node` |
| Weekly NixOS flake updater (`nixos-flake-updater`) | ✅ Native NixOS service and timer (`modules/nixos-flake-updater.nix`, `updater.py`) running as `kay` every Sunday at 08:00 `Europe/Berlin`. The updater bumps `NixOS/flake.lock` in a detached worktree, runs `./NixOS/check-nodes.sh` and per-node `nix eval` diffs, and opens or updates a PR on `chore/flake-update`. After `nixos-check.yml` (`check`) passes on `runner-node`, it runs live canary tests on `canary-node` (`10.1.23.208`, VMID `104`) through `Executor`'s `homelab-canary` and `homelab-logs` apps. On canary failure, `agy` inspects `canary-node` logs in `Loki` via `homelab-logs` and attempts up to `2` NixOS config/module fixes or single-package hold-backs while keeping all existing `NixOS/flake.lock` inputs at their updated revisions. In cleanup, `updater.py` deletes `testing-canary-node`, updates the PR with the canary outcome and final `Risk` score, and posts one German summary to the `Homelab` Matrix room via `@agy`. |
| Repos & workspaces | Checked out under `/home/kay/workspace` (`Kleinanzeigen`, ✅ `homelab`); shared by `agy` and Hermes. A `workspace-repo-sync` timer fetches `origin` every 15 min and fast-forwards all clean Git repositories under `/home/kay/workspace/*` on their default branch (`origin/HEAD`, falling back to `main`/`master`). Dedicated GitHub machine-user bot account `bot-stefancyliax` (Write collaborator on the private `stefancyliax/homelab` repo) with a Classic PAT (`repo` scope, no `workflow` scope; scoped to `homelab` via the bot's collaborator membership, since Fine-Grained PATs cannot target another personal user's repo) deployed via Agenix (`secrets/kay-gh-hosts.age` → `/home/kay/.config/gh/hosts.yml`, top-level `oauth_token` format for `gh` CLI), paired with a GitHub `main` ruleset (PR required, no force-push, `check` status check; `Repository admin` bypass `Always`) |
| Obsidian vault | Kept current via Obsidian Sync with the official headless client (replaced the Syncthing copy on the retired `hermes-node`). `obsidian-headless` (`ob` CLI) from `nixpkgs-agents`; the `obsidian-sync` service runs `ob sync --continuous` as `kay` on `/home/kay/knowledgebase` (vault "Knowledgebase", both ways, no app settings, `--file-types image,audio,video,pdf,unsupported` so `_Meta/Scripts/*.py` and other non-media attachments sync too). Because Obsidian Sync ignores dotfolders, vault skills live in `_Meta/Skills/` and `systemd.tmpfiles.rules` symlinks `/home/kay/knowledgebase/.agents/skills` → `../_Meta/Skills` |
| Obsidian tag watcher (`kb-tag-watcher`) | 🔲 Planned: native NixOS service (`modules/kb-tag-watcher.nix`), running as `kay` after `obsidian-sync.service`. Watches `/home/kay/knowledgebase` via `inotify` for `#agy` triggers synced from any device (laptop, phone, tablet) and dispatches sequentially to `agy --project Knowledgebase -p` (same pattern as `agy-matrix-bridge`). Uses a debounce window, local state tracking in `/home/kay/.local/state/` (writing back to the note only once on completion to avoid Obsidian Sync edit conflicts), loop protection, and path/code-fence exclusions (`.obsidian/`, `.agents/`, `_Meta/Templates/`, `_Meta/Skills/`, `attachments/`). Logs to `journald` → Loki and alerts `ntfy` (`homelab-alerts`) on failure. Trigger syntax, result format, debounce duration, completion notifications, and model-override tags are tracked as open design points in the [README](../README.md) |
| Browser | ✅ Shared headed Chromium on [`agent-tools-node`](#agent-browser), reached by the agents (Hermes once it is set up) through Executor's `agent-browser` app (no unauthenticated CDP/MCP ports on the LAN), with human takeover at `https://browser.home.stefancyliax.de` |
| Automatic maintenance flows | `agent-node` runs scheduled maintenance jobs as `kay`. `kb-create-daily-note` runs daily at 00:01 (`Persistent = true`) via `nodes/agent-node/kb_create_daily_note.py`. It writes `50 Daily Notes/YYYY-MM-DD.md` with the minimal header and skips silently if the file exists. `kb-triage-daily-notes` runs daily at 02:00 via `agy -p` (`gemini-helium-medium`, `--project Knowledgebase`). It triages yesterday's note plus unprocessed items in recent daily notes, creates unenriched `00 Inbox/` stubs with `enriched: false`, and runs `_Meta/Scripts/sanitize_inbox.py`. The wrapper `nodes/agent-node/kb_triage_guard.py` resets premature `enriched: true` on new `00 Inbox/` notes and logs a warning. `kb-enrich-my-inbox` runs daily at 03:00 via `agy -p` (`gemini-helium-medium`). It runs `inbox-enricher`, `product-enricher`, and `_Meta/Scripts/download_image.py`, and sets `cover` on unenriched `00 Inbox/` items. `kb-git-backup` runs daily at 04:00 and mirrors `/home/kay/knowledgebase` into `/home/kay/.local/state/kb-git-backup/repo` (excluding `.obsidian/`, `.gitignore`, and `.agents/`). It pushes `backup YYYY-MM-DD` to `stefancyliax/knowledgebase` using the deploy key in `secrets/kb-backup-deploy-key.age`. `kb-vault-health-check` runs every Sunday at 06:00 via `agy -p` (`gemini-helium-medium`, `--project Knowledgebase`). `homelab-log-review` runs daily at 07:00 via `modules/homelab-log-review.nix` and `.agents/skills/homelab-log-review/` (`gemini-4-neon-medium`, read-only in `/home/kay/workspace/homelab`). It queries `Loki` through `Executor`'s `homelab-logs` app with 7-day novelty detection and manages a 90-day baseline via `homelab-log-baseline` in `/home/kay/.local/state/homelab-log-review`. It posts an English report or heartbeat to `Homelab Logs` and hands thread replies off to `agy-matrix-bridge`. `product-deal-finder` runs daily at 07:00 and 17:00 (`Europe/Berlin`) via `modules/product-deal-finder.nix` and `.agents/skills/product-deal-finder/`. During intake in `Product Deals`, `agy` searches German and European sources immediately, records the cheapest offer in `/home/kay/.local/state/product-deal-finder/offers.json`, anchors `baseline_price_eur`, and stores items without a price target as `paused`. Scheduled checks scan only `active` items sequentially with `agy -p` (`gemini-helium-medium`, read-only on `/home/kay/workspace/homelab` via `bwrap`), using `Agent Browser` through `Executor` when needed and skipping CAPTCHA-gated sites. `runner.py` evaluates prices excluding shipping against fixed limits, strict below-baseline `"billiger"` targets (lowering `baseline_price_eur` as cheaper offers arrive), explicit discount percentages, or `>= 5%` drops below market price when no baseline exists. It deduplicates against `offers.json`, posts matches as `m.thread` replies in each product's original thread in `Product Deals`, and stays silent when no deals match. `nixos-flake-updater` runs every Sunday at 08:00 via `modules/nixos-flake-updater.nix` and `.agents/skills/homelab-flake-update/`. It updates `NixOS/flake.lock` and opens a `chore/flake-update` PR with breaking-change notes and a `1–10` `Risk` score. `Grafana Alloy` ships logs from `journald` to `Loki`, and failed jobs send alerts to `ntfy` (`homelab-alerts`). Hermes also runs its own cron |
| Artifact publishing | ✅ Garage write key from Agenix, linked as `/home/kay/.aws/credentials` (profile `garage`); the agents upload with the `publish-s3` skill. Other AWS profiles on this node have to go into the same secret |
| Node SSH access | ✅ `NixOS/modules/node-ssh-access.nix` gives `kay` direct SSH access to all 11 NixOS nodes as `agent` (excluding `phil` and `vault`). `Agenix` decrypts `secrets/agent-node-ssh-key.age` to `/run/agenix/agent-node-ssh-key` (`0400`, `kay:kay`). Target nodes pin the key to `from="10.1.23.34"` without agent or X11 forwarding and grant `agent` passwordless `sudo` and `docker`. `/etc/ssh/ssh_known_hosts` pins all 11 host keys and `/etc/ssh/ssh_config` provides node host aliases. See [deployment.md](deployment.md#ssh-access-from-agent-node-and-dev-node) |

#### Dev Node (`dev-node`, NixOS VM)

**Status:** ✅ Running on `vault` (`6` vCPUs, `12 GB` RAM, static IP `10.1.23.111`) with `Comin`, `agy`, and `code-server`. 🔲 Pending: first `agy` login and `Executor` connection.

`dev-node` hosts a personal always-on development workspace for `stefan`. It stays separate from `agent-node` so `stefan` can run mobile sessions and commit personally. `Comin` manages the node declaratively, without `Hawser`.

| Component | Notes |
|---|---|
| User & workspace | Runs as `stefan` with `linger = true` and default workspace `/home/stefan/workspace`. `NixOS/modules/hermes.nix` provides `nix-ld` and the development toolchain. |
| GitHub auth | `Agenix` deploys `stefan`'s personal GitHub PAT (`secrets/dev-gh-hosts.age`) to `/home/stefan/.config/gh/hosts.yml`. A `builtins.pathExists` guard keeps evaluation green before encryption. |
| Antigravity (`agy`) | NixOS installs `pkgs-agents.antigravity-cli` from `nixpkgs-agents` and enables `agy-remote-control.service` (`modules/agy-remote-control.nix`) as `stefan`. A `ConditionPathExists` guard skips the service until `stefan` signs in with `agy`. Connect `Executor` (`https://executor.home.stefancyliax.de/org/<org>/mcp`). `environment.localBinInPath = true` stays enabled for `uv` and user tools. |
| Browser VS Code (`code-server`) | Declarative NixOS `services.code-server` on port `4444` opens `/home/stefan/workspace` with `auth = "none"`. NixOS bundles `eamodio.gitlens`, `mhutchie.git-graph`, and `jackiotyu.git-worktree-manager` (fetched from Open VSX). |
| Ingress, SSO & firewall | `Caddy` on `infra-node` proxies `code.home.stefancyliax.de` to `10.1.23.111:4444` behind `Authelia` `forward_auth`. `Authelia` enforces `two_factor` for `group:admins` on `code.home.stefancyliax.de`. The `dev-node` firewall accepts port `4444` only from `10.1.23.184`. |
| Monitoring & logs | `VictoriaMetrics` scrapes `comin`, `node_exporter`, `docker_daemon`, and `cadvisor` on `10.1.23.111`. `Grafana Alloy` ships logs from `journald` and Docker to `Loki`. |
| Node SSH access | `NixOS/modules/node-ssh-access.nix` gives `stefan` direct SSH access to all 11 NixOS nodes as `stefan` (excluding `phil` and `vault`). `Agenix` decrypts `secrets/dev-node-ssh-key.age` to `/run/agenix/dev-node-ssh-key` (`0400`, `stefan:users`). Target nodes pin the key to `from="10.1.23.111"` without agent or X11 forwarding. `/etc/ssh/ssh_known_hosts` pins all 11 host keys and `/etc/ssh/ssh_config` provides node host aliases. See [deployment.md](deployment.md#ssh-access-from-agent-node-and-dev-node). |

#### Canary Node (`canary-node`, NixOS VM)

**Status:** 🚧 Configured on `vault` (VMID `104`, `10.1.23.208`, `4` vCPUs, `4 GB` RAM, `30 GB` thin disk on `local-lvm`). The VM stays powered off between weekly flake update runs.

`canary-node` tests weekly `NixOS/flake.lock` updates before merge without touching production data. `Comin` polls every `15` seconds and overrides `branches.testing` (`testing-canary-node`) to use `operation = "switch"`. This updates `systemd-boot` entries so reboot tests validate new kernels and post-reboot `/run/agenix` mounts. A declarative systemd timer (`canary-auto-shutdown.timer`) powers the VM off `45` minutes after boot if automation stalls.

| Workload | Purpose |
|---|---|
| Base OS (`NixOS/common.nix`) | Tests kernel, `systemd`, `glibc`, `systemd-boot`, `OpenSSH`, `Comin`, `Agenix`, `node_exporter`, `Docker`, `cAdvisor`, and `Grafana Alloy` → `Loki`. |
| `canary-probe` OCI container | Bind-mounts `/run/agenix/canary-secret` into `busybox:1.37` and checks real container naming in `cAdvisor` (`:9280/metrics`). |
| Local `Garage` (`pkgs.garage_2`) | Runs single-node `Garage` with LMDB metadata on the VM disk and a dummy `Agenix` RPC secret. |
| `Samba` + `Avahi` | Serves a loopback-only `canary-test` share with the `catia fruit streams_xattr` VFS stack from `NixOS/modules/nas-shares.nix`. |
| `canary-health` (`:18081/health`) | Exposes read-only JSON checks for `Executor`'s `homelab-canary` app without SSH access. |

`canary-node` omits `NixOS/modules/hermes.nix` and `Tailscale`. It stays out of `infra-stack/victoriametrics/scrape.yml` so powered-off periods never trigger down alerts. `Grafana Alloy` still ships test-run logs to `Loki`, and `homelab-log-review` treats `canary-node` as optionally offline. Generic VM tests cannot validate the `gpu-worker` Nvidia driver, CUDA `llama-cpp` builds, Intel iGPU passthrough, USB scanner passthrough, or bare-metal `nuc` hardware.

#### Proxmox Datacenter Manager (VM)

**Status:** ✅ Running, VM on `phil`, reachable at `https://proxmox.home.stefancyliax.de`.

Single pane of glass over `phil` and `vault` without clustering them. See [proxmox-setup.md](proxmox-setup.md#multi-host-management).

#### HAOS (VM)

Dedicated Home Assistant Operating System instance for smart home control. Attached to the IoT VLAN. See [home-assistant.md](home-assistant.md).

#### ~~Hermes Node (NixOS VM)~~ — Retired

> [!NOTE]
> `hermes-node` has been retired and deleted. Its role is superseded by [`agent-node`](#agent-node-nixos-vm) on `vault` (using Obsidian Sync instead of Syncthing).

#### ~~Ollama Node (NixOS VM)~~ — Deprecated

> [!WARNING]
> The Ollama Node has been deprecated. It proved too slow for practical LLM inference. All OCR and tagging tasks have been migrated to the GPU Worker's llama-swap backend.

#### GPU Worker AI Backend

The GPU Worker runs [llama-swap](https://github.com/mostlygeek/llama-swap) as a native NixOS service with CUDA-accelerated `llama-cpp`. It provides an OpenAI-compatible API on port 8080 and manages model hot-swapping on demand. See [gpu-worker.md](gpu-worker.md) for the full configuration.

| Service | Type | Status |
|---|---|---|
| [llama-swap](https://github.com/mostlygeek/llama-swap) | Native NixOS service | ✅ Functional |

## Deployment Strategy

The environment follows a strict **GitOps** philosophy where this repository is the single source of truth:

- **OS Level:** All NixOS configurations are pulled declaratively by nodes running the Comin GitOps agent on boot and periodically from the `main` branch.
- **Application Level:** Docker Compose files are deployed via Dockhand/Hawser, triggered by GitHub Actions webhooks.

See [deployment.md](deployment.md) for the full workflow.
