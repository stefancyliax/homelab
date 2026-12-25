# Homelab

A fully open-source, GitOps-managed homelab — built as a learning project to explore NixOS, DevOps, and infrastructure-as-code.

## Why

This project exists to learn by doing. The goal is to build a full-featured homelab where **everything is defined in this repository** — from the operating system and its services down to the container deployments and monitoring dashboards. It's an ongoing experiment with NixOS, GitOps workflows, and modern DevOps tooling.

The repo is fully open source and designed to contain no secrets or attack surfaces. All sensitive credentials are encrypted at rest using [Agenix](https://github.com/ryantm/agenix) and decrypted only at deployment time by the target machines.

## Why this architecture?

This architecture is weird. I know. A pure NixOS architecture would have been cleaner and better documented in this repo. But I wanted to look at Proxmox for a long time and also not get rusty in the career-relevant skills like Docker.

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
| Monitoring (VictoriaMetrics/Grafana/Loki) | ✅ Done | [monitoring.md](docs/monitoring.md) |
| GPU Worker / AI Stack (llama-swap) | ✅ Done | [gpu-worker.md](docs/gpu-worker.md) |
| AI Agents (Antigravity, Hermes) | 🚧 Ongoing | [ai-agents.md](docs/ai-agents.md) |
| Services (Paperless, Grimmory, etc.) | 🚧 Ongoing | [services.md](docs/services.md) |
| Home Assistant | ✅ Done | [home-assistant.md](docs/home-assistant.md) |
| NAS & Media on `vault` | 🚧 Ongoing | [architecture.md](docs/architecture.md#storage-node) |
| Ingress & SSL (Caddy + Porkbun DNS) | ✅ Done | [architecture.md](docs/architecture.md#network) |
| Single Sign-On (Authelia OIDC & Proxy) | ✅ Done | [deployment.md](docs/deployment.md#single-sign-on-sso) |
| Scanner Service (HP ScanJet Pro 2600 f1) | ✅ Done | [scanner/README.md](storage-stack/scanner/README.md) |

## To-Do

This list contains only open tasks. Delete a task when it is complete. If the reason for a decision is important, add it to [Decisions](docs/architecture.md#decisions).

### Storage and Backup

- [ ] **Backup for `vault`:** ZeroByte includes only `services-node`. Examine each guest on `vault`, select the data to keep and set up a backup. Include Hindsight, Executor, Synapse and Garage.
- [ ] **NAS shares:** Specify the shares on `storage-node` and which of them are important. Then set up Samba and NFS.
- [ ] **NAS backup:** Copy the important shares to the 2 TB disk with restic and to Google Drive with ZeroByte.
- [ ] **Home Assistant backup:** Write the built-in backups to a NAS share.
- [ ] **Volume layout:** Specify where containers keep their configuration and data in the VMs. Include the backup strategy.
- [ ] **Media library:** Move it from the 2 TB disk to the 6 TB disk (`/mnt/data`). Only the host paths in `storage-stack/docker-compose.yml` change.
- [ ] **Old copies of `/mnt/data`:** Delete the copy on the SanDisk SSD (`/mnt/staging` on `services-node`) and the external archive. Do this when the new disk has operated without problems for some time.

### Services

- [ ] **Frigate:** Do a test of the Iris Xe passthrough on `phil`. Then disconnect the SanDisk SSD from `services-node` and install Frigate. Include Home Assistant, ntfy and Authelia. See the [plan](docs/architecture.md#frigate-node).
- [ ] **Pi-hole:** Deploy [Pi-hole](https://pi-hole.net/) to the `infra-stack`.
- [ ] **BamBuddy:** Deploy [BamBuddy](https://bambuddy.cool/index.html) to the `storage-stack`.
- [ ] **ComfyUI:** Deploy [ComfyUI](https://github.com/comfyanonymous/ComfyUI) on `gpu-worker` to make images.

### Agents

- [ ] **Hermes:** [Install Hermes](docs/ai-agents.md#install-hermes--planned) on `agent-node`. Connect it to Matrix, Hindsight, Executor and the Agent Browser.
- [ ] **Agent permissions:** List the maintenance jobs on `agent-node`. Specify which LAN services and credentials the agents can use.
- [ ] **Remove old data on `agent-node`:** Delete the user `hermes`, `/var/lib/hermes` and `~/.aws` of `stefan`.
- [ ] **`nuc`:** Set up Antigravity Remote Control.
- [ ] **Executor:**
    - [ ] [Complete the SSO setup](docs/ai-agents.md#complete-the-sso-setup).
    - [ ] Make one organization for each group of agents.
    - [ ] Let `kay` connect only to Executor and the necessary services.
    - [ ] Make an artifacts app with pre-signed uploads for the skill `publish-s3`.
- [ ] **Tag watcher:** Install [`kb-tag-watcher`](docs/ai-agents.md#tag-watcher--planned). First answer these questions:
    - [ ] Does `#agy` apply to one block or to the full note?
    - [ ] Does the result go in the note or in a linked note?
    - [ ] How does the watcher know that an instruction is complete? Options: a delay of 30 to 60 seconds, or `#agy` at the end.
    - [ ] Does it send a notification only for errors, or also when a task is complete?
    - [ ] Which model does it use, and can a tag such as `#agy-deep` change it?
- [ ] **Pilot:** Deploy [Pilot](https://pilot.quantflow.studio/) (`ghcr.io/qf-studio/pilot`) to the `agent-tools-stack`. It changes tickets into pull requests.
    - The plan: read GitHub issues with the label `pilot` and use the Claude subscription (`CLAUDE_CODE_OAUTH_TOKEN`). Put the UI (port 9090) behind Authelia and send `/metrics` to VictoriaMetrics.
    - [ ] Find a solution for the functions that must have an `ANTHROPIC_API_KEY`. There is no Gemini backend, only `opencode` with a Gemini API key.
    - [ ] Select a repository.

### AI Models

- [ ] **Qwen4:** Replace `qwen3.6-35b` with Qwen4. Change `NixOS/modules/llama-swap.nix`, `agent-tools-stack/docker-compose.yml` and [gpu-worker.md](docs/gpu-worker.md).
- [ ] **GLM-OCR on `vault`:** Measure GLM-OCR on the CPU with some real scans. If it is sufficiently fast, Paperless-GPT can operate when `gpu-worker` is off. Use the free RAM of `vault` for this test.
- [ ] **Hindsight model on `phil`:** Measure Gemma 4 E2B on the Iris Xe in `frigate-node`. Use llama.cpp with Vulkan, build b13642 or later, and set flash attention to off. This task depends on the passthrough test.
    - Values on `vault` at 4k tokens: 436 tokens/s to read and 13 tokens/s to write. At 15k tokens: 289 and 10.5 tokens/s.
    - Published values for the Iris Xe: approximately 1,170 and 20 tokens/s.
    - Make sure that `phil` has approximately 6 GB of free RAM. Make sure that long runs do not delay Frigate.

### Infrastructure

- [ ] **VM resources:** Compare the RAM of each guest with its real use. The first plan for `vault` uses 38 GB of 48 GB:

    | Guest | RAM |
    |---|---|
    | `agent-node` | 12 GB |
    | `agent-tools-node` | 12 GB |
    | `storage-node` | 6 GB |
    | `runner-node` | 6 GB |
    | Host | 2 GB |

- [ ] **New guests:** Make sure that each node has scrape targets, a Homepage tile and the necessary Caddy routes.
- [ ] **Docker rootless mode:** Find out if it is necessary and how it changes the permissions of volumes.
- [ ] **Idle power of `vault`:** The CPU package does not go below state C3. In the BIOS, open **Advanced → Platform Misc Configuration** and set the DMI ASPM entries to L1. Then make sure that `powertop` shows C6 or lower. This can save approximately 2 W.

## Repository Structure

```
homelab/
├── NixOS/                  # NixOS configurations (Flake & Comin)
│   ├── flake.nix           # Flake entry point
│   ├── common.nix          # Shared base config for all nodes
│   ├── nodes/              # Per-node configurations
│   ├── modules/            # Reusable NixOS modules
│   ├── secrets/            # Agenix-encrypted secret files (.age)
│   └── secrets.nix         # SSH key → secret file mappings
├── infra-stack/            # Ingress, SSO, dashboard and monitoring
├── services-stack/         # User applications
├── storage-stack/          # Media, files and scanner
├── agent-tools-stack/      # Services for the AI agents
├── work-tools-stack/       # Tools for work
├── frigate-stack/          # Cameras (planned)
├── docs/                   # Detailed documentation
├── .agents/                # Rules and skills for the AI agents
└── .github/workflows/      # CI/CD pipelines
```

## Documentation

| Document | Description |
|---|---|
| [Architecture](docs/architecture.md) | Hardware specs, networking, VM landscape, and service placement |
| [Proxmox Setup](docs/proxmox-setup.md) | Hypervisor configuration and VM provisioning baseline |
| [Deployment](docs/deployment.md) | NixOS provisioning (Comin), app deployment (Dockhand/Hawser), CI/CD, and commands |
| [Backup](docs/backup.md) | Backup strategy (ZeroByte, NAS copies) and recovery procedures |
| [AI Agents](docs/ai-agents.md) | AI agents, Matrix, Executor, and the services they use |
| [GPU Worker](docs/gpu-worker.md) | AI workstation provisioning and tooling |
| [Services](docs/services.md) | Catalog of user-facing homelab services |
| [Home Assistant](docs/home-assistant.md) | Smart home ecosystem and integrations |
| [Monitoring](docs/monitoring.md) | VictoriaMetrics, Grafana, Loki, and ntfy monitoring stack |
