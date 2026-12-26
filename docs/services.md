# Services

This document lists the applications for users. For the services that the agents use, see [ai-agents.md](ai-agents.md). For the rules that select a node, see [Workload Placement](architecture.md#workload-placement).

| Service | Node | Form | Status |
|---|---|---|---|
| [Paperless-ngx](https://docs.paperless-ngx.com/) | `services-node` | `services-stack` | ✅ |
| [Paperless-GPT](https://github.com/icereed/paperless-gpt) | `services-node` | `services-stack` | ✅ |
| [Grimmory](https://github.com/grimmory-tools/grimmory) | `services-node` | `services-stack` | ✅ |
| [ZeroByte](https://github.com/nicotsx/zerobyte) | `services-node` | `services-stack` | ✅ |
| Samba shares for new files | `services-node` | NixOS service | ✅ |
| [Jellyfin](https://jellyfin.org/) | `storage-node` | `storage-stack` | ✅ |
| [NextExplorer](https://github.com/nxzai/explorer) | `storage-node` | `storage-stack` | ✅ |
| [Scanner service](../storage-stack/scanner/README.md) | `storage-node` | `storage-stack` | ✅ |
| [BamBuddy](https://bambuddy.cool/index.html) | `storage-node` | `storage-stack` | 🔲 Planned |
| NAS shares (Samba, NFS) | `storage-node` | NixOS service | 🔲 Planned |
| [Home Assistant](home-assistant.md) | HAOS | Appliance VM | ✅ |
| [Frigate](architecture.md#frigate-node) | `frigate-node` | `frigate-stack` | 🔲 Planned |
| Artifact hosting ([Garage](ai-agents.md#garage)) | `agent-tools-node` | NixOS service | ✅ |
| [Matrix](ai-agents.md#matrix-homeserver) | `agent-tools-node` | `agent-tools-stack` | ✅ |
| [ntfy](monitoring.md#notifications) | `infra-node` | `infra-stack` | ✅ |
| [Pi-hole](https://pi-hole.net/) | `infra-node` | `infra-stack` | 🔲 Planned |
| [llama-swap](gpu-worker.md#llama-swap) | `gpu-worker` | NixOS service | ✅ |

## Paperless

`services-stack/paperless.compose.yml` contains Paperless-ngx and its containers:

| Container | Function |
|---|---|
| `db` | PostgreSQL database |
| `broker` | Redis, for the task queue |
| `gotenberg` | Converts HTML, Office and email files to PDF |
| `tika` | Reads text and metadata from files |
| `paperless-gpt` | Does OCR and adds tags and metadata with the models on `gpu-worker` |

Paperless gets documents from email and from the share `paperless-consume`. Paperless-ngx reads the text of digital documents itself. Thus only scanned documents must have OCR.

## Grimmory

`services-stack/docker-compose.yml` contains Grimmory and its MariaDB database (`grimmory-db`).

Make a copy of the database before you update Grimmory. The image has a fixed version for this reason.

## Shares for New Files

`services-node` has two Samba shares. WSDD shows them to clients on the LAN.

| Share | Directory | Use |
|---|---|---|
| `paperless-consume` | `/home/stefan/paperless-consume` | Paperless imports each file. The scanner writes to this share |
| `grimmory-bookdrop` | `/mnt/data/grimmory/bookdrop` | Grimmory imports each book |
