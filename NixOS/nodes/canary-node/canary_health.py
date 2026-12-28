#!/usr/bin/env python3
"""Read-only HTTP health probe for canary-node synthetic workloads.

Exposes GET /health on port 18081 so Executor's homelab-canary app can verify
base OS units, Agenix mounts, the OCI bind-mount probe, Garage, Samba, and
Avahi without requiring SSH access.
"""

from __future__ import annotations

import json
import os
import subprocess
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

LISTEN_HOST = os.environ.get("CANARY_HEALTH_HOST", "0.0.0.0")
LISTEN_PORT = int(os.environ.get("CANARY_HEALTH_PORT", "18081"))
EXPECT_CANARY_SECRET = os.environ.get("EXPECT_CANARY_SECRET", "0") == "1"
EXPECT_GARAGE_SECRET = os.environ.get("EXPECT_GARAGE_SECRET", "0") == "1"
CANARY_SECRET_PATH = Path(os.environ.get("CANARY_SECRET_PATH", "/run/agenix/canary-secret"))
GARAGE_SECRET_PATH = Path(
    os.environ.get("GARAGE_SECRET_PATH", "/run/agenix/canary-garage-rpc-secret")
)
OCI_PROBE_URL = os.environ.get("OCI_PROBE_URL", "http://127.0.0.1:18080/health")
GARAGE_HEALTH_URL = os.environ.get("GARAGE_HEALTH_URL", "http://127.0.0.1:3903/health")

CORE_UNITS = (
    "comin.service",
    "docker.service",
    "cadvisor.service",
    "alloy.service",
    "sshd.service",
    "prometheus-node-exporter.service",
    "samba-smbd.service",
    "avahi-daemon.service",
)


def run_cmd(args: list[str], timeout: float = 10.0) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            args,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except Exception as exc:
        return 1, "", str(exc)


def http_get_text(url: str, timeout: float = 5.0) -> tuple[int, str]:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), resp.read().decode("utf-8", errors="replace").strip()
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace").strip()
        return int(exc.code), body
    except Exception as exc:
        return 0, str(exc)


def unit_state(unit: str) -> str:
    _, out, _ = run_cmd(["systemctl", "is-active", unit], timeout=5.0)
    return out or "unknown"


def detect_need_to_reboot(
    booted_dir: Path = Path("/run/booted-system"),
    current_dir: Path = Path("/run/current-system"),
) -> dict[str, Any]:
    """Compare booted vs current NixOS kernel, initrd, and kernel-modules paths.

    Comin's `comin_need_to_reboot` gauge resets to 0 when Comin restarts itself
    during a deployment, so canary-health derives reboot state directly from
    `/run/booted-system` and `/run/current-system`.
    """
    booted_kernel = ""
    current_kernel = ""
    diffs: list[str] = []

    for entry in ("kernel", "initrd", "kernel-modules"):
        booted_path = booted_dir / entry
        current_path = current_dir / entry
        if not booted_path.exists() or not current_path.exists():
            continue
        booted_target = os.path.realpath(booted_path)
        current_target = os.path.realpath(current_path)
        if entry == "kernel":
            booted_kernel = booted_target
            current_kernel = current_target
        if booted_target != current_target:
            diffs.append(entry)

    return {
        "needToReboot": len(diffs) > 0,
        "rebootDiffs": diffs,
        "bootedKernelPath": booted_kernel,
        "currentKernelPath": current_kernel,
    }


def read_boot_info() -> dict[str, Any]:
    boot_id = ""
    try:
        boot_id = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
    except OSError:
        pass
    uptime_seconds = 0.0
    try:
        uptime_seconds = float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        pass
    return {
        "bootId": boot_id,
        "kernel": os.uname().release,
        "hostname": os.uname().nodename,
        "uptimeSeconds": round(uptime_seconds, 1),
        **detect_need_to_reboot(),
    }


def check_systemd() -> dict[str, Any]:
    rc, out, err = run_cmd(
        ["systemctl", "list-units", "--failed", "--no-legend", "--plain"],
        timeout=10.0,
    )
    if rc != 0:
        return {"ok": False, "failedUnits": [], "detail": err or "systemctl failed"}
    failed = [line.split()[0] for line in out.splitlines() if line.strip()]
    return {
        "ok": len(failed) == 0,
        "failedUnits": failed,
        "detail": "ok" if not failed else f"failed units: {', '.join(failed)}",
    }


def check_core_units() -> dict[str, Any]:
    states = {unit: unit_state(unit) for unit in CORE_UNITS}
    inactive = [unit for unit, st in states.items() if st != "active"]
    return {
        "ok": len(inactive) == 0,
        "units": states,
        "detail": "all core units active" if not inactive else f"inactive: {', '.join(inactive)}",
    }


def check_agenix() -> dict[str, Any]:
    mounted = os.path.ismount("/run/agenix.d") or os.path.ismount("/run/agenix")
    symlink_ok = os.path.isdir("/run/agenix")
    checks: dict[str, Any] = {
        "mounted": mounted,
        "dirPresent": symlink_ok,
        "expectCanarySecret": EXPECT_CANARY_SECRET,
        "expectGarageSecret": EXPECT_GARAGE_SECRET,
    }
    errors: list[str] = []
    if not mounted or not symlink_ok:
        errors.append("/run/agenix mount missing")

    def inspect_secret(path: Path, expected: bool) -> dict[str, Any]:
        exists = path.is_file()
        size = path.stat().st_size if exists else 0
        if expected and (not exists or size == 0):
            errors.append(f"{path.name} missing or empty")
        return {"exists": exists, "nonEmpty": size > 0, "expected": expected}

    checks["canarySecret"] = inspect_secret(CANARY_SECRET_PATH, EXPECT_CANARY_SECRET)
    checks["garageRpcSecret"] = inspect_secret(GARAGE_SECRET_PATH, EXPECT_GARAGE_SECRET)
    return {
        "ok": len(errors) == 0,
        "detail": "ok" if not errors else "; ".join(errors),
        **checks,
    }


def check_oci_probe() -> dict[str, Any]:
    if not EXPECT_CANARY_SECRET:
        return {
            "ok": True,
            "skipped": True,
            "unitState": unit_state("docker-canary-probe.service"),
            "detail": "skipped until NixOS/secrets/canary-secret.age is provisioned",
        }
    st = unit_state("docker-canary-probe.service")
    status, body = http_get_text(OCI_PROBE_URL, timeout=5.0)
    ok = st == "active" and status == 200 and body.startswith("ok agenix-bytes=")
    return {
        "ok": ok,
        "skipped": False,
        "unitState": st,
        "httpStatus": status,
        "body": body[:200],
        "detail": "ok" if ok else f"unit={st}, http={status}, body={body[:120]}",
    }


def check_garage() -> dict[str, Any]:
    if not EXPECT_GARAGE_SECRET:
        return {
            "ok": True,
            "skipped": True,
            "unitState": unit_state("garage.service"),
            "detail": "skipped until NixOS/secrets/canary-garage-rpc-secret.age is provisioned",
        }
    st = unit_state("garage.service")
    status, body = http_get_text(GARAGE_HEALTH_URL, timeout=5.0)
    ok = st == "active" and status == 200
    return {
        "ok": ok,
        "skipped": False,
        "unitState": st,
        "httpStatus": status,
        "detail": "ok" if ok else f"unit={st}, http={status}, body={body[:160]}",
    }


def check_samba() -> dict[str, Any]:
    st = unit_state("samba-smbd.service")
    rc, out, err = run_cmd(
        ["smbclient", "//127.0.0.1/canary-test", "-N", "-c", "ls"],
        timeout=10.0,
    )
    marker_found = rc == 0 and "canary-marker.txt" in out
    ok = st == "active" and marker_found
    return {
        "ok": ok,
        "unitState": st,
        "markerFound": marker_found,
        "detail": "ok" if ok else f"unit={st}, rc={rc}, err={err[:160] or out[:160]}",
    }


def check_avahi() -> dict[str, Any]:
    st = unit_state("avahi-daemon.service")
    rc, out, err = run_cmd(
        ["avahi-browse", "-r", "-t", "-p", "_smb._tcp"],
        timeout=10.0,
    )
    announced = rc == 0 and "canary-node" in out
    ok = st == "active" and announced
    return {
        "ok": ok,
        "unitState": st,
        "smbAnnounced": announced,
        "detail": "ok" if ok else f"unit={st}, rc={rc}, err={err[:160] or out[:160]}",
    }


def collect_health() -> dict[str, Any]:
    checks = {
        "systemd": check_systemd(),
        "coreUnits": check_core_units(),
        "agenix": check_agenix(),
        "ociProbe": check_oci_probe(),
        "garage": check_garage(),
        "samba": check_samba(),
        "avahi": check_avahi(),
    }
    failed = [name for name, res in checks.items() if not res.get("ok")]
    return {
        "ok": len(failed) == 0,
        "failedChecks": failed,
        **read_boot_info(),
        "checks": checks,
    }


class HealthHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:
        if self.path not in ("/health", "/health/", "/"):
            self.send_response(404)
            self.end_headers()
            return
        payload = collect_health()
        raw = json.dumps(payload, indent=2).encode("utf-8")
        self.send_response(200 if payload["ok"] else 503)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def main() -> int:
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), HealthHandler)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
