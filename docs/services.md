# Services

This document describes the user-facing services and applications that the homelab provides. Services are deployed as Docker containers via the `services-stack/` Docker Compose files, orchestrated by Dockhand/Hawser (see [deployment.md](deployment.md)).

Some services run on dedicated VMs or specialized hardware — these are noted below. For why a service is Docker, a native NixOS service or its own VM, see [Workload Placement](architecture.md#workload-placement).

## Services

| Service | Type | Status |
|---|---|---|
| [Home Assistant](https://www.home-assistant.io/) | Dedicated HAOS VM | ✅ Running |
| [ntfy](https://ntfy.sh/) | Docker Compose (`infra-stack`) | ✅ Functional |
| [Pi-hole](https://pi-hole.net/) | Docker Compose (`infra-stack`) | 🔲 Planned |
| [ZeroByte](https://github.com/nicotsx/zerobyte) | Docker Compose (`services-stack`) | ✅ Functional |
| [Paperless-ngx](https://docs.paperless-ngx.com/) | Docker Compose (`services-stack`) | ✅ Functional |
| Samba & WSDD | Native NixOS service (`services-node`) | ✅ Functional |
| [Jellyfin](https://jellyfin.org/) | Docker Compose (`storage-stack`, `storage-node` on `vault`) | ✅ Running |
| [Frigate](https://frigate.video/) | Docker Compose (`frigate-stack`, `frigate-node` on `phil`) | 🔲 Planned |
| NAS shares (Samba) | Native NixOS service (`storage-node`) | ✅ Running |
| [Garage](https://garagehq.deuxfleurs.fr/) S3 | Native NixOS service (`agent-tools-node`) | ✅ Running |
| Artifact hosting (Claude/Gemini) | Garage website bucket (`agent-tools-node`) + Caddy route | ✅ Running |
| [Proxmox Datacenter Manager](https://pdm.proxmox.com/docs/) | Appliance VM (`phil`) | ✅ Running |
| Scanner service (HP ScanJet Pro 2600 f1) | Docker Compose (`storage-stack`, `storage-node` on `vault`) | ✅ Functional |
| ~~[n8n](https://n8n.io/)~~ | Docker Compose (`services-stack`) | ❌ Removed |
| ~~[NocoDB](https://nocodb.com/)~~ | Docker Compose (`agent-tools-stack`, `agent-tools-node` on `vault`) | ❌ Removed |
| ~~[Stirling PDF](https://github.com/Stirling-Tools/Stirling-PDF)~~ | Docker Compose (`services-stack`) | ❌ Dropped |
| [Grimmory](https://github.com/grimmory-tools/grimmory) | Docker Compose (`services-stack`) | ✅ Functional |
| ~~[Open-WebUI](https://github.com/open-webui/open-webui)~~ | Docker Compose (`agent-tools-stack`, `agent-tools-node` on `vault`) | ❌ Removed |
| ~~[ESPHome](https://esphome.io/)~~ | ~~Docker Compose (`services-stack`)~~ | ❌ Dropped |
| ~~[Tududi](https://github.com/chrisvel/tududi)~~ | Docker Compose (`services-stack`) | ❌ Dropped |
| [BamBuddy](https://bambuddy.cool/index.html) | Docker Compose (`storage-stack`, `storage-node` on `vault`) | 🔲 Planned |
| ~~[Paperless-AI](https://github.com/clusterzx/paperless-ai)~~ | Docker Compose (`services-stack`) | ❌ Dropped |
| [Paperless-GPT](https://github.com/icereed/paperless-gpt) | Docker Compose (`services-stack`) | ✅ Functional |
| [NextExplorer](https://github.com/nxzai/explorer) | Docker Compose (`storage-stack`, `storage-node` on `vault`) | ✅ Running |
| ~~[Ollama](https://ollama.com/)~~ | ~~Dedicated NixOS VM (`ollama-node`)~~ | ❌ Deprecated |
| [llama-swap](https://github.com/mostlygeek/llama-swap) | Native NixOS service (`gpu-worker`) | ✅ Functional |
| [Speaches (STT, Whisper large-v3-turbo)](https://github.com/speaches-ai/speaches) | Docker Compose (`agent-tools-stack`, `agent-tools-node` on `vault`) | ✅ Running |
| ~~[Kestra](https://kestra.io/)~~ | Docker Compose (`services-stack`) | ❌ Removed |
| [Hindsight](https://github.com/vectorize-io/hindsight) | Docker Compose (`agent-tools-stack`, `agent-tools-node` on `vault`) | ✅ Running |
| [Hindsight](https://github.com/vectorize-io/hindsight) (work instance) | Docker Compose (`work-tools-stack`, `work-tools-node` on `phil`) | 🚧 Deployed |
| [Synapse](https://github.com/element-hq/synapse) (Matrix) | Docker Compose (`agent-tools-stack`, `agent-tools-node` on `vault`) | ✅ Running |
| pilot | To be defined (`agent-tools-node`) | 🔲 Planned |
| [Executor](https://executor.sh/) (MCP gateway) | Docker Compose (`agent-tools-stack`, `agent-tools-node` on `vault`) | ✅ Running |
| Agent Browser ([LinuxServer Chromium](https://docs.linuxserver.io/images/docker-chromium/) + [Playwright MCP](https://github.com/microsoft/playwright-mcp)) | Docker Compose (`agent-tools-stack`, `agent-tools-node` on `vault`) | ✅ Running |
| Embedding Service (`google/embeddinggemma-2`) | Docker Compose (`agent-tools-stack`, `agent-tools-node` on `vault`) | ✅ Running |
| Extraction SLM (Gemma 4 E2B) | Docker Compose (`agent-tools-stack`, `agent-tools-node` on `vault`) | ✅ Running |
| ~~Hermes Chat~~ | ~~Native service (`hermes-node`)~~ | ❌ Removed — `hermes-node` retired; Hermes on `agent-node` still planned (upstream install as user `kay`, Nous Portal) |
| [nvtop](https://github.com/Syllo/nvtop) | Native NixOS package (`gpu-worker`) | ✅ Deployed |

### Supporting Infrastructure & Databases

Several application workloads are supported by dedicated background containers:

| Container | Stack | Purpose |
|---|---|---|
| `postgres` (v18) | `services-stack` (`paperless.compose.yml`) | Relational database for Paperless-ngx |
| `redis` (v8) | `services-stack` (`paperless.compose.yml`) | Message broker and task caching for Paperless celery workers |
| `gotenberg` (v8.25) | `services-stack` (`paperless.compose.yml`) | Document conversion engine (HTML, Office, EML to PDF) |
| `tika` | `services-stack` (`paperless.compose.yml`) | Apache Tika text & metadata extraction engine |
| `grimmory-db` (MariaDB) | `services-stack` (`docker-compose.yml`) | Backend SQL database for Grimmory |

### File Sharing & Ingestion

The `services-node` runs declarative **Samba (SMB)** and **WSDD** services to expose ingestion directories directly to local network clients (macOS, Windows, mobile):
- **`paperless-consume`**: Mounted to `/home/stefan/paperless-consume`, automatically ingested by Paperless-ngx. `storage-node` mounts this share at `/mnt/paperless-consume` as the output directory of the scanner service.
- **`grimmory-bookdrop`**: Mounted to `/mnt/data/grimmory/bookdrop`, for dropping digital books directly into Grimmory.

The general file shares are on `storage-node` (`10.1.23.65`), declared in `NixOS/modules/nas-shares.nix` and announced over mDNS. Every share needs a login:

| Share | Access | Path |
|---|---|---|
| `<username>` | Private, only that user | `/mnt/data/users/<username>` |
| `shared` | `family` group, read and write | `/mnt/data/shared` |
| `media` | `family` group read-only, `stefan` writes | `/mnt/data/media` |
| `ha-backups` | Only `homeassistant` | `/mnt/data/ha-backups` |
| `scratch` | Only `stefan`; not backed up | `/mnt/scratch` |

SMB only, no NFS: it works on macOS, Linux, Windows and Android and has a login per user. To add a person, add them to `people` in the module, deploy, then set their share password once on the node with `sudo smbpasswd -a <username>`. NextExplorer reads the disk directly, bypassing the Samba logins, so it only gets `shared` and `media`.

### Paperless AI Integrations

> [!NOTE]
> **Paperless-GPT** is the sole active AI document processor running alongside Paperless-ngx. It handles document parsing, tagging, and metadata extraction via the `gpu-worker`'s llama-swap backend.
>
> **Paperless-AI** has been dropped — it did not provide enough additional benefit to justify running alongside Paperless-GPT.

See [home-assistant.md](home-assistant.md) for the full Home Assistant ecosystem details.
