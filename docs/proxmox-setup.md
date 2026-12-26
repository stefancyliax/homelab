# Proxmox Setup

This document describes the configuration of the Proxmox hosts. This configuration is manual and is not in GitOps. For the hardware and the list of VMs, see [architecture.md](architecture.md).

## Hosts

`phil` and `vault` are independent hosts, not a cluster. [Proxmox Datacenter Manager](https://pdm.proxmox.com/docs/) (PDM) shows the two hosts in one view and can migrate guests between them. PDM is a VM on `phil`. Its address is `https://proxmox.home.stefancyliax.de`.

## Storage

No host has redundancy, and no storage has the content type `backup`.

### `phil`

| Disk | Use |
|---|---|
| Boot SSD | Proxmox, `local` (ISOs, templates) and `local-lvm` (all VM disks) |
| Samsung 860 EVO 500 GB | Passed through to `services-node` (`scsi1`), ext4, at `/mnt/data` |
| SanDisk Ultra 3D 512 GB | 🔲 For `frigate-node`. At this time it is connected to `services-node` (`scsi2`) and contains an old copy of `/mnt/data` |

`services-node` mounts `/mnt/data` by its filesystem UUID.

### `vault`

| Disk | Use |
|---|---|
| NVMe SSD | Proxmox, `local` (100 GB) and `local-lvm` (approximately 400 GB, all VM disks) |
| SATA SSD | Passed through to `agent-tools-node`, XFS, label `garage-data`, at `/mnt/garage` |
| 6 TB HDD | Passed through to `storage-node`, btrfs, label `data`, at `/mnt/data` |
| 2 TB HDD | Passed through to `storage-node`, btrfs, label `backup`, at `/mnt/backup` |
| 1 TB HDD | Passed through to `storage-node`, XFS, label `scratch`, at `/mnt/scratch` |

The installer option `maxroot` sets the size of `local`. The disks are passed through one at a time, not with the SATA controller. Thus they can go to different VMs.

### Pass a Disk Through

The guest mounts the disk by its label, thus the NixOS configuration does not contain the disk ID.

**CAUTION:** The format command in step 4 deletes all data on the disk. Make sure that the device name is correct.

1. On the host, find the disk:
   ```bash
   ls -l /dev/disk/by-id/ | grep -v part
   ```
2. Connect the disk to the VM. Use the first command for an SSD and the second command for an HDD.
   ```bash
   qm set <vmid> --scsi1 /dev/disk/by-id/ata-<model>_<serial>,discard=on,ssd=1,backup=0
   qm set <vmid> --scsi1 /dev/disk/by-id/ata-<model>_<serial>,backup=0,iothread=1,serial=<serial>
   ```
3. In the guest, find the device. The `serial` option makes the disk easy to identify.
   ```bash
   lsblk -o NAME,SIZE,SERIAL
   ```
4. In the guest, format the disk one time. Use the command for the applicable filesystem.
   ```bash
   nix shell nixpkgs#xfsprogs -c sudo mkfs.xfs -L garage-data /dev/sdX
   sudo wipefs -a /dev/sdX && sudo nix shell nixpkgs#btrfs-progs -c mkfs.btrfs -L backup /dev/sdX
   ```

Proxmox cannot make a snapshot of a disk that is passed through. To make a snapshot of the VM, exclude that disk.

### HDD Spin-Down

The three HDDs stop after 20 minutes without I/O. A guest cannot stop them, because it sees only a virtual disk. The timers of the drives (`hdparm -S`) also did not operate correctly. Thus [`hd-idle`](https://github.com/adelolmo/hd-idle) on `vault` stops the disks. Its configuration is in `/etc/default/hd-idle`:

```bash
HD_IDLE_OPTS="-i 0 -a /dev/disk/by-id/ata-<model>_<serial> -i 1200 -c ata ..."
```

The first `-i 0` disables `hd-idle` for all disks that are not in the list.

To see the status of a drive without a start of the drive, run `hdparm -C /dev/sdX`.

Two programs can prevent the spin-down:

- **node_exporter:** A temperature reading can reset the timer of the drive. Thus node_exporter on `vault` ignores the SATA drives. See [monitoring.md](monitoring.md#proxmox-hosts).
- **`smartd`:** Set `-n standby` in `/etc/smartd.conf`. Then `smartd` ignores drives that do not turn.

## iGPU Passthrough

| Host | iGPU | VM | Status |
|---|---|---|---|
| `vault` | UHD 770 | `storage-node` (VM 891), for Jellyfin | ✅ Operates |
| `phil` | Iris Xe | `frigate-node`, for Frigate | 🔲 The guest is ready, the host is not |

Only one VM can use the iGPU, and the host loses its local console. If passthrough fails on `phil`, use a CT with `/dev/dri` from the host.

These steps are for `vault`. On `phil`, use the device ID of that host.

### Host

**CAUTION:** Do not do this procedure while you need the guests. The restart stops all of them.

1. In the BIOS, enable VT-d (**Advanced → System Agent (SA) Configuration**).
2. Set the kernel command line in `/etc/default/grub`. The last parameter prevents the host from using the iGPU for its console.
   ```
   GRUB_CMDLINE_LINUX_DEFAULT="quiet intel_iommu=on iommu=pt initcall_blacklist=sysfb_init"
   ```
3. Run `update-grub`. `vault` uses GRUB, thus `/etc/kernel/cmdline` has no effect.
4. Add these modules to `/etc/modules`:
   ```
   vfio
   vfio_iommu_type1
   vfio_pci
   ```
5. Find the device ID with `lspci -nn -s 00:02.0`. The ID of the UHD 770 is `8086:4680`.
6. Write these lines to `/etc/modprobe.d/vfio.conf`:
   ```
   options vfio-pci ids=8086:4680
   softdep i915 pre: vfio-pci
   blacklist i915
   ```
7. Run `update-initramfs -u -k all`.
8. Restart the host.
9. Make sure that the output shows `IOMMU enabled` and `Kernel driver in use: vfio-pci`:
   ```bash
   dmesg | grep -e DMAR -e IOMMU
   lspci -nnk -s 00:02.0
   ```

### VM

The VM must use OVMF and `q35`. Memory ballooning must be off. The Proxmox console of the VM continues to operate.

```bash
qm set <vmid> --hostpci0 0000:00:02.0,pcie=1 --balloon 0
qm shutdown <vmid> && qm start <vmid>
```

A restart from inside the guest does not add the device.

### Guest

The guests import `modules/intel-igpu.nix`. It contains the firmware, the VAAPI driver and the test tools. Do a test with these commands:

```bash
lspci -nnk | grep -A3 VGA                          # second VGA device with the driver i915
ls /dev/dri                                        # card0 (virtual), card1 and renderD128 (iGPU)
sudo dmesg | grep -i -E "i915|guc|huc"             # firmware without errors
vainfo --display drm --device /dev/dri/renderD128  # profiles for H.264, HEVC and AV1
sudo intel_gpu_top                                 # load during a transcode
```

These messages in `dmesg` are usual, because no display is connected:

- `Failed to find VBIOS tables (VBT)`
- `ROM ... can't assign`
- `Cannot find any crtc or sizes`

### Remove the Passthrough

**CAUTION:** Do not do this procedure while you need the guests. The restart stops all of them.

1. Run `qm set <vmid> --delete hostpci0`.
2. Delete `/etc/modprobe.d/vfio.conf`.
3. Remove `intel_iommu=on`, `iommu=pt` and `initcall_blacklist=sysfb_init` from the kernel command line.
4. Run `update-grub`.
5. Run `update-initramfs -u -k all`.
6. Restart the host.

## USB Passthrough

The HP ScanJet Pro 2600 f1 is connected to `vault` and passed through to `storage-node` (VM 891). The configuration uses the vendor and product ID, thus you can use all USB ports:

```bash
lsusb | grep 03f0                 # 03f0:6105 HP ScanJet Pro 2600 f1
qm set 891 --usb0 host=03f0:6105
```

A restart of the VM is not necessary. If the scanner is off, QEMU connects it when it starts. To use a specified port instead, set `host=<bus>-<port>` from `lsusb -t`.

## Networks

The hosts use the bridge `vmbr0`. A VM that must have access to IoT devices, for example HAOS, is connected to the IoT VLAN. Unifi controls the VLAN.

## Settings for New VMs

| Setting | Value | Reason |
|---|---|---|
| CPU type | `host` | Better performance. Live migration to a different CPU architecture is not possible |
| QEMU guest agent | On | `common.nix` contains the guest part |
| Firmware | OVMF, `q35`, EFI disk on `local-lvm` | Set "Pre-Enroll keys" to off, because Secure Boot rejects systemd-boot |

The NixOS template (`nodes/nixos-base/`) has these settings. Some older VMs use SeaBIOS and GRUB. A migration of these VMs is not planned.

## Notifications

The two hosts send all events to the [ntfy](monitoring.md#notifications) topic `homelab-system`. Set this in **Datacenter → Notifications**:

1. Select **Targets → Add → Webhook** and set these values:

   | Field | Value |
   |---|---|
   | Name | `ntfy` |
   | Method | `POST` |
   | URL | `http://10.1.23.184:2586/homelab-system` |
   | Body | `{{ message }}` |
   | Header `Title` | `{{ title }}` |
   | Header `Tags` | `computer` |
   | Header `Markdown` | `yes` |

2. Select **Matchers → Add**. Use the name `ntfy-all` and the target `ntfy`. Do not add rules, thus the matcher accepts all events.
3. Click **Test** in the target. Make sure that you get a message.

Do not set the header `Priority` to `{{ severity }}`. ntfy does not know the Proxmox values and gives the error `400 Bad Request`.
