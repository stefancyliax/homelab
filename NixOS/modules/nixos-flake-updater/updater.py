#!/usr/bin/env python3
"""Weekly NixOS flake update automation for agent-node.

Workflow:
1. Creates a temporary detached Git worktree from `origin/main` (keeping
   `/home/kay/workspace/homelab` untouched and avoiding branch lock conflicts
   with `agy-github-worker`).
2. Snapshots `NixOS/flake.lock` and evaluates key package/service versions and
   `config.warnings` per NixOS node (one `nix eval` process per node).
3. Runs `nix flake update` to update all lockfile inputs; exits early if
   unchanged or if an open PR on `chore/flake-update` is already identical and
   up to date with `origin/main`.
4. Runs `./NixOS/check-nodes.sh`, snapshots post-update versions/warnings,
   and fetches GitHub commit comparisons for small flake inputs (`comin`, `agenix`).
5. Commits `NixOS/flake.lock` and force-pushes to `origin/chore/flake-update`.
6. Invokes `agy -p` with `.agents/skills/homelab-flake-update/SKILL.md` to
   analyze homelab-specific breaking changes and assign a 1-10 Risk score, then
   opens or updates the rolling Ready-for-Review PR on `chore/flake-update`.
7. Waits for the `check` GitHub Action (`nixos-check.yml`) on `runner-node` to
   pass for the PR head SHA. If `check` fails or times out, skips the canary
   run and flags `Risk: 9-10/10`.
8. Runs the live canary test on `canary-node` (VMID 104 on `vault`, `10.1.23.208`)
   through `agy` and `Executor` (`homelab-canary` + `homelab-logs`), preparing a
   clean `main` baseline snapshot before pushing `testing-canary-node`.
9. If the canary test fails, lets `agy` inspect `canary-node` logs in `Loki`
   and apply NixOS config/module fixes or single-package hold-backs (keeping
   existing `NixOS/flake.lock` inputs at their updated revisions while allowing
   new pinned inputs, capped at `CANARY_MAX_FIX_ATTEMPTS`), re-validates with
   `./NixOS/check-nodes.sh` and `runner-node` `check`, and re-tests.
10. In `finally`, always deletes `origin/testing-canary-node`, ensures
    `canary-node` is cleaned up, updates the PR with the canary outcome and
    final Risk score, and sends one German Matrix summary to the Homelab room.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import html
import json
import logging
import os
import re
import subprocess
import sys
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

import httpx
import yaml

_SHARED_LIB = Path(__file__).resolve().parent.parent / "lib"
if _SHARED_LIB.is_dir() and str(_SHARED_LIB) not in sys.path:
    sys.path.insert(0, str(_SHARED_LIB))

from matrix_format import (  # noqa: E402
    markdown_to_matrix_html,
    render_inline_markdown_to_matrix_html,
)

LOG = logging.getLogger("nixos-flake-updater")

# Per-node Nix evaluation expression: evaluates one node cleanly in a single
# process to extract key package/service versions, warnings, and failed
# assertions without triggering any derivations to build.
NODE_SNAPSHOT_APPLY = r"""
n:
let
  c = n.config;
  discard = s: builtins.unsafeDiscardStringContext (toString s);
  pkgName = p:
    if builtins.isAttrs p && p ? name then discard p.name
    else if builtins.isAttrs p && p ? pname then
      discard (p.pname + (if p ? version && p.version != "" then "-" + toString p.version else ""))
    else null;
  safeVer = p:
    if builtins.isAttrs p && p ? version && p.version != null && toString p.version != "" then
      discard p.version
    else
      pkgName p;
  optPkg = cond: val: if cond then safeVer val else null;
  sysPkgs = builtins.filter (x: x != null) (map pkgName (c.environment.systemPackages or []));
  llamaSwapCfg = c.services.llama-swap or {};
  llamaSwapEnabled = llamaSwapCfg.enable or false;
  nvidiaEnabled = builtins.elem "nvidia" (c.services.xserver.videoDrivers or []);
  ghRunners = c.services.github-runners or {};
  ghRunnerPkg =
    if ghRunners ? homelab && (ghRunners.homelab.enable or false) then
      safeVer (ghRunners.homelab.package or null)
    else
      null;
  llamaCppVer =
    if llamaSwapEnabled && (llamaSwapCfg.settings.models or {}) != {} then
      let
        firstModel = builtins.head (builtins.attrValues llamaSwapCfg.settings.models);
        cmdStr = discard (firstModel.cmd or "");
        m = builtins.match "/nix/store/[a-z0-9]+-(llama-cpp-[^/]+)/.*" cmdStr;
      in
        if m != null then builtins.head m else null
    else
      null;
in
{
  nixosRelease = c.system.nixos.release or null;
  kernel = safeVer (c.boot.kernelPackages.kernel or null);
  systemd = safeVer (c.systemd.package or null);
  nix = safeVer (c.nix.package or null);
  openssh = optPkg (c.services.openssh.enable or false) (c.services.openssh.package or null);
  docker = optPkg (c.virtualisation.docker.enable or false) (c.virtualisation.docker.package or null);
  alloy = optPkg (c.services.alloy.enable or false) (c.services.alloy.package or null);
  cadvisor = optPkg (c.services.cadvisor.enable or false) (c.services.cadvisor.package or null);
  tailscale = optPkg (c.services.tailscale.enable or false) (c.services.tailscale.package or null);
  comin = optPkg (c.services.comin.enable or false) (c.services.comin.package or null);
  garage = optPkg (c.services.garage.enable or false) (c.services.garage.package or null);
  samba = optPkg (c.services.samba.enable or false) (c.services.samba.package or null);
  githubRunner = ghRunnerPkg;
  nvidiaDriver = optPkg nvidiaEnabled (c.hardware.nvidia.package or null);
  llamaSwap = optPkg llamaSwapEnabled (llamaSwapCfg.package or null);
  llamaCpp = llamaCppVer;
  warnings = map discard (c.warnings or []);
  assertionsFailed = map (a: discard a.message) (
    builtins.filter (a: !(a.assertion or true)) (c.assertions or [])
  );
  systemPackages = sysPkgs;
}
""".strip()

TRACKED_FIELDS = (
    "nixosRelease",
    "kernel",
    "systemd",
    "nix",
    "openssh",
    "docker",
    "alloy",
    "cadvisor",
    "tailscale",
    "comin",
    "garage",
    "samba",
    "githubRunner",
    "nvidiaDriver",
    "llamaSwap",
    "llamaCpp",
)

SMALL_COMPARE_INPUTS = frozenset({"comin", "agenix"})


def parse_duration_seconds(value: str, default: float = 900.0) -> float:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smh]?)\s*", value)
    if not match:
        return default
    amount = float(match.group(1))
    unit = match.group(2)
    multiplier = {"": 1.0, "s": 1.0, "m": 60.0, "h": 3600.0}[unit]
    return amount * multiplier


def load_github_token(hosts_file: Path, bot_user: str) -> str:
    env_token = os.environ.get("GH_TOKEN", "").strip() or os.environ.get("GITHUB_TOKEN", "").strip()
    if env_token:
        return env_token
    if not hosts_file.exists():
        raise RuntimeError(f"GitHub hosts file not found: {hosts_file}")
    data = yaml.safe_load(hosts_file.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise RuntimeError(f"Invalid YAML in {hosts_file}")
    gh = data.get("github.com")
    if not isinstance(gh, dict):
        raise RuntimeError(f"Missing 'github.com' entry in {hosts_file}")
    users = gh.get("users")
    if isinstance(users, dict):
        user_entry = users.get(bot_user)
        if isinstance(user_entry, dict) and isinstance(user_entry.get("oauth_token"), str):
            tok = user_entry["oauth_token"].strip()
            if tok:
                return tok
        for entry in users.values():
            if isinstance(entry, dict) and isinstance(entry.get("oauth_token"), str):
                tok = entry["oauth_token"].strip()
                if tok:
                    return tok
    if isinstance(gh.get("oauth_token"), str) and gh["oauth_token"].strip():
        return gh["oauth_token"].strip()
    raise RuntimeError(f"No oauth_token found in {hosts_file}")


@dataclasses.dataclass(frozen=True)
class Config:
    github_repo: str
    github_token: str
    bot_user: str
    pr_branch: str
    base_branch: str
    repo_dir: Path
    state_dir: Path
    worktree_dir: Path
    agy_bin: str
    agy_model: str
    agy_timeout: str
    subprocess_timeout: float
    agy_canary_timeout: str
    canary_subprocess_timeout: float
    canary_enabled: bool
    canary_branch: str
    canary_max_fix_attempts: int
    ci_check_name: str
    ci_wait_timeout_seconds: int
    matrix_homeserver: str
    matrix_access_token: str
    matrix_room_id: str

    @property
    def repo_owner(self) -> str:
        return self.github_repo.split("/", 1)[0]

    @classmethod
    def from_env(cls) -> Config:
        repo = os.environ.get("GITHUB_REPO", "stefancyliax/homelab").strip()
        if "/" not in repo:
            raise RuntimeError(f"Invalid GITHUB_REPO: {repo!r}")
        bot_user = os.environ.get("GITHUB_BOT_USER", "bot-stefancyliax").strip()
        hosts_file = Path(os.environ.get("GH_HOSTS_FILE", "/home/kay/.config/gh/hosts.yml"))
        gh_token = load_github_token(hosts_file, bot_user)

        matrix_token = os.environ.get("MATRIX_ACCESS_TOKEN", "").strip()
        if not matrix_token:
            raise RuntimeError("MATRIX_ACCESS_TOKEN is required")
        matrix_room_id = os.environ.get("MATRIX_ROOM_ID", "").strip()
        if not matrix_room_id.startswith("!"):
            raise RuntimeError(f"Invalid MATRIX_ROOM_ID: {matrix_room_id!r}")

        state_dir = Path(os.environ.get("STATE_DIR", "/home/kay/.local/state/nixos-flake-updater"))
        timeout_str = os.environ.get("AGY_TIMEOUT", "15m").strip() or "15m"
        canary_timeout_str = os.environ.get("AGY_CANARY_TIMEOUT", "25m").strip() or "25m"
        canary_enabled_raw = os.environ.get("CANARY_ENABLED", "true").strip().lower()
        canary_enabled = canary_enabled_raw not in {"0", "false", "no", "off"}

        return cls(
            github_repo=repo,
            github_token=gh_token,
            bot_user=bot_user,
            pr_branch=os.environ.get("PR_BRANCH", "chore/flake-update").strip() or "chore/flake-update",
            base_branch=os.environ.get("BASE_BRANCH", "main").strip() or "main",
            repo_dir=Path(os.environ.get("REPO_DIR", "/home/kay/workspace/homelab")),
            state_dir=state_dir,
            worktree_dir=state_dir / "worktree",
            agy_bin=os.environ.get("AGY_BIN", "/run/current-system/sw/bin/agy"),
            agy_model=os.environ.get("AGY_MODEL", "gemini-4-neon-high"),
            agy_timeout=timeout_str,
            subprocess_timeout=parse_duration_seconds(timeout_str, default=900.0) + 120.0,
            agy_canary_timeout=canary_timeout_str,
            canary_subprocess_timeout=parse_duration_seconds(canary_timeout_str, default=1500.0) + 120.0,
            canary_enabled=canary_enabled,
            canary_branch=os.environ.get("CANARY_BRANCH", "testing-canary-node").strip()
            or "testing-canary-node",
            canary_max_fix_attempts=max(0, int(os.environ.get("CANARY_MAX_FIX_ATTEMPTS", "2"))),
            ci_check_name=os.environ.get("CI_CHECK_NAME", "check").strip() or "check",
            ci_wait_timeout_seconds=max(60, int(os.environ.get("CI_WAIT_TIMEOUT_SECONDS", "900"))),
            matrix_homeserver=os.environ.get("MATRIX_HOMESERVER", "http://10.1.23.12:8008").rstrip("/"),
            matrix_access_token=matrix_token,
            matrix_room_id=matrix_room_id,
        )


def run_cmd(
    args: list[str],
    *,
    cwd: Path,
    check: bool = True,
    timeout: float | None = None,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PATH"] = f"/run/current-system/sw/bin:/home/kay/.local/bin:{env.get('PATH', '')}"
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        args,
        cwd=str(cwd),
        env=env,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(f"Command {args!r} failed ({proc.returncode}): {detail[:800]}")
    return proc


def format_epoch_date(ts: Any) -> str:
    try:
        return dt.datetime.fromtimestamp(int(ts), tz=dt.timezone.utc).strftime("%Y-%m-%d")
    except Exception:
        return "unknown"


def parse_flake_lock_text(lock_text: str) -> dict[str, dict[str, Any]]:
    data = json.loads(lock_text)
    nodes = data.get("nodes", {})
    root_name = data.get("root", "root")
    root_inputs = nodes.get(root_name, {}).get("inputs", {})
    result: dict[str, dict[str, Any]] = {}
    for input_name, node_ref in sorted(root_inputs.items()):
        if not isinstance(node_ref, str):
            continue
        node = nodes.get(node_ref, {})
        locked = node.get("locked", {})
        original = node.get("original", {})
        result[input_name] = {
            "node_key": node_ref,
            "type": locked.get("type", ""),
            "owner": locked.get("owner", ""),
            "repo": locked.get("repo", ""),
            "rev": locked.get("rev", ""),
            "ref": original.get("ref", ""),
            "lastModified": locked.get("lastModified"),
            "date": format_epoch_date(locked.get("lastModified")),
        }
    return result


def parse_flake_lock(lock_path: Path) -> dict[str, dict[str, Any]]:
    return parse_flake_lock_text(lock_path.read_text(encoding="utf-8"))


def check_flake_lock_existing_inputs_unchanged(
    before_lock_text: str, after_lock_text: str
) -> list[str]:
    """Verify existing flake.lock inputs keep their locked revisions; new inputs are allowed."""
    before_inputs = parse_flake_lock_text(before_lock_text)
    after_inputs = parse_flake_lock_text(after_lock_text)
    violations: list[str] = []
    for name, old_info in before_inputs.items():
        if name not in after_inputs:
            violations.append(f"removed existing input '{name}'")
            continue
        new_info = after_inputs[name]
        old_sig = (old_info.get("type"), old_info.get("owner"), old_info.get("repo"), old_info.get("rev"))
        new_sig = (new_info.get("type"), new_info.get("owner"), new_info.get("repo"), new_info.get("rev"))
        if old_sig != new_sig:
            old_rev = str(old_info.get("rev") or "")[:12] or "unknown"
            new_rev = str(new_info.get("rev") or "")[:12] or "unknown"
            violations.append(f"changed existing input '{name}' ({old_rev} -> {new_rev})")
    return violations


def parse_pkg_name_version(full_name: str) -> tuple[str, str]:
    """Split a Nix derivation name like 'foo-bar-1.2.3' into ('foo-bar', '1.2.3')."""
    match = re.match(r"^(.+?)-(\d.*)$", full_name)
    if match:
        return match.group(1), match.group(2)
    return full_name, ""


def list_flake_nodes(nixos_dir: Path, nix_env: dict[str, str] | None = None) -> list[str]:
    proc = run_cmd(
        [
            "nix",
            "eval",
            "--json",
            ".#nixosConfigurations",
            "--apply",
            "c: builtins.attrNames c",
        ],
        cwd=nixos_dir,
        timeout=180.0,
        extra_env=nix_env,
    )
    nodes = json.loads(proc.stdout)
    return [str(n) for n in sorted(nodes)]


def snapshot_nodes(
    nixos_dir: Path, nodes: list[str], nix_env: dict[str, str] | None = None
) -> dict[str, dict[str, Any]]:
    """Evaluate each node in its own nix process to keep peak RAM bounded."""
    snapshots: dict[str, dict[str, Any]] = {}
    for node in nodes:
        LOG.info("Evaluating snapshot for node %s", node)
        proc = run_cmd(
            [
                "nix",
                "eval",
                "--json",
                f".#nixosConfigurations.{node}",
                "--apply",
                NODE_SNAPSHOT_APPLY,
            ],
            cwd=nixos_dir,
            check=False,
            timeout=300.0,
            extra_env=nix_env,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip()
            LOG.warning("Snapshot eval failed for %s: %s", node, err[:400])
            snapshots[node] = {"eval_ok": False, "eval_error": err[-4000:]}
            continue
        try:
            parsed = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            snapshots[node] = {
                "eval_ok": False,
                "eval_error": f"Invalid JSON from nix eval: {exc}",
            }
            continue
        parsed["eval_ok"] = True
        snapshots[node] = parsed
    return snapshots


def run_check_nodes(
    worktree_dir: Path, nix_env: dict[str, str] | None = None
) -> tuple[bool, str, list[str]]:
    LOG.info("Running ./NixOS/check-nodes.sh")
    proc = run_cmd(
        ["./NixOS/check-nodes.sh"],
        cwd=worktree_dir,
        check=False,
        timeout=900.0,
        extra_env=nix_env,
    )
    combined = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    failed_nodes: list[str] = []
    match = re.search(r"Evaluation failed for:\s*(.+)", combined)
    if match:
        failed_nodes = match.group(1).strip().split()
    return proc.returncode == 0, combined.strip(), failed_nodes


def fetch_github_compare(
    gh_http: httpx.Client, owner: str, repo: str, old_rev: str, new_rev: str, include_commits: bool
) -> dict[str, Any]:
    compare_url = f"https://github.com/{owner}/{repo}/compare/{old_rev[:12]}...{new_rev[:12]}"
    info: dict[str, Any] = {
        "compare_url": compare_url,
        "total_commits": None,
        "commits": [],
    }
    try:
        resp = gh_http.get(f"/repos/{owner}/{repo}/compare/{old_rev}...{new_rev}")
        if resp.status_code == 200:
            data = resp.json()
            info["total_commits"] = data.get("total_commits")
            if include_commits and isinstance(data.get("commits"), list):
                commits: list[str] = []
                for entry in data["commits"][:30]:
                    sha = str(entry.get("sha", ""))[:8]
                    msg = str((entry.get("commit") or {}).get("message", "")).splitlines()[0]
                    commits.append(f"{sha} {msg}")
                info["commits"] = commits
    except Exception as exc:
        LOG.debug("GitHub compare failed for %s/%s: %s", owner, repo, exc)
    return info


def compute_diff_report(
    old_lock: dict[str, dict[str, Any]],
    new_lock: dict[str, dict[str, Any]],
    before_nodes: dict[str, dict[str, Any]],
    after_nodes: dict[str, dict[str, Any]],
    check_ok: bool,
    check_output: str,
    failed_nodes: list[str],
    compare_info: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    changed_inputs: list[dict[str, Any]] = []
    for name in sorted(set(old_lock) | set(new_lock)):
        o = old_lock.get(name, {})
        n = new_lock.get(name, {})
        if o.get("rev") != n.get("rev"):
            cmp_data = compare_info.get(name, {})
            changed_inputs.append(
                {
                    "input": name,
                    "owner": n.get("owner") or o.get("owner", ""),
                    "repo": n.get("repo") or o.get("repo", ""),
                    "ref": n.get("ref") or o.get("ref", ""),
                    "old_rev": o.get("rev", ""),
                    "new_rev": n.get("rev", ""),
                    "old_date": o.get("date", ""),
                    "new_date": n.get("date", ""),
                    "compare_url": cmp_data.get("compare_url", ""),
                    "total_commits": cmp_data.get("total_commits"),
                    "commits": cmp_data.get("commits", []),
                }
            )

    # Group tracked service/package changes by (field, old, new) -> [nodes]
    tracked_changes_map: dict[tuple[str, str, str], list[str]] = {}
    sys_pkg_changes_map: dict[tuple[str, str, str], list[str]] = {}
    new_warnings: dict[str, list[str]] = {}
    removed_warnings: dict[str, list[str]] = {}
    failed_assertions: dict[str, list[str]] = {}
    eval_errors: dict[str, str] = {}

    for node in sorted(set(before_nodes) | set(after_nodes)):
        b = before_nodes.get(node, {})
        a = after_nodes.get(node, {})
        if not a.get("eval_ok", False):
            eval_errors[node] = str(a.get("eval_error", "Unknown evaluation failure"))
            continue

        if a.get("assertionsFailed"):
            failed_assertions[node] = list(a["assertionsFailed"])

        b_warn = set(b.get("warnings") or []) if b.get("eval_ok") else set()
        a_warn = set(a.get("warnings") or [])
        added_w = sorted(a_warn - b_warn)
        removed_w = sorted(b_warn - a_warn)
        if added_w:
            new_warnings[node] = added_w
        if removed_w:
            removed_warnings[node] = removed_w

        if not b.get("eval_ok", False):
            continue

        for field in TRACKED_FIELDS:
            old_v = b.get(field)
            new_v = a.get(field)
            if old_v != new_v and (old_v is not None or new_v is not None):
                key = (field, str(old_v or "none"), str(new_v or "none"))
                tracked_changes_map.setdefault(key, []).append(node)

        # Diff systemPackages by package base name
        b_pkgs: dict[str, set[str]] = {}
        for full in b.get("systemPackages") or []:
            pname, pver = parse_pkg_name_version(full)
            b_pkgs.setdefault(pname, set()).add(pver or full)
        a_pkgs: dict[str, set[str]] = {}
        for full in a.get("systemPackages") or []:
            pname, pver = parse_pkg_name_version(full)
            a_pkgs.setdefault(pname, set()).add(pver or full)

        for pname in sorted(set(b_pkgs) | set(a_pkgs)):
            old_s = ", ".join(sorted(b_pkgs.get(pname, set())))
            new_s = ", ".join(sorted(a_pkgs.get(pname, set())))
            if old_s != new_s:
                key = (pname, old_s or "none", new_s or "none")
                sys_pkg_changes_map.setdefault(key, []).append(node)

    tracked_changes = [
        {"component": k[0], "old": k[1], "new": k[2], "nodes": sorted(v)}
        for k, v in sorted(tracked_changes_map.items())
    ]
    sys_pkg_changes = [
        {"package": k[0], "old": k[1], "new": k[2], "nodes": sorted(v)}
        for k, v in sorted(sys_pkg_changes_map.items())
    ]

    return {
        "generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "changed_inputs": changed_inputs,
        "check_nodes_ok": check_ok,
        "failed_nodes": failed_nodes,
        "check_nodes_output": check_output[-8000:],
        "tracked_changes": tracked_changes,
        "system_package_changes": sys_pkg_changes,
        "new_warnings": new_warnings,
        "removed_warnings": removed_warnings,
        "failed_assertions": failed_assertions,
        "eval_errors": eval_errors,
    }


def render_evidence_markdown(report: dict[str, Any]) -> str:
    lines: list[str] = [
        "# Weekly NixOS Flake Update Evidence",
        f"Generated: {report['generated_at']}",
        "",
        "## 1. Updated Flake Inputs",
        "| Input | Ref | Old Rev (Date) | New Rev (Date) | Commits | Compare |",
        "|---|---|---|---|---|---|",
    ]
    for item in report["changed_inputs"]:
        commits_str = str(item["total_commits"]) if item["total_commits"] is not None else "n/a"
        cmp_link = f"[diff]({item['compare_url']})" if item["compare_url"] else "n/a"
        lines.append(
            f"| `{item['input']}` | `{item['ref'] or 'default'}` | "
            f"`{item['old_rev'][:10]}` ({item['old_date']}) | "
            f"`{item['new_rev'][:10]}` ({item['new_date']}) | {commits_str} | {cmp_link} |"
        )

    for item in report["changed_inputs"]:
        if item["commits"]:
            lines.append("")
            lines.append(f"### Commits in `{item['input']}` ({item['owner']}/{item['repo']})")
            for c in item["commits"]:
                lines.append(f"- `{c}`")

    lines.append("")
    lines.append("## 2. Validation (`./NixOS/check-nodes.sh`)")
    if report["check_nodes_ok"]:
        lines.append("- Result: **PASSED** (all nodes evaluated cleanly)")
    else:
        lines.append(
            f"- Result: **FAILED** (failed nodes: {', '.join(report['failed_nodes']) or 'see output'})"
        )
        lines.append("```text")
        lines.append(report["check_nodes_output"][-5000:])
        lines.append("```")

    if report["eval_errors"]:
        lines.append("")
        lines.append("### Per-Node Snapshot Eval Errors")
        for node, err in sorted(report["eval_errors"].items()):
            lines.append(f"#### `{node}`")
            lines.append("```text")
            lines.append(err[-2500:])
            lines.append("```")

    if report["failed_assertions"]:
        lines.append("")
        lines.append("### Failed NixOS Assertions")
        for node, msgs in sorted(report["failed_assertions"].items()):
            for msg in msgs:
                lines.append(f"- `{node}`: {msg}")

    lines.append("")
    lines.append("## 3. Key Service / Core Component Version Changes")
    if report["tracked_changes"]:
        lines.append("| Component | Old | New | Affected Nodes |")
        lines.append("|---|---|---|---|")
        for ch in report["tracked_changes"]:
            nodes_str = ", ".join(f"`{n}`" for n in ch["nodes"])
            lines.append(f"| `{ch['component']}` | `{ch['old']}` | `{ch['new']}` | {nodes_str} |")
    else:
        lines.append("- No tracked core service/kernel/driver version changes detected.")

    lines.append("")
    lines.append("## 4. `environment.systemPackages` Version Changes")
    if report["system_package_changes"]:
        lines.append("| Package | Old | New | Affected Nodes |")
        lines.append("|---|---|---|---|")
        for ch in report["system_package_changes"][:80]:
            nodes_str = ", ".join(f"`{n}`" for n in ch["nodes"])
            lines.append(f"| `{ch['package']}` | `{ch['old']}` | `{ch['new']}` | {nodes_str} |")
        if len(report["system_package_changes"]) > 80:
            lines.append(
                f"\n*(Truncated; {len(report['system_package_changes']) - 80} more package changes.)*"
            )
    else:
        lines.append("- No `environment.systemPackages` version changes detected.")

    lines.append("")
    lines.append("## 5. NixOS `config.warnings` Diff")
    if report["new_warnings"]:
        lines.append("### New Warnings")
        for node, warns in sorted(report["new_warnings"].items()):
            for w in warns:
                lines.append(f"- `{node}`: {w}")
    else:
        lines.append("- No new `config.warnings` introduced.")
    if report["removed_warnings"]:
        lines.append("### Resolved Warnings")
        for node, warns in sorted(report["removed_warnings"].items()):
            for w in warns:
                lines.append(f"- `{node}`: {w}")

    return "\n".join(lines).strip() + "\n"


def parse_agy_json(stdout: str) -> str:
    text = stdout.strip()
    if not text:
        return ""
    data: dict[str, Any] | None = None
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            data = parsed
    except json.JSONDecodeError:
        for line in reversed(text.splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    data = parsed
                    break
            except json.JSONDecodeError:
                continue
    if data is None:
        return text
    status = data.get("status")
    if status and str(status).upper() not in {"SUCCESS", "OK", "COMPLETED"}:
        raise RuntimeError(f"agy returned status {status}: {str(data.get('response', ''))[:400]}")
    for key in ("response", "result", "text"):
        val = data.get(key)
        if val is not None:
            return val if isinstance(val, str) else json.dumps(val, ensure_ascii=False)
    return ""


def extract_tagged_block(text: str, tag: str) -> str | None:
    pattern = re.compile(
        rf"<<<{re.escape(tag)}>>>\s*(.*?)\s*<<<END_{re.escape(tag)}>>>",
        re.DOTALL,
    )
    match = pattern.search(text)
    if match:
        return match.group(1).strip()
    return None


def parse_risk_score(risk_line: str) -> int | None:
    match = re.search(r"\b(10|[1-9])\s*/\s*10\b", risk_line)
    if match:
        return int(match.group(1))
    return None


def run_agy_analysis(
    cfg: Config, worktree_dir: Path, evidence_path: Path, evidence_md: str, today_str: str
) -> dict[str, str]:
    prompt = f"""Use the `homelab-flake-update` skill in `.agents/skills/homelab-flake-update/SKILL.md`.

You are performing a read-only breaking-change and Risk (1-10) analysis for the weekly NixOS flake update PR in `stefancyliax/homelab` ({today_str}).

IMPORTANT GUARDRAILS:
- Do NOT edit any files, do NOT run `git commit` / `git push`, and do NOT create/edit GitHub PRs yourself. The wrapper script handles Git and GitHub deterministically.
- Read `.agents/skills/homelab-flake-update/SKILL.md`, the relevant `NixOS/` configs/modules, and `docs/` in this worktree (`{worktree_dir}`) to ground every finding in the actual homelab setup.
- Follow the pragmatic ASD-STE100 writing rules for the English PR title, Risk rationale, and PR body. Write `SUMMARY_DE` in German using short active sentences, one idea per sentence, and consistent homelab terms.
- The full structured evidence file is also available at `{evidence_path}` and included below.
- End your response with the exact four delimited blocks required by the skill:
  `<<<PR_TITLE>>>...<<<END_PR_TITLE>>>`
  `<<<RISK>>>...<<<END_RISK>>>`
  `<<<SUMMARY_DE>>>...<<<END_SUMMARY_DE>>>`
  `<<<PR_BODY>>>...<<<END_PR_BODY>>>`

---
{evidence_md}
"""
    cmd = [
        cfg.agy_bin,
        "--model",
        cfg.agy_model,
        "--dangerously-skip-permissions",
        "--print-timeout",
        cfg.agy_timeout,
        "--output-format",
        "json",
        "--add-dir",
        str(cfg.state_dir),
        "-p",
        prompt,
    ]
    LOG.info("Invoking agy (%s) for breaking-change & risk analysis", cfg.agy_model)
    proc = run_cmd(cmd, cwd=worktree_dir, check=False, timeout=cfg.subprocess_timeout)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(f"agy exited with {proc.returncode}: {detail[:500]}")

    response = parse_agy_json(proc.stdout)
    pr_title = extract_tagged_block(response, "PR_TITLE")
    risk = extract_tagged_block(response, "RISK")
    summary_de = extract_tagged_block(response, "SUMMARY_DE")
    pr_body = extract_tagged_block(response, "PR_BODY")

    if not pr_body or not risk:
        raise RuntimeError(f"agy output missing required delimited blocks. Preview: {response[:500]}")

    return {
        "pr_title": (pr_title or f"chore(nixos): weekly flake update ({today_str})").splitlines()[0].strip(),
        "risk": risk.splitlines()[0].strip(),
        "summary_de": summary_de or "Wöchentliches NixOS Flake-Update bereit zum Review.",
        "pr_body": pr_body,
    }


def build_fallback_analysis(
    report: dict[str, Any], evidence_md: str, today_str: str, agy_error: str
) -> dict[str, str]:
    check_ok = bool(report["check_nodes_ok"])
    if not check_ok:
        risk = "10/10 — `./NixOS/check-nodes.sh` failed and automated AI risk analysis could not complete."
        title = f"chore(nixos): weekly flake update ({today_str}) [EVAL FAILED]"
        summary_de = (
            "Wöchentliches NixOS Flake-Update erstellt, aber `./NixOS/check-nodes.sh` ist fehlgeschlagen "
            "und die automatische `agy`-Analyse schlug fehl. Bitte Fehler im PR prüfen."
        )
    else:
        risk = "6/10 — Automated AI breaking-change analysis failed; manual review of the version diff is required."
        title = f"chore(nixos): weekly flake update ({today_str})"
        summary_de = (
            "Wöchentliches NixOS Flake-Update erstellt (`check-nodes.sh` grün), "
            "aber die automatische `agy`-Analyse schlug fehl — bitte Versions-Diff manuell prüfen."
        )

    body = (
        f"**Risk:** {risk}\n\n"
        f"> [!WARNING]\n"
        f"> Automated `agy` breaking-change analysis failed (`{agy_error[:300]}`). "
        "Showing the raw deterministic version diff and validation output below.\n\n"
        f"{evidence_md}"
    )
    return {
        "pr_title": title,
        "risk": risk,
        "summary_de": summary_de,
        "pr_body": body,
    }


def enforce_failure_risk(analysis: dict[str, str], report: dict[str, Any]) -> dict[str, str]:
    """Guarantee failed evaluations always surface Risk 9-10 clearly."""
    if report["check_nodes_ok"]:
        return analysis
    score = parse_risk_score(analysis["risk"])
    if score is None or score < 9:
        failed_list = ", ".join(report["failed_nodes"]) or "one or more nodes"
        new_risk = f"10/10 — `./NixOS/check-nodes.sh` failed for {failed_list}."
        analysis["risk"] = new_risk
        if "**Risk:**" in analysis["pr_body"]:
            analysis["pr_body"] = re.sub(
                r"(?im)^\*\*Risk:\*\*.*$",
                f"**Risk:** {new_risk}",
                analysis["pr_body"],
                count=1,
            )
        else:
            analysis["pr_body"] = f"**Risk:** {new_risk}\n\n{analysis['pr_body']}"
    if "[EVAL FAILED]" not in analysis["pr_title"]:
        analysis["pr_title"] = f"{analysis['pr_title']} [EVAL FAILED]"
    return analysis


def git_commit_env(cfg: Config) -> dict[str, str]:
    return {
        "GIT_AUTHOR_NAME": os.environ.get("GIT_AUTHOR_NAME", cfg.bot_user),
        "GIT_AUTHOR_EMAIL": os.environ.get(
            "GIT_AUTHOR_EMAIL", f"{cfg.bot_user}@users.noreply.github.com"
        ),
        "GIT_COMMITTER_NAME": os.environ.get("GIT_COMMITTER_NAME", cfg.bot_user),
        "GIT_COMMITTER_EMAIL": os.environ.get(
            "GIT_COMMITTER_EMAIL", f"{cfg.bot_user}@users.noreply.github.com"
        ),
    }


def wait_for_ci_check(
    gh_http: httpx.Client,
    cfg: Config,
    sha: str,
    *,
    poll_interval: float = 15.0,
) -> dict[str, Any]:
    """Wait for the runner-node `check` GitHub Action on `sha` to complete."""
    LOG.info(
        "Waiting for GitHub Action check %r on %s (timeout %ds)",
        cfg.ci_check_name,
        sha[:10],
        cfg.ci_wait_timeout_seconds,
    )
    start = time.monotonic()
    deadline = start + cfg.ci_wait_timeout_seconds
    appear_deadline = start + min(180.0, cfg.ci_wait_timeout_seconds / 2)
    last_status = "pending"
    last_url = ""

    while time.monotonic() < deadline:
        try:
            resp = gh_http.get(
                f"/repos/{cfg.github_repo}/commits/{sha}/check-runs",
                params={"check_name": cfg.ci_check_name},
            )
            if resp.status_code == 200:
                runs = resp.json().get("check_runs") or []
                if runs:
                    # Inspect the newest check run for this SHA.
                    run = max(runs, key=lambda r: int(r.get("id") or 0))
                    status = str(run.get("status") or "")
                    conclusion = str(run.get("conclusion") or "")
                    last_url = str(run.get("html_url") or "")
                    last_status = f"{status}/{conclusion or 'pending'}"
                    if status == "completed":
                        ok = conclusion == "success"
                        return {
                            "ok": ok,
                            "status": "passed" if ok else "failed",
                            "conclusion": conclusion or "unknown",
                            "html_url": last_url,
                            "detail": f"GitHub Action `{cfg.ci_check_name}` completed with `{conclusion}` on `{sha[:10]}`.",
                        }
                elif time.monotonic() > appear_deadline:
                    return {
                        "ok": False,
                        "status": "timeout",
                        "conclusion": "missing",
                        "html_url": last_url,
                        "detail": f"GitHub Action `{cfg.ci_check_name}` did not appear for `{sha[:10]}` within 180s.",
                    }
        except Exception as exc:
            LOG.warning("Error polling check-runs for %s: %s", sha[:10], exc)

        time.sleep(poll_interval)

    return {
        "ok": False,
        "status": "timeout",
        "conclusion": "timeout",
        "html_url": last_url,
        "detail": (
            f"Timed out after {cfg.ci_wait_timeout_seconds}s waiting for `{cfg.ci_check_name}` "
            f"on `{sha[:10]}` (last state: {last_status})."
        ),
    }


def delete_remote_branch(cfg: Config, branch: str) -> None:
    """Delete a remote branch on origin if it exists."""
    check = run_cmd(
        ["git", "ls-remote", "--heads", "origin", branch],
        cwd=cfg.repo_dir,
        check=False,
        timeout=60.0,
    )
    if check.returncode == 0 and check.stdout.strip():
        LOG.info("Deleting remote branch origin/%s", branch)
        run_cmd(
            ["git", "push", "origin", "--delete", branch],
            cwd=cfg.repo_dir,
            check=False,
            timeout=60.0,
        )


def invoke_agy_prompt(
    cfg: Config,
    worktree_dir: Path,
    prompt: str,
    *,
    timeout_str: str | None = None,
    subprocess_timeout: float | None = None,
) -> str:
    cmd = [
        cfg.agy_bin,
        "--model",
        cfg.agy_model,
        "--dangerously-skip-permissions",
        "--print-timeout",
        timeout_str or cfg.agy_timeout,
        "--output-format",
        "json",
        "--add-dir",
        str(cfg.state_dir),
        "-p",
        prompt,
    ]
    proc = run_cmd(
        cmd,
        cwd=worktree_dir,
        check=False,
        timeout=subprocess_timeout or cfg.subprocess_timeout,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(f"agy exited with {proc.returncode}: {detail[:500]}")
    return parse_agy_json(proc.stdout)


def run_agy_canary_prepare(cfg: Config, worktree_dir: Path, main_sha: str) -> dict[str, str]:
    """Boot canary-node, sync origin/main, verify baseline, and take the pre-canary snapshot."""
    prompt = f"""You are preparing `canary-node` (VMID 104 on `vault`, `10.1.23.208`) for a live NixOS flake update test.

IMPORTANT GUARDRAILS:
- Do NOT edit any repository files and do NOT run `git` or `gh` commands.
- Use `Executor` tools from the `homelab-canary` app (discover them via `tools.search` / `skills`).
- If `homelab-canary` is not installed or its Proxmox account is not linked in `Executor`, do NOT fail: immediately return `SKIPPED` in `CANARY_PREPARE_STATUS` with the exact reason.

STEPS:
1. Check `vmStatus` and `listSnapshots` on `homelab-canary`. If a stale `pre-canary` snapshot exists from a previous crashed run, call `rollbackSnapshot({{ snapname: "pre-canary" }})` first, then `deleteSnapshot({{ snapname: "pre-canary" }})` so the VM disk returns to the known-good state before creating a new baseline.
2. Start `canary-node` with `startVm({{ waitForComin: true, timeoutSeconds: 90 }})`. If `pending` is true, poll `cominStatus` until reachable (up to ~3 minutes).
3. Wait for `Comin` to be synced to `origin/main` (`{main_sha}`) using `waitCominCommit({{ expectedCommit: "{main_sha}", timeoutSeconds: 60 }})` (repeat up to 6 times if `state` is `"pending"`).
4. Run `verifyCanaryHealth({{ expectedCommit: "{main_sha}" }})` to confirm baseline health.
5. Create a temporary pre-test snapshot: `createSnapshot({{ snapname: "pre-canary" }})`.
6. Keep `canary-node` running so the wrapper can push `testing-canary-node` next. If any step above fails (not skipped), delete `pre-canary` if created and call `shutdownVm` before returning `FAILED`.

Return EXACTLY these delimited blocks:
<<<CANARY_PREPARE_STATUS>>>
READY | FAILED | SKIPPED
<<<END_CANARY_PREPARE_STATUS>>>
<<<CANARY_PREPARE_DETAIL>>>
<concise 1-3 sentence English explanation in pragmatic ASD-STE100 style>
<<<END_CANARY_PREPARE_DETAIL>>>
"""
    LOG.info("Preparing canary-node baseline (main SHA %s)", main_sha[:10])
    response = invoke_agy_prompt(
        cfg,
        worktree_dir,
        prompt,
        timeout_str=cfg.agy_canary_timeout,
        subprocess_timeout=cfg.canary_subprocess_timeout,
    )
    status = (extract_tagged_block(response, "CANARY_PREPARE_STATUS") or "FAILED").strip().upper()
    if status not in {"READY", "FAILED", "SKIPPED"}:
        status = "FAILED"
    detail = (
        extract_tagged_block(response, "CANARY_PREPARE_DETAIL")
        or response.strip()[:500]
        or "No detail returned."
    )
    return {"status": status, "detail": detail}


def run_agy_canary_verify(
    cfg: Config, worktree_dir: Path, target_sha: str, attempt: int
) -> dict[str, str]:
    """Wait for Comin switch on testing-canary-node, test reboot, verify health, and clean up VM."""
    prompt = f"""Use `.agents/skills/homelab-flake-update/SKILL.md` and `Executor`'s `homelab-canary` skill to verify commit `{target_sha}` on `canary-node` (attempt {attempt + 1}).

`origin/{cfg.canary_branch}` now points to `{target_sha}` and the `pre-canary` snapshot is already created.

IMPORTANT GUARDRAILS:
- Do NOT edit any repository files and do NOT run `git` or `gh` commands.
- Always run cleanup (`rollbackSnapshot`, `deleteSnapshot`, `shutdownVm`, and confirm `vmStatus.status == "stopped"`) BEFORE returning, whether verification passes or fails.
- Write all English output in pragmatic ASD-STE100 style.

STEPS:
1. Poll `waitCominCommit({{ expectedCommit: "{target_sha}", timeoutSeconds: 60 }})` up to 10 times (about 10 minutes total) until `state` is `"deployed"` or `"failed"`.
2. If `"deployed"`, run `verifyCanaryHealth({{ expectedCommit: "{target_sha}" }})`.
3. Check `needToReboot` from `verifyCanaryHealth` (which compares `/run/booted-system` and `/run/current-system`; do NOT rely on `comin.needToReboot`). If `needToReboot` is `true`, call `rebootVm({{ timeoutSeconds: 100 }})`. If `rebootVm` returns `pending: true`, call `verifyCanaryHealth({{ expectedCommit: "{target_sha}", settleTimeoutSeconds: 60 }})` to confirm `bootId != oldBootId` and `needToReboot == false`; otherwise confirm `rebooted` is `true` and `newBootId != oldBootId` and run `verifyCanaryHealth({{ expectedCommit: "{target_sha}" }})` again after reboot.
4. Query `Executor`'s `homelab-logs` (`queryLogs` with `host: "canary-node"`, `since: "30m"`, `severity: "error_or_warning"`) to check for service or container errors and warnings (if any step failed, also query failing units with `severity: "all"`).
5. ALWAYS clean up:
   - `rollbackSnapshot({{ snapname: "pre-canary" }})`
   - `deleteSnapshot({{ snapname: "pre-canary" }})`
   - `shutdownVm({{ timeoutSeconds: 90, forceStopOnTimeout: true }})`
   - Confirm `vmStatus` reports `stopped`.

Return EXACTLY these delimited blocks:
<<<CANARY_STATUS>>>
PASSED | FAILED
<<<END_CANARY_STATUS>>>
<<<CANARY_REBOOT_TESTED>>>
yes | no
<<<END_CANARY_REBOOT_TESTED>>>
<<<CANARY_CLEANED_UP>>>
yes | no
<<<END_CANARY_CLEANED_UP>>>
<<<CANARY_REPORT>>>
<concise Markdown bullet list summarizing Comin switch, reboot test, kernel/boot_id, synthetic workloads (systemd, Agenix, canary-probe, cAdvisor, Garage, Samba, Avahi), Loki error check, and snapshot/shutdown cleanup>
<<<END_CANARY_REPORT>>>
<<<CANARY_DIAGNOSIS>>>
<if FAILED: concrete root cause, exact failing checks, and relevant Loki/Comin error lines; if PASSED: "None.">
<<<END_CANARY_DIAGNOSIS>>>
"""
    LOG.info("Running canary verification for %s (attempt %d)", target_sha[:10], attempt + 1)
    response = invoke_agy_prompt(
        cfg,
        worktree_dir,
        prompt,
        timeout_str=cfg.agy_canary_timeout,
        subprocess_timeout=cfg.canary_subprocess_timeout,
    )
    status = (extract_tagged_block(response, "CANARY_STATUS") or "FAILED").strip().upper()
    if status not in {"PASSED", "FAILED"}:
        status = "FAILED"
    reboot_tested = (extract_tagged_block(response, "CANARY_REBOOT_TESTED") or "no").strip().lower()
    cleaned_up = (extract_tagged_block(response, "CANARY_CLEANED_UP") or "no").strip().lower()
    report_md = extract_tagged_block(response, "CANARY_REPORT") or response.strip()[:1200]
    diagnosis = extract_tagged_block(response, "CANARY_DIAGNOSIS") or (
        "None." if status == "PASSED" else response.strip()[:1200]
    )
    return {
        "status": status,
        "reboot_tested": reboot_tested,
        "cleaned_up": cleaned_up,
        "report": report_md,
        "diagnosis": diagnosis,
    }


def run_agy_canary_cleanup(cfg: Config, worktree_dir: Path) -> bool:
    """Best-effort emergency cleanup to roll back snapshot and power off canary-node."""
    prompt = """Emergency cleanup for `canary-node` (VMID 104 on `vault`) via `Executor`'s `homelab-canary` app.
Do NOT edit files or run `git`.
1. Call `listSnapshots`. If `pre-canary` exists, call `rollbackSnapshot({ snapname: "pre-canary" })` and `deleteSnapshot({ snapname: "pre-canary" })`.
2. Call `shutdownVm({ timeoutSeconds: 90, forceStopOnTimeout: true })`.
3. Confirm `vmStatus` is `stopped` and reply with one short line."""
    try:
        LOG.warning("Running emergency canary-node cleanup via agy")
        invoke_agy_prompt(cfg, worktree_dir, prompt, timeout_str="5m", subprocess_timeout=360.0)
        return True
    except Exception as exc:
        LOG.warning("Emergency canary cleanup failed (45m auto-shutdown timer remains active): %s", exc)
        return False


def run_agy_canary_autofix(
    cfg: Config,
    worktree_dir: Path,
    attempt: int,
    diagnosis: str,
    canary_report: str,
    evidence_md: str,
    *,
    previous_error: str = "",
) -> dict[str, str]:
    """Ask agy to inspect canary-node Loki logs and fix a canary failure within strict guardrails."""
    prev_section = ""
    if previous_error.strip():
        prev_section = f"""
## Previous Auto-Fix Attempt Rejected
The previous fix attempt was reverted by the wrapper for this reason:
{previous_error.strip()}
Fix this issue in the new attempt.
"""

    prompt = f"""You are fixing a live `canary-node` failure during the weekly NixOS flake update (fix attempt {attempt} of {cfg.canary_max_fix_attempts}) in `{worktree_dir}`.

FIRST — INVESTIGATE THE LOGS:
- `canary-node` is already rolled back and stopped, so do NOT query or boot the VM.
- Query `Executor`'s `homelab-logs` (`queryLogs` with `host: "canary-node"`, e.g. `since: "60m"`) for the time of the failed test to inspect the exact systemd, `Comin`, `Docker`, `Garage`, or `Samba` errors.
- Derive your fix directly from those `Loki` logs and the failed canary checks below.

STRICT GUARDRAILS (enforced deterministically by the wrapper after `./NixOS/check-nodes.sh`):
- Edit at least one NixOS file under `NixOS/` (plus `docs/` or `README.md` if directly affected). Docs-only edits are rejected.
- NEVER modify `.github/workflows/*`.
- NEVER modify `NixOS/nodes/canary-node/canary_health.py`, `NixOS/nodes/canary-node/test_canary_health.py`, `NixOS/modules/nixos-flake-updater.nix`, or `NixOS/modules/nixos-flake-updater/*` (do not weaken checks or updater guardrails).
- **Allowed fixes:**
  - NixOS configuration and module fixes under `NixOS/`.
  - Holding back one broken package (or a small group of related packages) to a working release, for example with an overlay or an additional, older `nixpkgs` input in `NixOS/flake.nix`.
- **Forbidden fixes:**
  - NEVER revert, downgrade, remove, or change the locked revision of `nixpkgs` or any other **existing** input in `NixOS/flake.lock`. New inputs are allowed; existing inputs must stay at their updated revisions.
- Do NOT run `git commit` or `git push`. The wrapper validates `./NixOS/check-nodes.sh`, checks `NixOS/flake.lock` existing inputs, commits, pushes, waits for `runner-node`, and re-tests.
- If no safe fix is possible within these rules, make NO edits and return `FIX_APPLIED: no` with a clear diagnosis.
{prev_section}
## Canary Report
{canary_report}

## Canary Diagnosis
{diagnosis}

## Flake Update Evidence (Excerpt)
{evidence_md[:6000]}

Return EXACTLY these delimited blocks:
<<<FIX_APPLIED>>>
yes | no
<<<END_FIX_APPLIED>>>
<<<FIX_SUMMARY>>>
<concise 2-4 sentence English summary in pragmatic ASD-STE100 style naming the supporting Loki log lines or failed check, what changed, and—if a package was held back—which package, which version, and why>
<<<END_FIX_SUMMARY>>>
"""
    LOG.info("Invoking agy auto-fix (attempt %d/%d)", attempt, cfg.canary_max_fix_attempts)
    response = invoke_agy_prompt(
        cfg,
        worktree_dir,
        prompt,
        timeout_str=cfg.agy_timeout,
        subprocess_timeout=cfg.subprocess_timeout,
    )
    applied = (extract_tagged_block(response, "FIX_APPLIED") or "no").strip().lower()
    summary = extract_tagged_block(response, "FIX_SUMMARY") or response.strip()[:500]
    return {"applied": applied, "summary": summary}


def list_dirty_files(worktree_dir: Path) -> list[str]:
    status_proc = run_cmd(["git", "status", "--porcelain"], cwd=worktree_dir)
    changed_files: list[str] = []
    for line in status_proc.stdout.splitlines():
        if not line.strip():
            continue
        path = line[3:].strip()
        if " -> " in path:
            path = path.split(" -> ", 1)[1].strip()
        changed_files.append(path)
    return changed_files


def _reset_worktree(worktree_dir: Path) -> None:
    run_cmd(["git", "reset", "--hard", "HEAD"], cwd=worktree_dir, check=False)
    run_cmd(["git", "clean", "-fd"], cwd=worktree_dir, check=False)


FORBIDDEN_AUTOFIX_EXACT = frozenset(
    {
        "NixOS/nodes/canary-node/canary_health.py",
        "NixOS/nodes/canary-node/test_canary_health.py",
        "NixOS/modules/nixos-flake-updater.nix",
    }
)
FORBIDDEN_AUTOFIX_PREFIXES = (
    ".github/workflows/",
    "NixOS/modules/nixos-flake-updater/",
)


def _check_autofix_paths(changed_files: list[str]) -> str | None:
    for path in changed_files:
        if path in FORBIDDEN_AUTOFIX_EXACT or any(path.startswith(p) for p in FORBIDDEN_AUTOFIX_PREFIXES):
            return f"Auto-fix attempted to modify {path} (forbidden by guardrail)."
        if not (path.startswith("NixOS/") or path.startswith("docs/") or path == "README.md"):
            return f"Auto-fix modified out-of-scope file {path}."
    if not any(path.startswith("NixOS/") for path in changed_files):
        return "Auto-fix modified no files under NixOS/ (at least one NixOS/ change is required so CI runs)."
    return None


def validate_and_commit_autofix(
    cfg: Config,
    worktree_dir: Path,
    attempt: int,
    nix_env: dict[str, str],
    *,
    baseline_lock_text: str | None = None,
) -> tuple[bool, str, list[str]]:
    """Run check-nodes.sh, enforce path and flake.lock guardrails afterward, and commit if valid."""
    initial_files = list_dirty_files(worktree_dir)
    if not initial_files:
        return False, "No files modified by auto-fix.", []

    path_err = _check_autofix_paths(initial_files)
    if path_err:
        _reset_worktree(worktree_dir)
        return False, path_err, initial_files

    # Register any newly created files under NixOS/ so Nix flake evaluation sees them.
    new_nixos_files = [p for p in initial_files if p.startswith("NixOS/")]
    if new_nixos_files:
        run_cmd(["git", "add", "-N", "--", *new_nixos_files], cwd=worktree_dir, check=False)

    eval_ok, eval_out, failed_nodes = run_check_nodes(worktree_dir, nix_env=nix_env)
    if not eval_ok:
        _reset_worktree(worktree_dir)
        return (
            False,
            f"Auto-fix failed `./NixOS/check-nodes.sh` ({', '.join(failed_nodes) or eval_out[-300:]}); reverted.",
            initial_files,
        )

    # Re-check changed files and flake.lock AFTER check-nodes.sh because flake evaluation
    # can update NixOS/flake.lock when NixOS/flake.nix changes.
    changed_files = list_dirty_files(worktree_dir)
    path_err = _check_autofix_paths(changed_files)
    if path_err:
        _reset_worktree(worktree_dir)
        return False, path_err, changed_files

    reference_lock = baseline_lock_text
    if reference_lock is None:
        head_lock_proc = run_cmd(["git", "show", "HEAD:NixOS/flake.lock"], cwd=worktree_dir, check=False)
        if head_lock_proc.returncode == 0:
            reference_lock = head_lock_proc.stdout

    lock_path = worktree_dir / "NixOS" / "flake.lock"
    if reference_lock is not None:
        if not lock_path.is_file():
            _reset_worktree(worktree_dir)
            return False, "Auto-fix deleted NixOS/flake.lock (forbidden by guardrail).", changed_files
        try:
            violations = check_flake_lock_existing_inputs_unchanged(
                reference_lock,
                lock_path.read_text(encoding="utf-8"),
            )
        except Exception as exc:
            _reset_worktree(worktree_dir)
            return False, f"Auto-fix produced invalid NixOS/flake.lock: {exc}", changed_files
        if violations:
            _reset_worktree(worktree_dir)
            return (
                False,
                f"Auto-fix modified existing NixOS/flake.lock inputs ({'; '.join(violations)}); reverted.",
                changed_files,
            )

    run_cmd(["git", "add", "--all"], cwd=worktree_dir)
    run_cmd(
        ["git", "commit", "-m", f"fix(nixos): resolve canary failure (attempt {attempt})"],
        cwd=worktree_dir,
        extra_env=git_commit_env(cfg),
    )
    run_cmd(
        ["git", "push", "origin", f"HEAD:refs/heads/{cfg.pr_branch}"],
        cwd=worktree_dir,
        timeout=120.0,
    )
    return True, f"Committed and pushed fix ({', '.join(changed_files)}).", changed_files


def update_pr_risk_header(pr_body: str, risk_line: str) -> str:
    if re.search(r"(?im)^\*\*Risk:\*\*", pr_body):
        return re.sub(r"(?im)^\*\*Risk:\*\*.*$", f"**Risk:** {risk_line}", pr_body, count=1)
    return f"**Risk:** {risk_line}\n\n{pr_body}"


def annotate_autofix_risk(analysis: dict[str, str], fix_count: int) -> dict[str, str]:
    """Ensure PRs with automated canary fixes clearly flag review need in the Risk line."""
    current = analysis["risk"]
    score = parse_risk_score(current)
    label = f"{fix_count} automated fix" if fix_count == 1 else f"{fix_count} automated fixes"
    if score is None or score < 5:
        new_risk = f"5/10 — Canary passed after {label}; review the fix diff before merging. (Initial: {current})"
    elif "automated fix" not in current.lower():
        new_risk = f"{current} (Canary passed after {label}; review the fix diff.)"
    else:
        return analysis
    analysis["risk"] = new_risk
    analysis["pr_body"] = update_pr_risk_header(analysis["pr_body"], new_risk)
    return analysis


def append_canary_section(pr_body: str, section_md: str) -> str:
    marker_re = re.compile(r"\n## Canary Verification\b.*", re.DOTALL)
    cleaned = marker_re.sub("", pr_body).rstrip()
    return f"{cleaned}\n\n## Canary Verification\n{section_md.strip()}\n"


def enforce_canary_or_ci_risk(
    analysis: dict[str, str],
    *,
    ci_failed: bool,
    canary_status: str,
    reason: str,
) -> dict[str, str]:
    if not ci_failed and canary_status != "FAILED":
        return analysis
    score = parse_risk_score(analysis["risk"])
    if score is None or score < 9:
        new_risk = f"10/10 — {reason}"
        analysis["risk"] = new_risk
        analysis["pr_body"] = update_pr_risk_header(analysis["pr_body"], new_risk)
    tag = "[CI FAILED]" if ci_failed else "[CANARY FAILED]"
    if tag not in analysis["pr_title"] and "[EVAL FAILED]" not in analysis["pr_title"]:
        analysis["pr_title"] = f"{analysis['pr_title']} {tag}"
    return analysis


def find_open_pr(gh_http: httpx.Client, cfg: Config) -> dict[str, Any] | None:
    resp = gh_http.get(
        f"/repos/{cfg.github_repo}/pulls",
        params={"state": "open", "head": f"{cfg.repo_owner}:{cfg.pr_branch}", "base": cfg.base_branch},
    )
    resp.raise_for_status()
    data = resp.json()
    if isinstance(data, list) and data:
        return data[0]
    return None


def upsert_pull_request(
    gh_http: httpx.Client,
    cfg: Config,
    existing_pr: dict[str, Any] | None,
    title: str,
    body: str,
) -> tuple[dict[str, Any], bool]:
    if existing_pr is not None:
        pr_num = int(existing_pr["number"])
        LOG.info("Updating existing PR #%d on %s", pr_num, cfg.pr_branch)
        resp = gh_http.patch(
            f"/repos/{cfg.github_repo}/pulls/{pr_num}",
            json={"title": title, "body": body},
        )
        resp.raise_for_status()
        return resp.json(), False

    LOG.info("Opening new PR for %s -> %s", cfg.pr_branch, cfg.base_branch)
    resp = gh_http.post(
        f"/repos/{cfg.github_repo}/pulls",
        json={
            "title": title,
            "body": body,
            "head": cfg.pr_branch,
            "base": cfg.base_branch,
            "draft": False,
        },
    )
    resp.raise_for_status()
    return resp.json(), True


def send_matrix_notification(
    cfg: Config,
    pr_obj: dict[str, Any],
    created: bool,
    check_ok: bool,
    ci_status: str,
    canary_status: str,
    risk: str,
    summary_de: str,
) -> None:
    pr_num = pr_obj.get("number")
    pr_title = str(pr_obj.get("title") or "")
    pr_url = str(pr_obj.get("html_url") or "")

    if not check_ok:
        icon = "❌ NixOS Flake-Update PR (Eval fehlgeschlagen)"
    elif ci_status in {"failed", "timeout"}:
        icon = "❌ NixOS Flake-Update PR (CI fehlgeschlagen)"
    elif canary_status == "FAILED":
        icon = "❌ NixOS Flake-Update PR (Canary fehlgeschlagen)"
    elif created:
        icon = "🚀 NixOS Flake-Update PR erstellt"
    else:
        icon = "🔄 NixOS Flake-Update PR aktualisiert"

    check_parts = [
        "✅ check-nodes.sh bestanden" if check_ok else "❌ check-nodes.sh fehlgeschlagen",
    ]
    if ci_status == "passed":
        check_parts.append("✅ runner-node CI bestanden")
    elif ci_status in {"failed", "timeout"}:
        check_parts.append(f"❌ runner-node CI ({ci_status})")

    if canary_status == "PASSED":
        check_parts.append("✅ canary-node bestanden")
    elif canary_status == "FAILED":
        check_parts.append("❌ canary-node fehlgeschlagen")
    elif canary_status == "SKIPPED":
        check_parts.append("⏭️ canary-node übersprungen")

    check_str = " | ".join(check_parts)
    plain = (
        f"{icon}: #{pr_num} — {pr_title}\n"
        f"Risk: {risk}\n"
        f"Checks: {check_str}\n"
        f"{summary_de}\n"
        f"{pr_url}"
    )
    header_html = (
        f"<p><b>{html.escape(icon)}: #{pr_num}</b> — {html.escape(pr_title)}<br>"
        f"<b>Risk:</b> {render_inline_markdown_to_matrix_html(risk)}<br>"
        f"<b>Checks:</b> {html.escape(check_str)}</p>"
    )
    summary_html = markdown_to_matrix_html(summary_de)
    link_html = f'<p><a href="{html.escape(pr_url, quote=True)}">{html.escape(pr_url)}</a></p>'
    formatted = f"{header_html}\n{summary_html}\n{link_html}"

    r_enc = urllib.parse.quote(cfg.matrix_room_id, safe="")
    txn_id = uuid.uuid4().hex
    payload = {
        "msgtype": "m.text",
        "body": plain,
        "format": "org.matrix.custom.html",
        "formatted_body": formatted,
    }
    try:
        with httpx.Client(
            headers={"Authorization": f"Bearer {cfg.matrix_access_token}"},
            timeout=httpx.Timeout(connect=10.0, read=20.0, write=20.0, pool=10.0),
        ) as client:
            resp = client.put(
                f"{cfg.matrix_homeserver}/_matrix/client/v3/rooms/{r_enc}/send/m.room.message/{txn_id}",
                json=payload,
            )
            resp.raise_for_status()
    except Exception as exc:
        LOG.warning("Failed to send Matrix notification: %s", exc)


def send_ntfy_warning(title: str, body: str) -> None:
    try:
        with httpx.Client(timeout=10.0) as client:
            client.post(
                "http://10.1.23.184:2586/homelab-alerts",
                headers={"Title": title, "Tags": "warning", "Priority": "high"},
                content=body.encode("utf-8"),
            )
    except Exception as exc:
        LOG.warning("Failed to send ntfy warning: %s", exc)


def cleanup_worktree(cfg: Config) -> None:
    if cfg.worktree_dir.exists():
        run_cmd(
            ["git", "worktree", "remove", "--force", str(cfg.worktree_dir)],
            cwd=cfg.repo_dir,
            check=False,
        )
    run_cmd(["git", "worktree", "prune"], cwd=cfg.repo_dir, check=False)


def run_canary_pipeline(
    gh_http: httpx.Client,
    cfg: Config,
    analysis: dict[str, str],
    *,
    main_sha: str,
    pr_head_sha: str,
    evidence_md: str,
    nix_env: dict[str, str],
) -> tuple[str, str, list[str], bool]:
    """Wait for runner-node CI and run live canary tests with bounded auto-fix and guaranteed cleanup."""
    ci_status = "skipped"
    canary_status = "SKIPPED"
    canary_notes: list[str] = []
    pr_needs_update = False
    canary_branch_pushed = False
    canary_vm_dirty = False
    lock_file = cfg.worktree_dir / "NixOS" / "flake.lock"
    baseline_lock_text = lock_file.read_text(encoding="utf-8") if lock_file.is_file() else None

    try:
        ci_res = wait_for_ci_check(gh_http, cfg, pr_head_sha)
        ci_status = str(ci_res["status"])
        if not ci_res["ok"]:
            canary_status = "SKIPPED"
            canary_notes.append(f"- ❌ {ci_res['detail']}")
            canary_notes.append("- Skipped `canary-node` test because `nixos-check.yml` did not pass.")
            enforce_canary_or_ci_risk(
                analysis,
                ci_failed=True,
                canary_status=canary_status,
                reason=str(ci_res["detail"]),
            )
            analysis["summary_de"] = (
                f"{analysis['summary_de']} CI-Prüfung auf `runner-node` schlug fehl ({ci_status}); "
                "Canary-Test wurde übersprungen."
            )
            return ci_status, canary_status, canary_notes, True

        canary_notes.append(f"- ✅ {ci_res['detail']}")
        fix_history: list[str] = []
        committed_fixes = 0
        fix_attempts_used = 0
        verify_round = 0

        while True:
            # Ensure testing-canary-node does not exist before syncing main and taking pre-canary snapshot.
            delete_remote_branch(cfg, cfg.canary_branch)

            try:
                prep = run_agy_canary_prepare(cfg, cfg.worktree_dir, main_sha)
            except Exception as exc:
                LOG.exception("Canary prepare crashed")
                canary_vm_dirty = True
                canary_status = "FAILED"
                canary_notes.append(f"- ❌ Canary baseline setup crashed: `{str(exc)[:300]}`")
                enforce_canary_or_ci_risk(
                    analysis,
                    ci_failed=False,
                    canary_status="FAILED",
                    reason="canary-node baseline preparation crashed before testing.",
                )
                analysis["summary_de"] = (
                    f"{analysis['summary_de']} Canary-Vorbereitung auf `canary-node` ist abgebrochen. "
                    "Bitte PR prüfen."
                )
                pr_needs_update = True
                break

            if prep["status"] == "SKIPPED":
                canary_status = "SKIPPED"
                canary_notes.append(f"- ⏭️ Canary skipped: {prep['detail']}")
                analysis["summary_de"] = (
                    f"{analysis['summary_de']} Canary-Test auf `canary-node` wurde übersprungen."
                )
                pr_needs_update = True
                break

            if prep["status"] != "READY":
                canary_vm_dirty = True
                canary_status = "FAILED"
                canary_notes.append(f"- ❌ Canary baseline setup failed: {prep['detail']}")
                enforce_canary_or_ci_risk(
                    analysis,
                    ci_failed=False,
                    canary_status="FAILED",
                    reason="canary-node failed baseline preparation before switching.",
                )
                analysis["summary_de"] = (
                    f"{analysis['summary_de']} Canary-Vorbereitung auf `canary-node` schlug fehl. "
                    "Bitte Diagnose im PR prüfen."
                )
                pr_needs_update = True
                break

            canary_vm_dirty = True
            LOG.info("Pushing %s to origin/%s", pr_head_sha[:10], cfg.canary_branch)
            run_cmd(
                ["git", "push", "--force", "origin", f"HEAD:refs/heads/{cfg.canary_branch}"],
                cwd=cfg.worktree_dir,
                timeout=120.0,
            )
            canary_branch_pushed = True

            try:
                verify = run_agy_canary_verify(cfg, cfg.worktree_dir, pr_head_sha, verify_round)
            except Exception as exc:
                LOG.exception("Canary verify crashed")
                canary_status = "FAILED"
                canary_notes.append(f"- ❌ Canary verification crashed: `{str(exc)[:300]}`")
                enforce_canary_or_ci_risk(
                    analysis,
                    ci_failed=False,
                    canary_status="FAILED",
                    reason="canary-node verification crashed unexpectedly.",
                )
                analysis["summary_de"] = (
                    f"{analysis['summary_de']} Canary-Verifikation auf `canary-node` ist unerwartet abgebrochen. "
                    "Bitte PR prüfen."
                )
                pr_needs_update = True
                break

            if verify["cleaned_up"] == "yes":
                canary_vm_dirty = False

            delete_remote_branch(cfg, cfg.canary_branch)
            canary_branch_pushed = False

            if verify["status"] == "PASSED":
                canary_status = "PASSED"
                canary_notes.append(
                    f"- ✅ **Canary Passed** on `canary-node` (`10.1.23.208`, VMID `104`, "
                    f"commit `{pr_head_sha[:10]}`, reboot tested: `{verify['reboot_tested']}`)."
                )
                canary_notes.append(verify["report"])
                if fix_history:
                    canary_notes.append("### Auto-Fix Attempts Applied")
                    canary_notes.extend(fix_history)
                    annotate_autofix_risk(analysis, committed_fixes or len(fix_history))
                    analysis["summary_de"] = (
                        f"{analysis['summary_de']} Canary-Test auf `canary-node` nach "
                        f"{committed_fixes or len(fix_history)} automatischem Fix bestanden."
                    )
                else:
                    analysis["summary_de"] = (
                        f"{analysis['summary_de']} Canary-Test auf `canary-node` bestanden "
                        f"(Reboot getestet: {verify['reboot_tested']})."
                    )
                pr_needs_update = True
                break

            # Canary failed on this round
            canary_status = "FAILED"
            if fix_attempts_used >= cfg.canary_max_fix_attempts:
                canary_notes.append(
                    f"- ❌ **Canary Failed** on `{pr_head_sha[:10]}` after {fix_attempts_used} auto-fix attempt(s)."
                )
                canary_notes.append(verify["report"])
                canary_notes.append(f"### Diagnosis\n{verify['diagnosis']}")
                if fix_history:
                    canary_notes.append("### Auto-Fix Attempts")
                    canary_notes.extend(fix_history)
                enforce_canary_or_ci_risk(
                    analysis,
                    ci_failed=False,
                    canary_status="FAILED",
                    reason=f"Live canary-node verification failed after {fix_attempts_used} auto-fix attempt(s).",
                )
                analysis["summary_de"] = (
                    f"{analysis['summary_de']} Canary-Test auf `canary-node` fehlgeschlagen "
                    f"(nach {fix_attempts_used} Fix-Versuchen). Bitte Diagnose im PR prüfen."
                )
                pr_needs_update = True
                break

            # Ensure canary-node is rolled back and stopped BEFORE autofix runs.
            if canary_vm_dirty:
                if run_agy_canary_cleanup(cfg, cfg.worktree_dir):
                    canary_vm_dirty = False

            # Attempt bounded log-driven NixOS auto-fix; retry within budget if local validation rejects.
            fix_committed = False
            last_rejection = ""
            while fix_attempts_used < cfg.canary_max_fix_attempts:
                fix_attempts_used += 1
                fix_num = fix_attempts_used
                try:
                    fix_res = run_agy_canary_autofix(
                        cfg,
                        cfg.worktree_dir,
                        fix_num,
                        verify["diagnosis"],
                        verify["report"],
                        evidence_md,
                        previous_error=last_rejection,
                    )
                except Exception as exc:
                    fix_history.append(f"- Fix {fix_num} crashed: `{str(exc)[:250]}`")
                    canary_notes.append(f"- ❌ **Canary Failed** on `{pr_head_sha[:10]}`.")
                    canary_notes.append(verify["report"])
                    canary_notes.append(f"### Diagnosis\n{verify['diagnosis']}")
                    canary_notes.append("### Auto-Fix Attempts")
                    canary_notes.extend(fix_history)
                    enforce_canary_or_ci_risk(
                        analysis,
                        ci_failed=False,
                        canary_status="FAILED",
                        reason="Live canary-node test failed and auto-fix crashed.",
                    )
                    analysis["summary_de"] = (
                        f"{analysis['summary_de']} Canary-Test fehlgeschlagen und Auto-Fix abgebrochen."
                    )
                    pr_needs_update = True
                    return ci_status, canary_status, canary_notes, pr_needs_update

                if fix_res["applied"] != "yes":
                    fix_history.append(f"- Fix {fix_num} declined: {fix_res['summary']}")
                    canary_notes.append(f"- ❌ **Canary Failed** on `{pr_head_sha[:10]}` (no safe fix).")
                    canary_notes.append(verify["report"])
                    canary_notes.append(f"### Diagnosis\n{verify['diagnosis']}")
                    canary_notes.append("### Auto-Fix Attempts")
                    canary_notes.extend(fix_history)
                    enforce_canary_or_ci_risk(
                        analysis,
                        ci_failed=False,
                        canary_status="FAILED",
                        reason="Live canary-node test failed; no safe fix was possible within the auto-fix guardrails.",
                    )
                    analysis["summary_de"] = (
                        f"{analysis['summary_de']} Canary-Test auf `canary-node` fehlgeschlagen; "
                        "kein sicherer Fix im Rahmen der Auto-Fix-Regeln möglich."
                    )
                    pr_needs_update = True
                    return ci_status, canary_status, canary_notes, pr_needs_update

                committed, commit_detail, _ = validate_and_commit_autofix(
                    cfg,
                    cfg.worktree_dir,
                    fix_num,
                    nix_env,
                    baseline_lock_text=baseline_lock_text,
                )
                if committed:
                    fix_committed = True
                    committed_fixes += 1
                    pr_head_sha = run_cmd(["git", "rev-parse", "HEAD"], cwd=cfg.worktree_dir).stdout.strip()
                    fix_history.append(
                        f"- Fix {fix_num} (`{pr_head_sha[:10]}`): {fix_res['summary']} ({commit_detail})"
                    )
                    break

                fix_history.append(f"- Fix {fix_num} rejected: {commit_detail}")
                last_rejection = commit_detail

            if not fix_committed:
                canary_notes.append(f"- ❌ **Canary Failed** on `{pr_head_sha[:10]}`.")
                canary_notes.append(verify["report"])
                canary_notes.append(f"### Diagnosis\n{verify['diagnosis']}")
                canary_notes.append("### Auto-Fix Attempts")
                canary_notes.extend(fix_history)
                enforce_canary_or_ci_risk(
                    analysis,
                    ci_failed=False,
                    canary_status="FAILED",
                    reason=f"Live canary-node test failed and auto-fix was rejected: {last_rejection}",
                )
                analysis["summary_de"] = (
                    f"{analysis['summary_de']} Canary-Test fehlgeschlagen; Auto-Fix verworfen."
                )
                pr_needs_update = True
                break

            ci_retry = wait_for_ci_check(gh_http, cfg, pr_head_sha)
            ci_status = str(ci_retry["status"])
            if not ci_retry["ok"]:
                canary_notes.append(f"- ❌ {ci_retry['detail']}")
                canary_notes.append("### Auto-Fix Attempts")
                canary_notes.extend(fix_history)
                enforce_canary_or_ci_risk(
                    analysis,
                    ci_failed=True,
                    canary_status="FAILED",
                    reason=str(ci_retry["detail"]),
                )
                analysis["summary_de"] = (
                    f"{analysis['summary_de']} Auto-Fix scheiterte an der `runner-node` CI-Prüfung."
                )
                pr_needs_update = True
                break

            verify_round += 1

        return ci_status, canary_status, canary_notes, pr_needs_update

    finally:
        if canary_branch_pushed:
            delete_remote_branch(cfg, cfg.canary_branch)
        if canary_vm_dirty and cfg.worktree_dir.exists():
            run_agy_canary_cleanup(cfg, cfg.worktree_dir)


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,
    )

    cfg = Config.from_env()
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    today_str = dt.datetime.now().strftime("%Y-%m-%d")

    gh_http = httpx.Client(
        base_url="https://api.github.com",
        headers={
            "Authorization": f"Bearer {cfg.github_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "nixos-flake-updater",
        },
        timeout=httpx.Timeout(connect=10.0, read=30.0, write=30.0, pool=10.0),
    )

    try:
        LOG.info("Fetching origin in %s", cfg.repo_dir)
        run_cmd(["git", "fetch", "origin", "--prune"], cwd=cfg.repo_dir, timeout=120.0)

        main_sha = run_cmd(
            ["git", "rev-parse", f"origin/{cfg.base_branch}"],
            cwd=cfg.repo_dir,
            timeout=30.0,
        ).stdout.strip()

        cleanup_worktree(cfg)
        LOG.info("Creating detached worktree at %s from origin/%s", cfg.worktree_dir, cfg.base_branch)
        run_cmd(
            [
                "git",
                "worktree",
                "add",
                "--detach",
                str(cfg.worktree_dir),
                f"origin/{cfg.base_branch}",
            ],
            cwd=cfg.repo_dir,
            timeout=120.0,
        )

        nixos_dir = cfg.worktree_dir / "NixOS"
        lock_path = nixos_dir / "flake.lock"
        old_lock_text = lock_path.read_text(encoding="utf-8")
        old_lock = parse_flake_lock(lock_path)
        nix_env = {"NIX_CONFIG": f"access-tokens = github.com={cfg.github_token}"}

        nodes = list_flake_nodes(nixos_dir, nix_env=nix_env)
        LOG.info("Found %d NixOS nodes: %s", len(nodes), ", ".join(nodes))

        LOG.info("Running `nix flake update` in %s", nixos_dir)
        run_cmd(["nix", "flake", "update"], cwd=nixos_dir, timeout=300.0, extra_env=nix_env)
        new_lock_text = lock_path.read_text(encoding="utf-8")

        if new_lock_text == old_lock_text:
            LOG.info("NixOS/flake.lock is already up to date; nothing to do.")
            return 0

        existing_pr = find_open_pr(gh_http, cfg)
        if existing_pr is not None:
            pr_branch_ref = f"origin/{cfg.pr_branch}"
            pr_lock_proc = run_cmd(
                ["git", "show", f"{pr_branch_ref}:NixOS/flake.lock"],
                cwd=cfg.repo_dir,
                check=False,
            )
            anc_proc = run_cmd(
                ["git", "merge-base", "--is-ancestor", f"origin/{cfg.base_branch}", pr_branch_ref],
                cwd=cfg.repo_dir,
                check=False,
            )
            if (
                pr_lock_proc.returncode == 0
                and pr_lock_proc.stdout == new_lock_text
                and anc_proc.returncode == 0
            ):
                LOG.info(
                    "Open PR #%s already matches the updated flake.lock and includes origin/%s; exiting.",
                    existing_pr["number"],
                    cfg.base_branch,
                )
                return 0

        new_lock = parse_flake_lock(lock_path)

        # Snapshot BEFORE by temporarily restoring old flake.lock
        LOG.info("Snapshotting BEFORE node package versions and warnings")
        lock_path.write_text(old_lock_text, encoding="utf-8")
        before_nodes = snapshot_nodes(nixos_dir, nodes, nix_env=nix_env)

        # Restore updated flake.lock and run full check + AFTER snapshots
        lock_path.write_text(new_lock_text, encoding="utf-8")
        check_ok, check_output, failed_nodes = run_check_nodes(cfg.worktree_dir, nix_env=nix_env)
        LOG.info("check-nodes.sh completed (ok=%s, failed=%s)", check_ok, failed_nodes)

        LOG.info("Snapshotting AFTER node package versions and warnings")
        after_nodes = snapshot_nodes(nixos_dir, nodes, nix_env=nix_env)

        # Fetch GitHub compare metadata for changed inputs
        compare_info: dict[str, dict[str, Any]] = {}
        for name in sorted(set(old_lock) | set(new_lock)):
            o = old_lock.get(name, {})
            n = new_lock.get(name, {})
            if o.get("rev") and n.get("rev") and o.get("rev") != n.get("rev"):
                owner = n.get("owner") or o.get("owner")
                repo = n.get("repo") or o.get("repo")
                if owner and repo:
                    compare_info[name] = fetch_github_compare(
                        gh_http,
                        owner,
                        repo,
                        o["rev"],
                        n["rev"],
                        include_commits=(name in SMALL_COMPARE_INPUTS),
                    )

        report = compute_diff_report(
            old_lock=old_lock,
            new_lock=new_lock,
            before_nodes=before_nodes,
            after_nodes=after_nodes,
            check_ok=check_ok,
            check_output=check_output,
            failed_nodes=failed_nodes,
            compare_info=compare_info,
        )
        evidence_md = render_evidence_markdown(report)
        evidence_path = cfg.state_dir / "last-evidence.md"
        evidence_path.write_text(evidence_md, encoding="utf-8")
        (cfg.state_dir / "last-evidence.json").write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

        # Commit NixOS/flake.lock and force-push to rolling branch
        commit_msg = f"chore(nixos): weekly flake update ({today_str})"
        run_cmd(["git", "add", "NixOS/flake.lock"], cwd=cfg.worktree_dir)
        run_cmd(
            ["git", "commit", "-m", commit_msg],
            cwd=cfg.worktree_dir,
            extra_env=git_commit_env(cfg),
        )
        pr_head_sha = run_cmd(["git", "rev-parse", "HEAD"], cwd=cfg.worktree_dir).stdout.strip()
        LOG.info("Pushing commit %s to origin/%s", pr_head_sha[:10], cfg.pr_branch)
        run_cmd(
            ["git", "push", "--force", "origin", f"HEAD:refs/heads/{cfg.pr_branch}"],
            cwd=cfg.worktree_dir,
            timeout=120.0,
        )

        # Run agy breaking-change & risk analysis (with safe fallback)
        try:
            analysis = run_agy_analysis(cfg, cfg.worktree_dir, evidence_path, evidence_md, today_str)
        except Exception as exc:
            LOG.exception("agy analysis failed; falling back to deterministic PR body")
            send_ntfy_warning(
                "NixOS flake updater: agy analysis fallback",
                f"PR on {cfg.pr_branch} opened with raw diff because agy analysis failed: {exc}",
            )
            analysis = build_fallback_analysis(report, evidence_md, today_str, str(exc))

        analysis = enforce_failure_risk(analysis, report)

        pr_obj, created = upsert_pull_request(
            gh_http,
            cfg,
            existing_pr,
            analysis["pr_title"],
            analysis["pr_body"],
        )
        LOG.info(
            "%s PR #%s (%s) — initial Risk: %s",
            "Opened" if created else "Updated",
            pr_obj.get("number"),
            pr_obj.get("html_url"),
            analysis["risk"],
        )

        ci_status = "skipped"
        canary_status = "SKIPPED"
        canary_notes: list[str] = []
        pr_needs_update = False

        if not check_ok:
            canary_notes.append(
                "- Skipped `runner-node` CI wait and `canary-node` test because local `./NixOS/check-nodes.sh` failed."
            )
        elif not cfg.canary_enabled:
            canary_notes.append("- Live `canary-node` verification is disabled (`CANARY_ENABLED=false`).")
        else:
            ci_status, canary_status, canary_notes, pr_needs_update = run_canary_pipeline(
                gh_http,
                cfg,
                analysis,
                main_sha=main_sha,
                pr_head_sha=pr_head_sha,
                evidence_md=evidence_md,
                nix_env=nix_env,
            )

        if pr_needs_update and canary_notes:
            analysis["pr_body"] = append_canary_section(analysis["pr_body"], "\n".join(canary_notes))
            pr_obj, _ = upsert_pull_request(
                gh_http,
                cfg,
                pr_obj,
                analysis["pr_title"],
                analysis["pr_body"],
            )
            LOG.info(
                "Updated PR #%s with canary result (%s) — final Risk: %s",
                pr_obj.get("number"),
                canary_status,
                analysis["risk"],
            )

        send_matrix_notification(
            cfg=cfg,
            pr_obj=pr_obj,
            created=created,
            check_ok=check_ok,
            ci_status=ci_status,
            canary_status=canary_status,
            risk=analysis["risk"],
            summary_de=analysis["summary_de"],
        )
        return 0

    finally:
        cleanup_worktree(cfg)
        gh_http.close()


if __name__ == "__main__":
    raise SystemExit(main())
