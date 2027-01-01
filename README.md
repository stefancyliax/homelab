# Homelab

A fully open-source, GitOps-managed homelab — built as a learning project to explore NixOS, DevOps, and infrastructure-as-code.

## Why

This project exists to learn by doing. The goal is to build a full-featured homelab where **everything is defined in this repository** — from the operating system and its services down to the container deployments and monitoring dashboards. It's an ongoing experiment with NixOS, GitOps workflows, and modern DevOps tooling.

The repo is fully open source and designed to contain no secrets or attack surfaces. All sensitive credentials are encrypted at rest using [Agenix](https://github.com/ryantm/agenix) and decrypted only at deployment time by the target machines.

## Why this architecture?

This architecture is weird. I know. A pure NixOS architecture would have been cleaner and better documents in this repo. But I wanted to look at Proxmox for a long time and also not get rusty in the career-relevant skills like Docker. 
Reasoning for this architecture is that 
Overall I wanted to rework my homelab from years ago and learn about new tools and play around with local hosted AI. 

## Architecture

The homelab runs on two standalone Proxmox hosts, `phil` and `vault`, with multiple isolated VMs, plus a physical GPU workstation.

For full hardware specs, networking, and service placement details, see [docs/architecture.md](docs/architecture.md).

## Features & Status

| Feature | Status | Details |
|---|---|---|
| NixOS Provisioning (Comin) | ✅ Done | [deployment.md](docs/deployment.md) |
| Secrets Management (Agenix) | ✅ Done | [deployment.md](docs/deployment.md) |
| GitOps App Deployment (Dockhand/Hawser) | ✅ Done | [deployment.md](docs/deployment.md) |
| GitHub Actions CI/CD | ✅ Done | [deployment.md](docs/deployment.md) |
| Dashboard (Homepage) | ✅ Done | [architecture.md](docs/architecture.md) |
| Cloud Backups (ZeroByte) | ✅ Done | [backup.md](docs/backup.md) |
| ~~Local Backups (PBS)~~ | ❌ Dropped | [backup.md](docs/backup.md#local-backups) |
| Monitoring (VictoriaMetrics/Grafana/Loki) | ✅ Done | [monitoring.md](docs/monitoring.md) |
| GPU Worker / AI Stack (llama-swap) | ✅ Done | [gpu-worker.md](docs/gpu-worker.md) |
| ~~Hermes Node (Remote AI Agent)~~ | ❌ Retired | Superseded by `agent-node` ([architecture.md](docs/architecture.md#agent-node-nixos-vm)) |
| ~~Ollama Node (LLM Inference)~~ | ❌ Deprecated | GPU Worker handles all inference |
| Services (Paperless, Grimmory, etc.) | 🚧 Ongoing | [services.md](docs/services.md) |
| Home Assistant | ✅ Done | [home-assistant.md](docs/home-assistant.md) |
| NAS & Media on `vault` | 🚧 Ongoing | [architecture.md](docs/architecture.md#workload-placement) |
| Ingress & SSL (Caddy + Porkbun DNS) | ✅ Done | [deployment.md](docs/deployment.md) |
| Single Sign-On (Authelia OIDC & Proxy) | ✅ Done | [deployment.md](docs/deployment.md) |
| Scanner Service (HP ScanJet Pro 2600 f1) | ✅ Done | [scanner/README.md](storage-stack/scanner/README.md) |

## To-Do

### Research & Decisions

- [ ] **Docker Rootless Mode:** Research whether configuring Docker natively in rootless mode via NixOS is necessary for security, and how it impacts volume/bind-mount permissions.
- [x] **Paperless-AI Integration:** ~~Researched and deployed~~. Commented out — insufficient benefit to justify running it alongside Paperless-GPT.
- [x] **GPU Worker Desktop Environment:** Decided against a desktop environment. The GPU Worker is a dedicated AI worker only.
- [x] **Wake-on-LAN Integration:** WOL enabled via NetworkManager profile on the gpu-worker (`enp7s0`). Magic packets sent from Home Assistant or the `infra-node` via `wakeonlan`.
- [ ] **Volume Layout Design:** Define the logic for where and how Docker containers bind-mount persistent config and data within the NixOS VMs, tied to the backup strategy.
- [x] **ZeroByte Configuration:** Backup targets, schedules, and retention policies configured and functional.
- [x] **Ingress & SSL:** Caddy deployed with automatic wildcard TLS via Porkbun DNS-01 ACME challenge. All services accessible via `*.home.stefancyliax.de`.
- [x] **NAS OS Choice:** Decided on a managed NixOS VM (`storage-node`) on `vault`, without parity — with 6 TB + 2 TB + 1 TB disks Unraid's parity array would leave only 3 TB usable. See [architecture.md](docs/architecture.md#storage-node-nixos-vm).
- [x] **Single Sign-On (SSO):** Authelia deployed as OIDC provider on the `infra-stack`. See [deployment.md](docs/deployment.md#single-sign-on-sso) for onboarding procedures.
- [x] **Cloud Storage Choice:** Decided to keep NextExplorer for file storage. Nextcloud and Seafile will not be deployed.
- [x] **Notifications:** Decided on self-hosted [ntfy](https://ntfy.sh/). Gotify lacks UnifiedPush and requires WebSocket clients; HA notifications are not cluster-aware. ntfy is deployed in the `infra-stack`. See [monitoring.md](docs/monitoring.md).
- [x] **Dozzle:** Evaluated and dropped — too little functionality to justify deployment.
- [x] **Nemoclaw:** Decided against it; Hermes is the agent.
- [x] **GLM-OCR on `vault`:** ~~Benchmark GLM-OCR on `vault`'s CPU (llama.cpp, quantized GGUF, a few real scans) to see whether it can serve as an always-on OCR backend for Paperless-GPT when the `gpu-worker` is off.~~ Dropped.
- [x] **Hindsight (agent memory):** ~~Self-hosted memory for the agents, with its models on `vault`'s CPU.~~ Removed. Gemma 4 E2B kept `vault` busy for 6.6 hours per day (77 W instead of 29 W). Live session briefings needed `gpu-worker` (usually off) or a paid API. Repo documentation, agent skills, and the `Knowledgebase` vault hold this knowledge instead.
- [x] **GLM-OCR VM Migration:** Ollama node deprecated — too slow for inference. GPU Worker now handles all OCR and tagging tasks via llama-swap.
### Implementation

- [x] **GitHub Runner:** `runner-node` runs on `vault`, declared in the flake (`modules/github-runner.nix`) and managed via Comin; runner package bumps are proposed alongside weekly flake updates by `nixos-flake-updater` on `agent-node` (retiring `update-runner.yml`). The legacy VM on `phil` is retired. See [deployment.md](docs/deployment.md#cicd-pipeline).
- [x] **Home Assistant Migration:** Configuration and data migrated from the legacy instance to the HAOS VM.
- [x] **Storage Configuration:** 512 GB SSD is formatted with ext4 and mounted at `/mnt/data` on the `services-node` for application data and media.
- [x] **GPU Worker Setup:** Provisioned with NixOS, Nvidia drivers, CUDA, and llama-swap. Functional as a dedicated AI worker. See [gpu-worker.md](docs/gpu-worker.md).
- [x] **GPU Top:** `nvtop` deployed on the `gpu-worker` node.
- [x] **Paperless-GPT OCR:** ~~Replace OCR provider for `paperless-gpt` with `docling-serve`.~~ Dropped — GLM-OCR on the `gpu-worker` covers OCR.
- [x] **Paperless-GPT Native Parsing:** ~~Set up a secondary instance of `paperless-gpt` using `docling` as the backend for non-scanned/digital native documents (e.g., received via email).~~ Dropped — Paperless-ngx already extracts the text layer of digital documents itself.
- [x] **Paperless Email Ingress:** Email fetching, accounts, and routing rules configured and functional in Paperless-ngx.
- [x] **LLM Backend Migration (gpu-worker):** Migrated the `gpu-worker` from `ollama` to `llama-swap` as a native NixOS service with CUDA-accelerated `llama-cpp`. Initial model: Qwen3-VL-8B-Instruct (Q4_K_M). See [gpu-worker.md](docs/gpu-worker.md).
- [ ] **Replace Qwen3.6 with Qwen4:** Replace `Qwen3.6-35B-A3B` (`qwen3.6-35b`) on the `gpu-worker` (`NixOS/modules/llama-swap.nix` and [gpu-worker.md](docs/gpu-worker.md)) with Qwen4 (supersedes tuning Qwen3.6 GPU offload).
- [x] **LLM Backend Migration (ollama-node):** Deprecated. The `ollama-node` proved too slow for inference. All LLM tasks now handled by the `gpu-worker` via llama-swap.
- [x] **Vision LLM Tuning:** Vision LLM parameters tuned and finalized.
- [ ] **ComfyUI Deployment:** Deploy [ComfyUI](https://github.com/comfyanonymous/ComfyUI) on the `gpu-worker` for GPU-accelerated image generation workflows.
- [x] **Cloud Backups:** Configure ZeroByte with Rclone for encrypted backups to Google Drive.
- [x] **Local Backups:** Decided against Proxmox Backup Server. VMs are rebuilt from the repo; data is covered by ZeroByte and the NAS copies. See [backup.md](docs/backup.md#local-backups).
- [ ] **Pi-hole Deployment:** Deploy [Pi-hole](https://pi-hole.net/) to the `infra-stack`. See [services.md](docs/services.md).
- [x] **Tududi Deployment:** Docker Compose definition drafted in `services-stack` (later dropped and removed).
- [ ] **BamBuddy Deployment:** Write the Docker Compose definitions to deploy the [BamBuddy](https://bambuddy.cool/index.html) service to the `storage-stack` on `storage-node`.
- [ ] **Pilot Deployment:** Deploy [Pilot](https://pilot.quantflow.studio/) (`ghcr.io/qf-studio/pilot`, gateway on `:9090`) to the `agent-tools-stack` on `agent-tools-node` as an autonomous ticket-to-PR agent. Spike outcome: GitHub issue polling (label `pilot`, no public ingress needed), Claude Pro subscription via `CLAUDE_CODE_OAUTH_TOKEN` from `claude setup-token`, state and repo checkouts bind-mounted on the VM, Caddy route behind Authelia, `/metrics` scraped by VictoriaMetrics. Open points: Pilot's intent classifier and epic decomposition expect an `ANTHROPIC_API_KEY`; there is no Gemini backend (only via `opencode` with a Gemini API key); target repo still to be chosen.
- [ ] **Executor Deployment:** Self-host [Executor](https://executor.sh/) ([repo](https://github.com/UsefulSoftwareCo/executor), MIT) on `agent-tools-node` as an MCP gateway: connect the accounts and tools once (GitHub, Gmail, Calendar, Notion, local services) and give Antigravity and Hermes on `agent-node` one MCP endpoint instead of per-agent integrations. Runs no model itself. ✅ Running in the `agent-tools-stack` (`ghcr.io/usefulsoftwareco/executor-selfhost`, pinned beta, private network access on), see [architecture.md](docs/architecture.md). ✅ SSO through Authelia (admins only), with the session secret and encryption key in the Dockhand env instead of the volume. Open points: one organization per agent group, restrict `kay` on `agent-node` to Executor and the few services it uses directly, an artifacts app with pre-signed uploads for the publish-s3 skill.
    - [x] **Home Assistant app (`home-assistant`):** Deployed in `Executor` (`agent-tools-stack/executor-apps/home-assistant/`). Wraps `https://homeassistant.home.stefancyliax.de/api/mcp` under `assist.*`, adds read-only REST queries (`searchEntities`, `getEntity`, `listServices`, `getAutomation`, `getScript`), and adds approval-gated automation/script mutations (`saveAutomation`, `deleteAutomation`, `saveScript`, `deleteScript`) over one shared Long-Lived Access Token. Redeploy the updated app in `Executor` to expose the new REST tools.
    - [x] **Grimmory app (`grimmory`):** Deployed and verified in Executor (`agent-tools-stack/executor-apps/grimmory/`): read-only book search over Grimmory's OPDS catalog and chapter reading for EPUBs (no PDFs), with a shared app-level OPDS user, 7 tools live. Used by Antigravity on `agent-node`.
    - [ ] **Homelab Canary app (`homelab-canary`):** Source and shipped skill added under `agent-tools-stack/executor-apps/homelab-canary/` for Proxmox VMID `104` lifecycle, snapshot rollback, and `canary-node` health checks. Deploy in `Executor` and link the `/vms/104` Proxmox API token.
- [ ] **Shared Agent Browser:** Run headed Chromium (`lscr.io/linuxserver/chromium`, Selkies UI + persistent profile) alongside `mcr.microsoft.com/playwright/mcp` (internal Docker network only, no LAN CDP/MCP ports) in `agent-tools-stack` on `agent-tools-node`, exposed to the agents solely through Executor's `agent-browser` app so `agent-node` stays headless while avoiding headless-browser blocks and unauthenticated LAN browser access. See [architecture.md](docs/architecture.md#agent-browser).
    - [x] In the repo: `chromium` and `playwright-mcp` in `agent-tools-stack/docker-compose.yml` (internal-only CDP/MCP), Caddy route (`browser.home.stefancyliax.de` behind Authelia), Homepage tile.
    - [x] In Executor: deployed and verified as the `agent-browser` app (`mcpRouter` → `http://chromium:8931/mcp`, 25 Playwright tools).
    - [x] Verified after lockdown: `:9222` and `:8931` are closed on `10.1.23.12`, `agent-browser` works via Executor, and `https://browser.home.stefancyliax.de` loads the Selkies UI behind Authelia.
    - [x] Antigravity on `agent-node` (as `kay`) uses the browser through Executor.
    - [ ] Connect Hermes to Executor once it is set up on `agent-node`.
- [x] **ntfy Service Integrations:** Connect services to the self-hosted ntfy instance:
    - [x] ZeroByte backup notifications (configured via ZeroByte UI).
    - [x] Comin deployment notifications via `postDeploymentCommand` in `modules/comin.nix`.
    - [x] Dockhand deployment notifications (configured via Dockhand UI).
    - [x] Proxmox hypervisor events (configured via Proxmox webhook target).
    - [x] GitHub Actions CI failure notifications (`nixos-check.yml`).
- [x] **Dashboard APIs:** ~~Connect Homepage widgets to live data sources.~~ Decided against API widgets; Homepage stays a static link dashboard.
- [ ] **`vault` DMI ASPM:** The CPU package on `vault` idles at 2.3 W but never gets past package C3 (limit is C10, PCIe L1 is on everywhere, SATA, USB, chipset LTR and the iGPU driver are ruled out). Next time in the BIOS, check the DMI entries under Advanced → Platform Misc Configuration (DMI Link ASPM Control, DMI ASPM, DMI Gen3 ASPM) and set them to enabled / L1. Verify with `powertop` (Idle stats): the Pkg column should show time in C6 or deeper. Worth about 2 W at most.
- [x] **Grafana Dashboards:** Declarative Grafana dashboards provisioned under `infra-stack/grafana/provisioning/dashboards/`, covering both Proxmox hosts (`phil`, `vault`), all NixOS nodes, per-container Docker metrics, NixOS fleet versions, commute time, and centralized Loki logs. See [monitoring.md](docs/monitoring.md).
- [x] **Per-container Docker metrics:** Enabled `services.cadvisor` on port `9280` (`--docker_only=true`, `--store_container_labels=false`) in `NixOS/common.nix`, added a `cadvisor` scrape job with `host` labels in `infra-stack/victoriametrics/scrape.yml`, and replaced the broken `docker.json` Grafana dashboard with a per-container CPU/RAM/I/O dashboard. See [monitoring.md](docs/monitoring.md).
- [x] **Periodic log review:** A scheduled daily agent run (`07:00` Europe/Berlin) on `agent-node` that queries Loki (`http://10.1.23.184:3100`) through Executor's read-only `homelab-logs` app with 7-day per-source pattern novelty detection (`detectAnomalies`), maintains a 90-day local rolling baseline & quick-mute list (`homelab-log-baseline` under `/home/kay/.local/state/homelab-log-review`), filters static known noise (`known-noise.md`), treats `gpu-worker` / `nuc` being offline as expected, and posts an English summary of new/weird issues (or all-clear heartbeat) to the `Homelab Logs` Matrix room (with thread replies & quick-muting handled by `agy-matrix-bridge` and job failures alerted to `ntfy` `homelab-alerts`).
    - [x] Decided: Gemini (`gemini-4-neon-medium`) through Antigravity (`agy`), once a day at `07:00`, English report to Matrix + interactive thread follow-ups.
    - [x] Configure read-only Loki access in Executor with 7-day rolling baseline & pattern novelty detection (`homelab-logs` app deployed and verified; source tracked in `agent-tools-stack/executor-apps/homelab-logs/`).
    - [x] Schedule it as a systemd timer on `agent-node` (`NixOS/modules/homelab-log-review.nix`, `runner.py`, and `homelab-log-baseline` CLI for 90-day baseline + Matrix muting) and wire the `Homelab Logs` room into `agy-matrix-bridge` with thread session handoff.
    - [x] Write the skill and known-noise list in the repo (`.agents/skills/homelab-log-review/SKILL.md` and `known-noise.md`).
    - [x] Verify first live run on `agent-node` after Comin deploys (`sudo systemctl start homelab-log-review.service`) and test a thread follow-up / mute in Matrix.

### Expansion: NAS, Media and New Nodes

Plan and rationale: [architecture.md](docs/architecture.md#workload-placement), [proxmox-setup.md](docs/proxmox-setup.md).

#### Decisions

- [x] **Frigate on `phil`:** Uses the stronger Iris Xe iGPU (80 EU vs. 32 EU on `vault`) and a dedicated SSD (the 512 GB SanDisk Ultra 3D, replacing the 250 GB Samsung planned at first).
- [x] **Garage scope:** Dev use only, ~100 GB, no redundancy needed.
- [x] **No cluster:** `phil` and `vault` are standalone and managed through Proxmox Datacenter Manager, which runs as a VM on `phil` (a two-node cluster needs a QDevice for quorum).
- [x] **HDD layout:** No parity. 6 TB bulk/media, 1 TB scratch, 2 TB local backup copy of important shares.
- [x] **No PBS:** No Proxmox Backup Server and no VM image backups.
- [x] **`agent-node`:** Supersedes `hermes-node`; headless, the agents run as the shared user `kay` and are reached through Remote Control and Matrix. Planned as `chiefofstaff-node` before the rename.
- [x] **Agent browser architecture:** Keep `agent-node` headless (no desktop OS); run a shared headed Chromium container (`lscr.io/linuxserver/chromium` + internal-only `playwright-mcp`) on `agent-tools-node` with a persistent profile volume and Authelia-protected Selkies UI (`browser.home.stefancyliax.de`) for manual logins/2FA, accessed by the agents exclusively through Executor (no unauthenticated CDP/MCP ports on the LAN). Avoids headless-browser blocks and keeps browser state isolated from `kay`'s home.
- [x] **Artifact hosting:** Garage website bucket with one path per artifact. No Authelia in front; sharing the `home.stefancyliax.de` parent domain with the other services is accepted.
- [x] **`services-node` data disk:** Replace the virtual disk on `ZFS-Store` with an SSD passed through whole (ext4) and retire the ZFS pool on `phil`. Leaner (no ZFS cache on a 32 GB host) and consistent with the Frigate SSD and the `vault` HDDs; costs Proxmox-side snapshots of that disk.
- [x] **`vault` disks:** Proxmox on the NVMe SSD only for now (`local` 100 GB, `local-lvm` ~400 GB); the SATA SSD goes to `agent-tools-node` for Garage. HDD filesystems: btrfs on the 6 TB and 2 TB, XFS on the 1 TB (Garage's recommended filesystem for its data directory).
- [x] **Frigate VM:** Dedicated `frigate-node` VM. Not a CT: Frigate does not officially support LXC, and nothing else on `phil` needs to share the iGPU.
- [x] **GitHub runner exposure:** `nixos-check.yml` runs on `pull_request` on `runner-node`. The repository requires approval for outside contributors before workflows run. For defense in depth, `runner-node` blocks outbound private-range traffic except `DHCP`/`DNS`/`NTP` and `infra-node` (`10.1.23.184`) ports `3000`, `2586`, and `3100`.
- [x] **NAS share layout:** A private share per user, plus `shared`, `media`, `ha-backups` and `scratch`; SMB only. Private folders, `shared` and `ha-backups` get backed up, media and scratch don't. See [services.md](docs/services.md#file-sharing--ingestion).
- [ ] **`agent-node` scope:** List the maintenance flows that run there and decide what the autonomous agents may reach on the LAN and which credentials they hold. Direct SSH access (`TCP/22`) to all 11 NixOS nodes is decided (`#55`), while outbound firewall rules for `kay` remain tracked in `#46`.
- [x] **Service distribution:** `storage-node` (was `nas-node`) holds the shares, Jellyfin, the scanner service, NextExplorer and BamBuddy. A new `agent-tools-node` on `vault` holds what the agents rely on: Hindsight, Parakeet, Open-WebUI, NocoDB, Garage, artifact hosting and pilot. A new `work-tools-node` on `phil` runs a separate Hindsight instance for work. See [architecture.md](docs/architecture.md#workload-placement).
- [x] **Dropped services:** ESPHome as a standalone container, Stirling PDF, Tududi, Paperless-AI, Open-WebUI and NocoDB.
- [x] **`vault` RAM reserve:** `vault` has 48 GB of RAM. Always-on VMs allocate 44 GB, leaving 4 GB unallocated before host overhead for `canary-node` test runs.
- [x] **VM sizing:** ~~Allocate RAM and CPU per guest.~~ Dropped — current per-VM allocations are tracked in [architecture.md](docs/architecture.md#workload-placement).
- [x] **Garage data disk:** Garage moved from `storage-node` to `agent-tools-node` and gets the SATA SSD in `vault`, passed through whole (XFS, mounted by label `garage-data` at `/mnt/garage`). The 1 TB HDD stays with `storage-node` as scratch.
#### Implementation

- [x] **Migrate the `services-node` data disk:** Done on 2026-10-11. The 860 EVO is passed through whole with one ext4 partition at `/mnt/data`; `ZFS-Store` is destroyed. Staged on the SanDisk 512 GB SSD and verified by checksum in both directions; Paperless's sanity checker found no issues on all 508 documents. The filesystem UUID was kept, so `services-node/configuration.nix` is unchanged. See [proxmox-setup.md](docs/proxmox-setup.md#storage-configuration).
    - [x] The next ZeroByte run succeeded against the new disk.
    - [ ] Rollback copies: the SanDisk still holds one at `/mnt/staging` on `services-node`, and there is an archive on the MacBook (`~/homelab-backups/`). Remove both once the new disk has run for a while; the SanDisk then goes to `frigate-node`.
- [ ] **iGPU passthrough spike:** Validate Iris Xe → VM on `phil` (OVMF, `intel_gpu_top`, VAAPI/QSV test) before building on it. Fallback: CT with `/dev/dri`. UHD 770 → `storage-node` on `vault` is done, see [proxmox-setup.md](docs/proxmox-setup.md#igpu-passthrough).
- [x] **`vault` baseline:** `vault` is online with its Caddy route, OIDC login, metric server → VictoriaMetrics and ntfy webhook.
- [x] **Proxmox Datacenter Manager:** Running as a VM on `phil` at `proxmox.home.stefancyliax.de`, with both hosts as remotes.
- [x] **`vault` RAM:** Second 16 GB stick installed (32 → 48 GB).
- [x] **`storage-node` VM:** NixOS VM on `vault`, in the flake with Comin and Hawser, with the UHD 770 passed through.
- [ ] **`storage-node` disks and shares:** Pass the 6 TB and 2 TB HDDs (btrfs) and the 1 TB (XFS) through by-id, then set up the Samba shares. All three disks are done: btrfs `backup` at `/mnt/backup` and `data` at `/mnt/data` (each with a monthly scrub), and XFS `scratch` at `/mnt/scratch`.
    - [x] Samba shares deployed (`NixOS/modules/nas-shares.nix`).
    - [x] Media library copied to the 6 TB disk (`/mnt/data/media`) and verified by checksum; Jellyfin and NextExplorer use it from there.
    - [x] Set the share passwords and connect the clients.
    - [ ] Delete the old media copy on the 2 TB disk (`/mnt/backup/media`).
- [x] **Data migration:** Inventory the existing data on the three HDDs and fix the shuffle order before any disk is reformatted.
    - [x] 2 TB (`sdc`, WD20EFRX): one XFS partition, empty apart from an empty `isos` folder (240 KB used). Free to reformat. SMART on 2026-10-18: PASSED, 22,827 power-on hours (~2.6 years), no reallocated, pending or uncorrectable sectors.
    - [x] 6 TB: the media still needed was copied to the 2 TB and verified, then the disk was wiped and formatted as one btrfs filesystem (`data`, `/mnt/data`). The media library has since moved back to the 6 TB (`/mnt/data/media`).
    - [x] 1 TB (WD10EACS): wiped the old encrypted backup and formatted as XFS (`scratch`, `/mnt/scratch`). SMART on 2026-10-18: PASSED, 34,172 power-on hours (~3.9 years), no reallocated, pending or uncorrectable sectors. Healthy but old; fit for scratch, not for anything important.
- [ ] **NAS backups:** Local restic copy of the important shares on the 2 TB disk plus offsite via ZeroByte/restic; media stays unprotected by design.
- [ ] **Backups for services on `vault`:** ZeroByte runs on `services-node` on `phil` and only covers `/mnt/data` there, so the guests on `vault` are not backed up. Go through every guest (`agent-tools-node` with Executor, Garage and Synapse's database and media; `storage-node`; `agent-node`; `runner-node`), decide which data is worth keeping, and set up a backup for it.
- [x] **HAOS backups:** Home Assistant's built-in backups go to the `ha-backups` share on `storage-node`, so they are covered without PBS. See [backup.md](docs/backup.md#home-assistant). The offsite copy comes with the NAS backups above.
- [x] **`agent-tools-node` / `agent-tools-stack`:** NixOS VM on `vault`; add to the flake with Comin and Hawser and a `dockhand-agent-tools.yml` workflow. Move Hindsight, Parakeet, Open-WebUI and NocoDB over from the `services-stack` including their volumes, then repoint their Caddy routes, Homepage entries and the Hindsight URLs the agents use.
- [x] **`work-tools-node` / `work-tools-stack`:** NixOS VM on `phil` with a second Hindsight instance for work, with its own Caddy routes and a `dockhand-work-tools.yml` workflow.
- [x] **Garage:** `services.garage` on `agent-tools-node` (single node, data on the passed-through SATA SSD, metadata on the VM disk, RPC secret via Agenix). Config is in `modules/garage.nix`.
- [x] **Artifact hosting:** One Garage bucket (`artifacts`) in website mode behind a single Caddy route (`artifacts.home.stefancyliax.de` → Garage web endpoint, no Authelia). Each artifact is a path in the bucket, so pushing a file publishes it without touching Caddy or DNS. The S3 API is exposed at `s3.home.stefancyliax.de` for uploads, with one write key per machine (`agent-node`, `desktop`); the `agent-node` key comes from Agenix as `~/.aws/credentials`. Uploads go through the `publish-s3` agent skill, which uploads and prints the URL.
- [x] **Jellyfin:** Fully functional in the `storage-stack` on `storage-node` at `jellyfin.home.stefancyliax.de`, with the UHD 770 render node mapped in (Intel QuickSync), Caddy (`10.1.23.184`) configured as a known proxy, Authelia via the SSO plugin, and libraries under `/media` (`/mnt/data/media` on the 6 TB disk).
- [x] **NextExplorer move:** NextExplorer runs in the `storage-stack` with a `dockhand-storage.yml` workflow, and its Caddy route points at `storage-node`. No data moved: it only gave access to `/mnt/data` on `services-node`.
- [x] **Remove dropped services:** Delete the commented-out Stirling PDF, Tududi and Paperless-AI blocks and their volumes from the `services-stack` compose files.
- [x] **Scanner service:** The HP ScanJet Pro 2600 f1 container runs in the `storage-stack` on `storage-node` on `vault`, where the scanner physically stands. The scanner is passed through by USB (see [proxmox-setup.md](docs/proxmox-setup.md#usb-passthrough)); the container gets the whole `/dev/bus/usb` tree and writes to the `paperless-consume` share of `services-node`, which `storage-node` automounts at `/mnt/paperless-consume`. See [scanner/README.md](storage-stack/scanner/README.md).
- [ ] **`frigate-node` / `frigate-stack`:** NixOS VM on `phil` with Iris Xe and the 512 GB SanDisk SSD passed through (SMART checked on 2026-10-09: no errors, about 3% wear; detach it from `services-node` first) and a NIC on the IoT VLAN; ballooning disabled; OpenVINO detector; 1–2 cameras with motion/event-based retention sized to the SSD; Home Assistant integration; ntfy `homelab-security`; Authelia forward_auth.
- [x] **`agent-node` headless check:** Obsidian Sync has an official headless client (`obsidian-headless`); Antigravity runs as its terminal agent (`agy`) and is reached through Antigravity Remote Control.
- [ ] **`agent-node`:** Headless NixOS VM on `vault` where Antigravity and Hermes run all the time as the shared user `kay`, reached through Antigravity Remote Control and Matrix. With the repos, the Obsidian vault (Obsidian Sync) and systemd timers for the maintenance flows. See [architecture.md](docs/architecture.md#agent-node-nixos-vm).
    - [x] In the config: the `kay` user, `antigravity-cli` and `obsidian-headless` from `nixpkgs-agents`.
    - [x] Decided against Claude Code on this node; `claude-code` removed from `nodes/agent-node/configuration.nix`.
    - [ ] Hermes installed upstream as `kay` (`scripts/install.sh` into `~/.hermes`, not from Nix, so `hermes plugins install` and `hermes update` work), with its gateway as `kay`'s systemd user service (`hermes gateway install`). Nous Portal as provider.
    - [x] Antigravity (`agy`) installed declaratively from `pkgs-agents.antigravity-cli` (`nixpkgs-agents`), with Remote Control managed by `agy-remote-control.service` (`NixOS/modules/agy-remote-control.nix`) and all `agent-node` services wired to the Nix store binary.
    - [x] Global ASD-STE100 writing rule: `nodes/agent-node/configuration.nix` symlinks `nodes/agent-node/agy-rules/asd-ste100.md` to `/home/kay/.gemini/config/rules/asd-ste100.md` for all `agy` outputs on `agent-node`. The rule applies pragmatic STE rules to English outputs, plain-language rules to German outputs, and a homelab glossary. It exempts `Knowledgebase Input`, `kb-*` vault jobs, `Kleinanzeigen`, and `Food Tracker`. Repo prompts, skills, and `.agents/rules/guide.md` match this policy without bulk-rewriting existing docs.
    - [ ] One-time logins as `kay`: `hermes auth add nous` (then `hermes model`); `agy` and `ob` are done.
    - [ ] Hermes on Matrix: `MATRIX_HOMESERVER=http://10.1.23.12:8008`, the `hermes` bot's access token and `MATRIX_ALLOWED_USERS` in `~/.hermes/.env`; STT through Speaches (`stt.provider: openai`, `stt.openai.base_url: http://10.1.23.12:8000/v1`, `stt.openai.model: deepdml/faster-whisper-large-v3-turbo-ct2` in `config.yaml`).
    - [x] Obsidian Sync: vault "Knowledgebase" at `/home/kay/knowledgebase`, kept current by the `obsidian-sync` service.
    - [x] Daily note creation (`kb-create-daily-note` 00:01, `Persistent = true`): `nodes/agent-node/kb_create_daily_note.py` creates `50 Daily Notes/YYYY-MM-DD.md` exclusively with the minimal header and skips silently if it exists. Failures alert `ntfy` (`homelab-alerts`).
    - [x] Knowledgebase maintenance timers: `nodes/agent-node/configuration.nix` runs `kb-triage-daily-notes` (02:00), `kb-enrich-my-inbox` (03:00), and `kb-vault-health-check` (Sun 06:00) via `agy -p` and alerts `ntfy` on failure. Triage inspects yesterday's note plus recent daily notes, creates unenriched `00 Inbox/` stubs, and uses `kb_triage_guard.py` to reset premature `enriched: true` values.
    - [x] Knowledgebase daily Git backup (`kb-git-backup` 04:00 → `stefancyliax/knowledgebase`): systemd service/timer and Agenix deploy key (`secrets/kb-backup-deploy-key.age`) deployed and verified on `agent-node` (replaces Mac Obsidian Git auto-push); `ob sync-config` configured with `--file-types image,audio,video,pdf,unsupported` so `_Meta/Scripts/*.py` and other files sync too.
    - [x] Matrix bridge (`agy-matrix-bridge`): NixOS module (`modules/agy-matrix-bridge.nix`), Python daemon (`bridge.py`), and Agenix token (`secrets/agy-matrix-token.age`) deployed and working for voice (Speaches), text/links, images/files, and thread session resumption via `agy --conversation`. Routes by Matrix Room ID (`rooms` map in `modules/agy-matrix-bridge.nix` with per-room `project`, `workingDir`, `addDirs`, `readOnlyDirs` via `bwrap`, `model`, `timeout`, `skill`, `prompt`, and `attachmentPrompt`; unconfigured rooms are ignored). Currently routes `Knowledgebase Input` → `capture-to-knowledgebase` (daily notes + dynamic lists in `60 Lists`), `Ask` → read-only cross-project Q&A across `/home/kay/knowledgebase` and `/home/kay/workspace` (`bwrap`-enforced read-only, `gemini-helium-medium`, dynamic repo discovery, matching question language), `Kleinanzeigen` → `kleinanzeigen` (`/home/kay/workspace/Kleinanzeigen`, Mode B per thread), `Homelab` → `homelab-idea-to-issue`, `Homelab Logs` → `homelab-log-review`, `Food Tracker` → `food-logging` (`gemini-helium-medium`, monthly Markdown tables in `70 Food Log/`), and `Product Deals` (`!k0SHjtydwY1hXPK4Di1F2cHKK6AD1rlIiI-pbhvEHrw`) → `product-deal-finder` (`gemini-helium-medium`, read-only on `/home/kay/workspace/homelab` via `bwrap`, watchlist CLI under `/home/kay/.local/state/product-deal-finder`); exposes `MATRIX_ROOM_ID`, `MATRIX_THREAD_ROOT`, and `MATRIX_EVENT_ID` to `agy` subprocesses; vault skills live in `_Meta/Skills/` (synced by Obsidian Sync) and are symlinked into `.agents/skills` via `systemd.tmpfiles.rules`. Replies across all `@agy` Matrix senders (`agy-matrix-bridge`, `homelab-log-review`, `product-deal-finder`, `agy-github-worker`, `nixos-flake-updater`) render Markdown into Matrix-spec sanitized `org.matrix.custom.html` via the shared `modules/lib/matrix_format.py` (`markdown-it-py` + `nh3`) and automatically rewrite `/home/kay/knowledgebase/...` file paths into clickable HTTPS Obsidian links via the Caddy opener (`https://obsidian.home.stefancyliax.de/open`, `infra-stack/caddy/obsidian/index.html`) for macOS and Android.
        - [x] Live smoke-test `Ask` after Comin deploys to `agent-node` (threaded Q&A across vault + `homelab`, follow-up turn in thread, and `bwrap` read-only enforcement).
    - [ ] Obsidian `#agy` tag watcher (`kb-tag-watcher`): native NixOS module (`modules/kb-tag-watcher.nix`) on `agent-node` running as `kay` after `obsidian-sync.service` (chosen over running on the laptop for 24/7 availability across phone/tablet/laptop via Obsidian Sync, single-writer consistency, access to vault skills/Executor/Garage, and Loki/`ntfy` observability). Watches `/home/kay/knowledgebase` via `inotify`, dispatches sequentially to `agy --project Knowledgebase -p`, tracks run state locally under `/home/kay/.local/state/` (single write-back on completion to avoid Obsidian Sync edit conflicts + loop protection), and excludes `.obsidian/`, `.agents/`, `_Meta/Templates/`, `_Meta/Skills/`, `attachments/`, and fenced code blocks. Open design points before implementing:
        - [ ] Trigger syntax & scope (inline task/block `#agy` vs. note-wide tag).
        - [ ] Result format in the note (`#agy` → `#agy-done`, collapsed callout inline vs. linked note for larger tasks).
        - [ ] Anti-premature-trigger strategy (debounce window e.g. 30–60 s and/or placing `#agy` at the end of an instruction).
        - [ ] Notifications (errors only to `ntfy` `homelab-alerts`, or also completion pings via `ntfy`/Matrix).
        - [ ] Model selection (default `gemini-helium-medium` plus optional tag override such as `#agy-deep` / `#agy-pro`).
    - [x] Homelab workspace & GitHub bot workflow (`bot-stefancyliax`, `agy-matrix-bridge` + `agy-github-worker`):
        - [x] GitHub machine-user bot account `bot-stefancyliax` created with Classic PAT (`repo` scope, no `workflow` scope), added as Write collaborator on `stefancyliax/homelab`, and `protect-main` ruleset configured (`Repository admin` bypass `Always`).
        - [x] In the repo: Agenix wiring (`secrets.nix` + `nodes/agent-node/configuration.nix` for `secrets/kay-gh-hosts.age` → `/home/kay/.config/gh/hosts.yml`), `workspace-repo-sync` timer (generalized from `homelab-repo-sync` to fast-forward all clean Git repos under `/home/kay/workspace/*`), `Homelab` Matrix route (`gemini-4-neon-high`, `homelab-idea-to-issue`, English GitHub issues), `agy-github-worker` NixOS module & Python daemon (`modules/agy-github-worker.nix`, `worker.py`), and repo skills (`.agents/skills/homelab-idea-to-issue/`, `.agents/skills/homelab-issue-to-pr/`).
        - [x] Encrypted `NixOS/secrets/kay-gh-hosts.age` via `agenix -e` (top-level `oauth_token` for `gh` CLI) and deployed via Comin to `agent-node`.
        - [x] Cloned `stefancyliax/homelab` into `/home/kay/workspace/homelab` as `kay`, configured `kay`'s Git identity (`bot-stefancyliax`) & `gh auth setup-git`, and verified repo sync, `agy-matrix-bridge`, and `agy-github-worker` are active.
        - [x] Run live end-to-end tests (Matrix → Issue with `Entropy`, Assign/`@bot-stefancyliax` → Worktree → PR with `Entropy: 0/10` & `Risk`, PR follow-up, and worktree cleanup).
        - [x] Refined GitHub bot workflow: `@bot-stefancyliax` mentions on unassigned issues only update the issue and `Entropy` (read-only via `bwrap`, no PR); removed the `agy` trigger label; assigning `bot-stefancyliax` triggers on every `stefancyliax` comment to refine the issue/Entropy, asks all open questions strictly in GitHub issue/PR comments (never Matrix), and starts PR implementation automatically once `Entropy` reaches `0/10`.
        - [x] Replaced `agy:*` status labels with native GitHub issue states (`Draft` for `Entropy > 0` / open questions → `Backlog` unassigned → `Todo` for `Entropy 0/10` → `In progress` while working → `In review` once PR opens → `Done` on merge), keeping only the `idea` label from Matrix capture.
        - [x] Draft PR handoff for missing pre-merge repo additions: when a PR needs files that only `stefancyliax` can commit before merge (such as `Agenix` secrets, SSH keys, or `.github/workflows/*` edits), `agy-github-worker` opens a Draft PR, assigns it to `stefancyliax` (not `bot-stefancyliax`), posts a comment listing what is missing, and sends a Matrix handoff notice (`PR_NEEDS_USER_ACTION`).
        - [x] Split `agy-github-worker` into three specialized agents (`homelab-spec`, `homelab-implement`, `homelab-review-risk`, replacing `homelab-issue-to-pr`) plus deterministic checks in `worker.py`, `homelab-reviewer[bot]` GitHub App reviews and `Review & Risk` Check Runs, `claude-opus-5-5-high` → `gemini-4-neon-xhigh` quota fallback, `pr.head.sha` auto-review polling, assignee-based PR ownership (assigning `bot-stefancyliax` to any open PR triggers Implementation immediately, enables auto-fix loops, and removes the `@mention` requirement; Draft handoffs and escalations assign `stefancyliax`), and `MAX_FIX_LOOPS = 3` escalation:
            - [x] In the repo: modular role skills under `.agents/skills/`, guarded `NixOS/secrets/gh-app-reviewer.age` wiring and per-role model env vars in `NixOS/modules/agy-github-worker.nix`, staged pipeline and GitHub App JWT/Check Run logic in `worker.py`, unit tests in `test_worker.py`, and updated docs.
            - [x] Created `homelab-reviewer` GitHub App (`6497688`), encrypted `NixOS/secrets/gh-app-reviewer.age`, deployed via `Comin`, and verified live `Review & Risk` reviews on `agent-node`.
        - [x] Deterministic `needs-manual-steps` labeling (`#64`): `agy-github-worker` creates the yellow `needs-manual-steps` (`#fbca04`) label if missing. It syncs the label across all open PRs from `stefancyliax` and `bot-stefancyliax`. It adds the label when `## Manual Steps` or `## Operational Notes / Manual Steps` lists substantive steps or pending reboots. It removes the label when a later edit clears those sections. Both PR skills align on these headings.
    - [x] Weekly NixOS flake updater (`nixos-flake-updater`): declarative NixOS module (`modules/nixos-flake-updater.nix`), Python orchestrator (`updater.py`), and repo skill (`.agents/skills/homelab-flake-update/`) running every Sunday at 08:00 `Europe/Berlin` as `kay` on `agent-node`. Updates all `NixOS/flake.lock` inputs in a detached worktree, evaluates all nodes via `./NixOS/check-nodes.sh`, opens or updates a PR on `chore/flake-update`, waits for `nixos-check.yml` (`check`) on `runner-node`, tests live on `canary-node` (`10.1.23.208`, VMID `104`) through `Executor`'s `homelab-canary` app with bounded `2`-retry log-driven auto-fix (config fixes or single-package hold-backs while keeping existing `flake.lock` inputs updated), cleans up `testing-canary-node`, and posts one German summary to the `Homelab` Matrix room.
        - [x] Run a manual smoke test (`sudo systemctl start nixos-flake-updater.service`) on `agent-node` after Comin deploys to verify the PR, CI check, and Matrix notification end-to-end.
        - [ ] Bootstrap `canary-node` (`10.1.23.208`, VMID `104` on `vault`): add its SSH host key to `NixOS/secrets.nix`, re-key `github-pat.age`, create dummy `canary-secret.age` and `canary-garage-rpc-secret.age`, create the `/vms/104` Proxmox API token on `vault`, deploy `homelab-canary` in `Executor`, and verify an end-to-end canary flake run.
    - [x] Antigravity connected via Executor (`agent-browser`) to the shared Agent Browser on `agent-tools-node`.
    - [ ] Connect Hermes to the shared Agent Browser.
    - [x] Food logging: moves from Hermes (Telegram, NocoDB) on `hermes-node` to Antigravity on Matrix, with monthly Markdown tables in the vault (`70 Food Log/YYYY-MM.md`) instead of a database. The only thing taken over from `hermes-node`; old entries are not migrated.
        - [x] `food-logging` skill and `food_log.py` in the vault (`_Meta/Skills/food-logging/`), `Food Tracker` room routed in `modules/agy-matrix-bridge.nix`.
        - [x] Test logging by text and voice, a correction in the thread, and a review.
    - [x] Twice-daily product deal finder (`product-deal-finder`): declarative NixOS module (`modules/product-deal-finder.nix`), watchlist CLI (`product-deal-finder`), sequential runner (`runner.py`), and repo skill (`.agents/skills/product-deal-finder/`). Routes room `!k0SHjtydwY1hXPK4Di1F2cHKK6AD1rlIiI-pbhvEHrw` (`Product Deals`) in `modules/agy-matrix-bridge.nix` (`gemini-helium-medium`, `10m` timeout) to search the cheapest current offer immediately on product intake, record it in `offers.json` as `baseline_price_eur`, and keep items `paused` until a price limit or `"billiger"` goal is requested. Checks `active` items sequentially at `07:00` and `17:00` (`Europe/Berlin`), matches prices excluding shipping against fixed limits, strict below-baseline `"billiger"` targets, explicit discount percentages, or `>= 5%` below market price when no baseline exists, posts matches in each product's Matrix thread (silent when no deals match), and alerts `ntfy` (`homelab-alerts`) on failure.
    - [x] Clean up after the move to `kay`: the old `hermes` user and `/var/lib/hermes`, and `stefan`'s `~/.aws`.
    - [ ] Direct NixOS node SSH access (`NixOS/modules/node-ssh-access.nix`, `#55`): the repo declares the `agent` target user on all 11 NixOS nodes, encrypted `Agenix` key (`secrets/agent-node-ssh-key.age` + `.pub`), pinned `known_hosts`, and SSH host aliases. Verify non-interactive `ssh infra-node` as `kay` after `Comin` deploys (see [deployment.md](docs/deployment.md#ssh-access-from-agent-node-and-dev-node)).
- [ ] **`dev-node`:** Dedicated NixOS VM on `vault` (`6` vCPUs, `12 GB` RAM, `10.1.23.111`) running `agy` Remote Control and declarative `services.code-server` as `stefan`. See [architecture.md](docs/architecture.md#dev-node-dev-node-nixos-vm) and [deployment.md](docs/deployment.md#provisioning-dev-node).
    - [x] In the repo: `NixOS/nodes/dev-node/` (`configuration.nix`, `hardware-configuration.nix`), `NixOS/flake.nix`, `services.code-server` with declarative extensions (`eamodio.gitlens`, `mhutchie.git-graph`, `jackiotyu.git-worktree-manager`), `infra-node`-only firewall rule, guarded `dev-gh-hosts.age` secret, `Caddy` route (`code.home.stefancyliax.de`), `Authelia` `two_factor` (`group:admins`) rule, Homepage tile, and `VictoriaMetrics` scrape targets.
    - [x] Clone the OVMF NixOS template to `vault` (`6` vCPUs, `12 GB` RAM, static IP `10.1.23.111`) and read its SSH host key.
    - [x] Add `dev-node` and `secrets/dev-gh-hosts.age` to `NixOS/secrets.nix`, run `agenix -r`, and encrypt `secrets/dev-gh-hosts.age`.
    - [x] Bootstrap `dev-node` (`Comin` and `code-server` are active; `/home/stefan/.config/gh/hosts.yml` is deployed).
    - [ ] Sign in to declarative `agy` as `stefan` (`pkgs-agents.antigravity-cli` and `agy-remote-control.service` are in the flake), connect `Executor`, and verify `https://code.home.stefancyliax.de`.
    - [ ] Direct NixOS node SSH access (`NixOS/modules/node-ssh-access.nix`, `#55`): the repo declares the encrypted `Agenix` key (`secrets/dev-node-ssh-key.age` + `.pub`), `stefan` key pinning (`from="10.1.23.111"`), pinned `known_hosts`, and SSH host aliases. Verify non-interactive `ssh infra-node` as `stefan` after `Comin` deploys (see [deployment.md](docs/deployment.md#ssh-access-from-agent-node-and-dev-node)).
- [x] **Matrix homeserver:** Private Synapse (`server_name` `matrix.home.stefancyliax.de`) in the `agent-tools-stack` for chatting with Hermes and Antigravity (`agy`) in threads, push through ntfy (UnifiedPush). See [architecture.md](docs/architecture.md#matrix-homeserver).
    - [x] In the repo: `synapse` + `synapse-db` in the stack with `homeserver.yaml` as an inline Compose config, Caddy route, ntfy `base-url` on HTTPS, Homepage tile.
    - [x] `SYNAPSE_DB_PASSWORD` in the Dockhand stack env; `secrets.yaml` and signing key in the volume; accounts `stefan` and `hermes` (the `@agy` account is tracked under `agy-matrix-bridge` above).
    - [x] Restart ntfy for the new `base-url`; check the Matrix gateway endpoint.
    - [x] Phone: ntfy app on `ntfy.home.stefancyliax.de`, Element X (or Element) with ntfy as UnifiedPush distributor; check threads, push with the app closed, and a voice message.
- [x] **Retire `hermes-node`:** Removed `hermes-node` from `NixOS/flake.nix`, `NixOS/secrets.nix`, `NixOS/nodes/hermes-node/`, and `NixOS/modules/syncthing.nix`, plus its Syncthing Caddy route and Homepage entries.
- [x] **Retire `work-tools-node`:** Removed `work-tools-node` from `NixOS/flake.nix`, `NixOS/secrets.nix`, `NixOS/nodes/work-tools-node/`, `work-tools-stack/`, `.github/workflows/dockhand-work-tools.yml`, `infra-stack/victoriametrics/scrape.yml`, `NixOS/nodes/agent-node/agy-rules/asd-ste100.md`, and `.agents/skills/homelab-log-review/SKILL.md`. Delete the `work-tools-stack` entry in Dockhand if still present.
- [x] **`nuc`:** Bare-metal NixOS node for development (i3-8109U, 16 GB), set up and functional on Ethernet (`10.1.23.5`) with Comin and Agenix. See [deployment.md](docs/deployment.md#provisioning-the-nuc).
    - [x] Removed `claude-code` from `NixOS/nodes/nuc/configuration.nix` and dropped `pkgs-claude` from `nuc` in `NixOS/flake.nix`.
    - [ ] Sign in to declarative `agy` on `nuc` as `stefan` to activate `agy-remote-control.service` (`pkgs-agents.antigravity-cli` and `NixOS/modules/agy-remote-control.nix` are enabled).
- [ ] **Observability & ingress for new guests:** Scrape targets, Homepage entries and Caddy routes for `vault` and every new node.

### Completed


- [x] **Retire `another-node`:** Removed the retired auxiliary test VM from `NixOS/flake.nix`, `NixOS/secrets.nix`, and `NixOS/nodes/another-node/`, and updated the NixOS Fleet Versions Grafana dashboard to filter by active `comin` scrape targets instead of a 90-day lookback.
- [x] **Centralized Logging:** Deployed Loki in infra-stack and Promtail (now Grafana Alloy) via NixOS common module for shipping journald and Docker logs from all nodes.
- [x] **Monitoring Stack:** Consolidated onto VictoriaMetrics, Grafana, and Loki with node exporters and fully declarative dashboards!
- [x] **Comin Migration:** Natively implemented Comin across all nodes, removing all traces of Colmena.
- [x] **Dockhand & Hawser Migration:** Migrated away from Komodo to natively defined Dockhand and Hawser nodes via NixOS.
- [x] **GitHub Actions for Deployment:** Workflows trigger internal webhooks when `infra-stack` or `services-stack` are updated.
- [x] **CPU Host Mode Migration:** All Proxmox VMs migrated to CPU `host` mode.
- [x] **NixOS Node Renaming:** Nodes renamed to `infra-node` and `services-node` to avoid confusion with the Docker Compose stacks.
- [x] **Secrets Management:** Adopted Agenix with encrypted secrets in the repo.
- [x] **Docker API Security:** Hawser proxy eliminates the need for exposing raw Docker API over the network.
- [x] **VM Firmware Decision:** Existing VMs stay on SeaBIOS; new VMs use OVMF/UEFI.
- [x] **Offline Node Strategy:** Solved via Comin for pull-based deployments on intermittent nodes.
- [x] **Homepage Dashboard:** Fully declarative layout via YAML in the `infra-stack`.
- [x] **STT back to Speaches with Whisper:** Parakeet (`achetronic/parakeet`, int8 only) returned empty text for short German voice messages that Whisper transcribes correctly. Speaches in the `agent-tools-stack` with `deepdml/faster-whisper-large-v3-turbo-ct2` (int8, ~9 s per short message on `vault`, ~2 GB RAM) replaces it on the same port 8000. The model is downloaded once through Speaches' API (see [architecture.md](docs/architecture.md#agent-tools-node-nixos-vm)). whisper.cpp was tested too: same accuracy, under 1 GB RAM, but ~17 s per message with automatic language detection, since it runs the encoder twice.
- [x] **Speaches STT Migration:** Replaced Whisper model with NVIDIA Parakeet v3 ONNX model for improved transcription speed.

## Repository Structure

```
homelab/
├── NixOS/                  # NixOS configurations (Flake & Comin)
│   ├── flake.nix           # Flake entry point
│   ├── common.nix          # Shared base config for all nodes
│   ├── nodes/              # Per-node configurations
│   │   ├── infra-node/
│   │   ├── services-node/
│   │   ├── gpu-worker/
│   │   ├── runner-node/        # Self-hosted GitHub Actions runner
│   │   ├── agent-node/         # Autonomous AI agents (kay)
│   │   ├── dev-node/           # Personal dev VM (agy Remote Control + code-server)
│   │   └── nuc/                # Physical Intel NUC, development (bare metal)
│   ├── modules/            # Reusable NixOS modules (Dockhand, Hawser, Llama-swap)
│   ├── secrets/            # Agenix-encrypted secret files (.age)
│   └── secrets.nix         # SSH key → secret file mappings
├── infra-stack/            # Docker Compose for infrastructure services
│   ├── docker-compose.yml
│   └── homepage/           # Homepage dashboard config (YAML)
├── services-stack/         # Docker Compose for application services
│   ├── docker-compose.yml
│   └── paperless.compose.yml
├── docs/                   # Detailed documentation
│   ├── architecture.md     # Hardware, networking, VM landscape
│   ├── proxmox-setup.md    # Proxmox hypervisor configuration
│   ├── deployment.md       # NixOS provisioning & app deployment
│   ├── backup.md           # Backup strategy & recovery
│   ├── gpu-worker.md       # GPU workstation setup
│   ├── services.md         # End-user services catalog
│   ├── home-assistant.md   # Smart home ecosystem
│   └── monitoring.md       # VictoriaMetrics, Grafana, Loki, ntfy
└── .github/workflows/      # CI/CD pipelines
    ├── dockhand-infra.yml
    ├── dockhand-services.yml
    ├── dockhand-paperless.yml
    ├── dockhand-storage.yml
    ├── dockhand-frigate.yml
    ├── dockhand-agent-tools.yml
    └── nixos-check.yml
```

## Documentation

| Document | Description |
|---|---|
| [Architecture](docs/architecture.md) | Hardware specs, networking, VM landscape, and service placement |
| [Proxmox Setup](docs/proxmox-setup.md) | Hypervisor configuration and VM provisioning baseline |
| [Deployment](docs/deployment.md) | NixOS provisioning (Comin), app deployment (Dockhand/Hawser), CI/CD, and commands |
| [Backup](docs/backup.md) | Backup strategy (ZeroByte, NAS copies) and recovery procedures |
| [GPU Worker](docs/gpu-worker.md) | AI workstation provisioning and tooling |
| [Services](docs/services.md) | Catalog of user-facing homelab services |
| [Home Assistant](docs/home-assistant.md) | Smart home ecosystem and integrations |
| [Monitoring](docs/monitoring.md) | VictoriaMetrics, Grafana, Loki, and ntfy monitoring stack |