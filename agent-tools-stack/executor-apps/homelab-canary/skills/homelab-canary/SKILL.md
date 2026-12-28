---
name: homelab-canary
description: Run live NixOS canary tests on canary-node (VMID 104 on vault, 10.1.23.208) using Proxmox lifecycle tools, snapshot rollback, Comin metrics, cAdvisor checks, and canary-health verification.
---

# Homelab Canary Test Runbook

Use this skill to test a NixOS commit on the on-demand `canary-node` VM (`10.1.23.208`, VMID `104` on `vault`).

## Prerequisites

- Ensure `origin/testing-canary-node` does not exist until the pre-test snapshot is complete.
- The `Proxmox Vault Canary` account is linked in `Executor` with ACLs restricted to `/vms/104`.
- `canary-node` runs a `45`-minute auto-shutdown timer as a safety net.

## Step-by-Step Procedure

1. **Check VM state and stale snapshots.**
   - Call `vmStatus` and `listSnapshots`.
   - If a leftover `pre-canary` snapshot exists from a crashed run, call `rollbackSnapshot({ snapname: "pre-canary" })` first, then `deleteSnapshot({ snapname: "pre-canary" })`. This restores the known-good disk state before starting a new baseline.
2. **Start `canary-node` and wait for `main` baseline readiness.**
   - Call `startVm({ waitForComin: true, timeoutSeconds: 90 })`.
   - If `pending` is true, wait briefly and call `cominStatus` until `reachable` is true.
   - Call `waitCominCommit` with the current `origin/main` SHA so `canary-node` syncs `main` first.
3. **Create a temporary pre-test snapshot.**
   - Call `createSnapshot({ snapname: "pre-canary" })`.
   - Push the target commit to `origin/testing-canary-node` only after `createSnapshot` succeeds.
4. **Wait for `Comin` to deploy the target commit.**
   - Call `waitCominCommit({ expectedCommit: "<target-sha>", timeoutSeconds: 60 })`.
   - If `state` is `"pending"`, repeat `waitCominCommit` up to `10` times (about `10` minutes total).
   - If `state` is `"failed"`, record `failureStage` and jump to **Failure Diagnosis** before cleanup.
5. **Verify synthetic workloads before reboot.**
   - Call `verifyCanaryHealth({ expectedCommit: "<target-sha>" })`. It automatically retries transient startup checks for up to `45` seconds (`Comin` self-restarts and `cAdvisor`'s `15`-second housekeeping cycle).
   - Confirm `systemd`, core units, `Agenix`, `canary-probe`, `cAdvisor`, `Garage`, `Samba`, and `Avahi` all pass.
6. **Run the kernel reboot test when needed.**
   - Read `needToReboot` from `verifyCanaryHealth` (it compares `/run/booted-system` and `/run/current-system`; do not use `comin.needToReboot`).
   - If `needToReboot` is `true`, call `rebootVm({ timeoutSeconds: 100 })`.
   - If `rebootVm` returns `pending: true`, call `verifyCanaryHealth({ expectedCommit: "<target-sha>", settleTimeoutSeconds: 60 })` to wait for boot completion and confirm `bootId` differs from `oldBootId` and `needToReboot` is `false`.
   - Otherwise confirm `rebooted` is `true` and `newBootId` differs from `oldBootId`, then call `verifyCanaryHealth({ expectedCommit: "<target-sha>" })` again after reboot.
7. **Inspect `Loki` logs for anomalies.**
   - Query `homelab-logs` (`queryLogs` with `host: "canary-node"`, `since: "30m"`, `severity: "error_or_warning"`) to catch hidden service errors or warnings (use `severity: "all"` on failing units when diagnosing a failure).
8. **Always run cleanup (on both pass and failure).**
   - Call `rollbackSnapshot({ snapname: "pre-canary" })`.
   - Call `deleteSnapshot({ snapname: "pre-canary" })`.
   - Call `shutdownVm({ timeoutSeconds: 90, forceStopOnTimeout: true })`.
   - Call `vmStatus` and verify `status` is `"stopped"`.

## Failure Diagnosis

When `Comin` or `verifyCanaryHealth` fails:

1. Query `homelab-logs` with `host: "canary-node"` and `since: "30m"` for `comin.service`, failed units, or container errors.
2. Record the exact error lines, failed check names, kernel version, and `bootId`.
3. Complete **Step 8 (Cleanup)** before returning your diagnosis.
