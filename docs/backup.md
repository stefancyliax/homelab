# Backup

This document describes which data has a backup and how to restore it.

## Backup Status

| Data | Backup |
|---|---|
| Configuration and documentation | This repository on GitHub |
| Data in `/mnt/data` on `services-node` | ZeroByte to Google Drive |
| Obsidian vault | `kb-git-backup` on `agent-node` pushes it to a GitHub repository [each day](ai-agents.md#scheduled-jobs) |
| Data on the guests of `vault` | None. 🔲 Planned, see the [README](../README.md#storage-and-backup) |
| Proxmox host configuration | Manual |
| Home Assistant | 🔲 Planned: its built-in backups on a NAS share |
| Important NAS shares | 🔲 Planned: a restic copy on the 2 TB disk and a copy on Google Drive |
| Media, Garage data | None. This data can be replaced |
| VM images | None. The repository can build each NixOS VM again |

## ZeroByte

[ZeroByte](https://github.com/nicotsx/zerobyte) is in the `services-stack`. It uses restic and rclone to send encrypted backups to Google Drive.

- Agenix writes the rclone configuration to `/etc/rclone/rclone.conf` on `services-node`. The secret is `rclone-conf.age`.
- ZeroByte has read-only access to `/mnt/data`.
- Each day at 02:00, `paperless-exporter` writes the Paperless database and documents to `/mnt/data/paperless/export`. A copy of a live database can be damaged, but this export is consistent.
- ZeroByte sends the result of each backup to the ntfy topic `homelab-backups`.

## Restore Application Data

> [!WARNING]
> There is no record of a test of this procedure.

1. Install restic and rclone on the node.
2. Configure the rclone remote with the data from `secrets/rclone-conf.age`.
3. Stop the containers that use the data.
4. Restore the data to an empty directory:
   ```bash
   restic -r rclone:gdrive:/homelab-backups restore latest --target /mnt/data/restore
   ```
5. Examine the paths in the directory. A snapshot can contain the full path, for example `/mnt/data/restore/mnt/data`.
6. Move the data to its correct location.
7. Delete the empty directory `/mnt/data/restore`.
8. Start the containers in Dockhand.

## Restore a NixOS VM

1. Do the procedure [Add a NixOS VM](deployment.md#add-a-nixos-vm). The node is already in the flake. Thus, in steps 4 and 5, only replace its host key in `secrets.nix`.
2. Restore the application data.

## Restore All Systems

1. Install Proxmox on the new hardware. See [proxmox-setup.md](proxmox-setup.md).
2. Install a NixOS VM and [make the template](deployment.md#make-the-vm-template).
3. Restore the NixOS VMs. Start with `infra-node`, because the other nodes use its services.
4. Restore the application data.
5. Make sure that all services operate and that the data is complete.
