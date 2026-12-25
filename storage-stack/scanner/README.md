# Scanner Service

This container controls an HP ScanJet Pro 2600 f1. When you put paper in the document feeder, it scans the pages and sends a PDF to Paperless-ngx.

## Operation

1. `ipp-usb` connects to the scanner through USB. It supplies the eSCL protocol at `http://localhost:60000/eSCL`.
2. `scripts/adf-monitor.sh` reads the status of the document feeder continuously.
3. When there is paper in the feeder, the script waits for `ADF_LOAD_DELAY` seconds. Then it starts `scripts/scan.sh`.
4. `scan.sh` scans all pages with `sane-airscan` and makes one PDF with `img2pdf`.
5. The script copies the PDF to `/output` with a temporary name and then renames it. Thus Paperless does not read an incomplete file.

If the scanner was off or in sleep mode, `adf-monitor.sh` starts `ipp-usb` again when the scanner is available.

If the share is not available, the script reports that the scan failed.

## Commands

```bash
docker exec scanner scanner-status   # shows the USB, SANE and mode status
docker exec scanner toggle-color     # changes between color and gray
docker exec scanner toggle-duplex    # changes between one side and two sides
docker exec scanner scan-flatbed     # scans one page from the glass
```

## Deployment

The service is in the [`storage-stack`](../docker-compose.yml) on `storage-node`. The deployment builds the image from this directory.

- **USB:** `vault` passes the scanner through to the VM. See [proxmox-setup.md](../../docs/proxmox-setup.md#usb-passthrough). The container gets all of `/dev/bus/usb`, because the address of the scanner can change.
- **Output:** `storage-node` mounts the share `paperless-consume` of `services-node` at `/mnt/paperless-consume`. The mount occurs at the first access. Thus the container must use `rslave`, or it does not see the share.

## Find a Fault

On `storage-node`, run these commands in this sequence:

```bash
grep -H . /sys/bus/usb/devices/*/idVendor | grep 03f0   # the VM has the scanner
findmnt /mnt/paperless-consume                          # the share is mounted
docker exec scanner scanner-status                      # the container finds the scanner
docker logs scanner                                     # the scan log
```
