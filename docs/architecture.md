# Architecture

This document describes the hardware, the network and the location of each service. This repository is the only source of truth for the nodes and the containers. See [deployment.md](deployment.md).

## Hardware

| Host | Function | CPU | GPU | RAM |
|---|---|---|---|---|
| `phil` | Proxmox host: control plane and light applications | Intel Core i5-1235U | Iris Xe (80 EU), 🔲 planned for `frigate-node` | 32 GB |
| `vault` | Proxmox host: storage, media, builds and agents | Intel Core i5-12600K | UHD 770 (32 EU), used by `storage-node` | 48 GB |
| `gpu-worker` | AI inference. On only when necessary. See [gpu-worker.md](gpu-worker.md) | Desktop CPU | Nvidia RTX 5060 Ti 16 GB | – |
| `nuc` | Development. Can be off | Intel Core i3-8109U | Iris Plus 655 | 16 GB |

For the disks of the Proxmox hosts, see [proxmox-setup.md](proxmox-setup.md#storage).

### `nuc`

- `nuc` is a physical NixOS node with Claude Code and git. 🔲 Planned: Antigravity Remote Control.
- Use Ethernet only. USB 3 interference stopped the Wi-Fi connection. Wi-Fi and Ethernet in the same subnet also caused routing errors.
- A webcam and an ESP32 are connected through USB. `stefan` is in the `video` and `dialout` groups and can use them without sudo.

To install the node, see [deployment.md](deployment.md#install-nuc).

## Network

| Item | Solution |
|---|---|
| DHCP and local DNS | Unifi |
| IoT devices | Isolated VLAN |
| Remote access | Tailscale with MagicDNS |
| Public access | None. The WAN router does not forward ports |
| TLS | Caddy on `infra-node`, with a wildcard certificate from the Porkbun DNS-01 challenge |

### DNS

All services use the domain `*.home.stefancyliax.de`. Two A records point to Caddy at `10.1.23.184`:

- The public record at Porkbun. All clients on the LAN and on Tailscale can use it.
- The local record in Unifi. It is optional and gives faster answers on the LAN.

The public record contains a private address on purpose. Clients that are not on the LAN or Tailscale cannot connect to it.

### Tailscale

`infra-node` is the Tailscale subnet router. The NixOS configuration sets IP forwarding and the Tailscale service. After the first deployment, advertise the subnet:

1. On `infra-node`, run this command:
   ```bash
   sudo tailscale up --advertise-routes=10.1.23.0/24
   ```
2. In the Tailscale admin console, open the route settings of `infra-node`.
3. Set the subnet route to on.

## Guests

All guests are VMs. All of them operate, but some planned functions are not installed.

| Guest | Host | Address | Function |
|---|---|---|---|
| [`infra-node`](#infra-node) | `phil` | `10.1.23.184` | Ingress, SSO, monitoring, deployment |
| [`services-node`](#services-node) | `phil` | `10.1.23.224` | User applications |
| [`work-tools-node`](#work-tools-node) | `phil` | `10.1.23.47` | Tools for work |
| [`frigate-node`](#frigate-node) | `phil` | `10.1.23.122` | 🔲 Frigate |
| HAOS | `phil` | `10.1.23.162` | [Home Assistant](home-assistant.md) |
| Proxmox Datacenter Manager | `phil` | `10.1.23.115` | [One view of the two hosts](proxmox-setup.md#hosts) |
| [`storage-node`](#storage-node) | `vault` | `10.1.23.65` | Files, media, scanner |
| [`agent-tools-node`](#agent-tools-node) | `vault` | `10.1.23.12` | Services for the agents |
| [`agent-node`](#agent-node) | `vault` | `10.1.23.34` | AI agents |
| [`runner-node`](#runner-node) | `vault` | `10.1.23.16` | GitHub Actions runner |

HAOS and Proxmox Datacenter Manager are appliances. The other guests are NixOS VMs that Comin updates.

## Workload Placement

**Host:**

- Put control functions and light applications on `phil`. Frigate also goes on `phil`, because its iGPU is better for detection.
- Put a workload on `vault` if it must have the HDDs, much CPU time or a device that is connected to `vault`.
- Keep approximately 10 GB of RAM on `vault` free for experiments.

**Form:**

| Form | Use |
|---|---|
| Docker Compose in a NixOS VM | The default for all software with a container image |
| Native NixOS service | Software that uses the OS, the disks or the hardware directly. Examples: Samba, Garage, llama-swap |
| Appliance VM | Software that has its own OS. Not in GitOps, thus use as few as possible |
| Proxmox CT | Only if iGPU passthrough to a VM fails. Do not run Docker in a CT |

## Nodes

### `infra-node`

This node has the basic services. They must continue to operate when the applications fail.

| Service | Form |
|---|---|
| [Dockhand](https://github.com/nicotsx/dockhand) | NixOS OCI container, thus it does not depend on Docker Compose |
| Tailscale subnet router | NixOS service |
| Caddy, [Authelia](deployment.md#single-sign-on-sso), [Homepage](https://gethomepage.dev/) | `infra-stack` |
| VictoriaMetrics, Grafana, Loki, ntfy | `infra-stack`. See [monitoring.md](monitoring.md) |

Homepage is a static page of links. It does not use API widgets.

### `services-node`

This node has the user applications: Paperless, Grimmory and ZeroByte. It also has two Samba shares. See [services.md](services.md).

### `runner-node`

This node does the GitHub Actions jobs. It is a VM and not a CT, because it runs workflow code. See [deployment.md](deployment.md#self-hosted-runner).

### `storage-node`

The UHD 770 and the three HDDs are passed through to this node. Jellyfin must have the disks and the iGPU, thus storage and media are on the same VM.

| Service | Form |
|---|---|
| [Jellyfin](https://jellyfin.org/) | `storage-stack`, with QuickSync. Its media is in `/mnt/backup/media` at this time |
| [NextExplorer](https://github.com/nxzai/explorer) | `storage-stack`. Shows `/mnt/data` and the media |
| [Scanner service](../storage-stack/scanner/README.md) | `storage-stack` |
| 🔲 Samba and NFS shares | NixOS service |
| 🔲 [BamBuddy](https://bambuddy.cool/index.html) | `storage-stack` |

| Disk | Mount point | Filesystem | Content |
|---|---|---|---|
| 6 TB | `/mnt/data` | btrfs | Media and general shares |
| 2 TB | `/mnt/backup` | btrfs | Local backup of important shares. Also the media library at this time |
| 1 TB | `/mnt/scratch` | XFS | Temporary data |

A scrub of the btrfs disks occurs each month. The btrfs checksums show which file is damaged, thus you can restore that file.

### `agent-tools-node`

This node has the services that the agents use. See [ai-agents.md](ai-agents.md).

| Service | Form | Port |
|---|---|---|
| [Hindsight](ai-agents.md#hindsight) | `agent-tools-stack` | 9999 (UI), 8888 (API) |
| [Speaches](ai-agents.md#speaches) | `agent-tools-stack` | 8000 |
| [Synapse](ai-agents.md#matrix-homeserver) | `agent-tools-stack` | 8008 |
| [Executor](ai-agents.md#executor) | `agent-tools-stack` | 4400 |
| [Agent Browser](ai-agents.md#agent-browser) | `agent-tools-stack` | 3010 (UI) |
| [Garage](ai-agents.md#garage) | NixOS service (`modules/garage.nix`) | 3900 (S3), 3902 (web) |
| 🔲 Pilot | `agent-tools-stack` | – |

### `agent-node`

This node has the AI agents and the Obsidian vault. It has no desktop. See [ai-agents.md](ai-agents.md).

### `work-tools-node`

This node has a second [Hindsight](https://github.com/vectorize-io/hindsight) instance for work (`work-tools-stack`). It does not share data with the private instance on `vault`.

- UI: `hindsight-work.home.stefancyliax.de` (behind Authelia)
- API: `hindsight-work-api.home.stefancyliax.de`. Agents connect directly to `10.1.23.47:8888`.
- The instance uses the models on `agent-tools-node`. It operates only when `vault` is on.

### `frigate-node`

The VM operates, but [Frigate](https://frigate.video/) is not installed. 🔲 Plan:

- **iGPU:** Pass the Iris Xe through for video decoding and OpenVINO detection. Set memory ballooning to off.
- **Storage:** Pass the 512 GB SanDisk SSD through for the recordings.
- **Network:** Add a second NIC on the IoT VLAN for the cameras.
- **Scope:** Use one or two cameras. Keep recordings of events and only a short continuous recording. Each 1 Mbit/s of continuous video uses approximately 11 GB each day.

## Decisions

| Decision | Reason |
|---|---|
| Proxmox and Docker, not only NixOS | A pure NixOS design is cleaner. This design also gives practice with Proxmox and Docker |
| No Proxmox cluster | A cluster of two nodes loses quorum when one node is off |
| No Proxmox Backup Server | The repository can build each NixOS VM again. Only the data must have a backup |
| NixOS on `storage-node`, not Unraid | Parity uses the 6 TB disk and leaves only 3 TB for data |
| HDDs without parity | Important shares get a backup. Media can be downloaded again |
| XFS for Garage | Garage makes its own checksums and recommends XFS |
| Frigate in its own VM | Frigate does not officially support LXC. Passthrough problems do not affect other applications |
| Agent browser on `agent-tools-node` | `agent-node` stays without a desktop. Many sites block headless browsers |
| No Authelia for artifacts | Artifacts are open to the LAN and Tailscale on purpose |
| ntfy on this network, not ntfy.sh | ntfy.sh permits only 250 messages each day |
| ntfy, not Gotify | Gotify does not support UnifiedPush |
| NextExplorer, not Nextcloud or Seafile | NextExplorer is sufficient for file access |
| `gpu-worker` without a desktop | The node is only for AI inference |
| Paperless-GPT, not Paperless-AI | Paperless-AI did not give sufficient benefit |
| Whisper, not Parakeet, for speech-to-text | Parakeet gave empty text for short German messages |
