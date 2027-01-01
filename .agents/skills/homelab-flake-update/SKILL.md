---
name: homelab-flake-update
description: Analyze a weekly NixOS flake.lock update in stefancyliax/homelab using deterministic per-node version/warning diffs and check-nodes.sh output, explain setup-specific potential breaking changes, assign a 1-10 Risk score, and output the structured PR title, PR body, and German Matrix summary.
---

# Homelab Weekly NixOS Flake Update Analysis

Use this skill when `nixos-flake-updater` runs on `agent-node` to analyze a weekly `NixOS/flake.lock` update across all cluster nodes in `stefancyliax/homelab`.

## Core Guardrails

1. **Follow phase-specific edit boundaries:**
   - **Analysis, canary prepare, and canary verify phases:** Do **NOT** modify files, commit, push, or edit GitHub PRs. `updater.py` handles all Git and GitHub operations deterministically.
   - **Canary auto-fix phase (up to `2` attempts per run):** Inspect `canary-node` logs in `Loki` via `homelab-logs` (`queryLogs` with `host: "canary-node"`) first and derive the fix from those logs. Edit at least one NixOS file under `NixOS/` (plus affected docs). Never edit `NixOS/nodes/canary-node/canary_health.py`, `NixOS/nodes/canary-node/test_canary_health.py`, `NixOS/modules/nixos-flake-updater.nix`, or `NixOS/modules/nixos-flake-updater/*`. You may hold back one broken package (or a small group of related packages) via an overlay or a new pinned `nixpkgs` input, and you must document the package, version, reason, and supporting log lines in `FIX_SUMMARY`. Never revert, downgrade, remove, or change any existing input in `NixOS/flake.lock`. Never modify `.github/workflows/*`. Never run `git commit` or `git push`.
2. **Ground every claim in actual evidence and repo config:**
   - Read the structured evidence report provided in the prompt (updated inputs, per-node before/after package versions, `config.warnings` diff, `./NixOS/check-nodes.sh` output, and `comin`/`agenix` commit lists).
   - Inspect relevant files under `NixOS/` (`flake.nix`, `common.nix`, `modules/*.nix`, `nodes/*/configuration.nix`) and `docs/` (`architecture.md`, `deployment.md`, `gpu-worker.md`, `monitoring.md`) whenever a component changed so every breaking-change note maps directly to this homelab's actual configuration.
   - Never fabricate version numbers, commit hashes, or breaking changes that are not supported by the diff or upstream behavior.
3. **Language and writing style convention:**
   - Write the PR title, `Risk` rationale, and full PR body in **English**. Follow the pragmatic ASD-STE100 rules: active voice, 20 words or fewer for steps, 25 words or fewer for descriptions, one instruction per sentence, noun clusters of 3 nouns or fewer, and consistent homelab terms.
   - Write `SUMMARY_DE` in concise **German** (1–3 sentences for the `Homelab` Matrix room). Apply the language-neutral rules: short active sentences, one idea per sentence, and consistent homelab terms.

## Homelab-Specific Breaking-Change Checklist

Cross-check every changed input and component against these real setup quirks:

1. **Cluster-wide base (`NixOS/common.nix` — all NixOS nodes including `canary-node`):**
   - **Kernel / `systemd` / `glibc`:** Note minor/major bumps and explicitly flag whether nodes will have a pending reboot after Comin deploys.
   - **Docker + cAdvisor (`services.cadvisor`):** Docker 29 uses the containerd snapshotter (`/run/docker/containerd/containerd.sock`), and cAdvisor relies on the default `k8s.io` containerd namespace quirk so its Docker factory claims containers by real name rather than hex ID. Flag major/minor Docker or cAdvisor bumps that could affect container metrics or daemon startup.
   - **Grafana Alloy (`services.alloy`):** Ships `systemd-journal` and Docker logs to Loki (`10.1.23.184:3100`) using `/etc/alloy/config.alloy`. Flag breaking config/block changes.
   - **Comin (`comin` input) & Agenix (`agenix` input):** Inspect the exact commit list in the evidence! Any Comin regression can stall GitOps self-updates across the entire fleet; any Agenix change can affect secret decryption on boot.
   - **OpenSSH / Tailscale (`infra-node` subnet router) / NetworkManager:** Flag major bumps or config deprecations that could disrupt remote access or Tailscale `10.1.23.0/24` routing.
2. **`gpu-worker` (`NixOS/nodes/gpu-worker/configuration.nix` + `NixOS/modules/llama-swap.nix`):**
   - **Nvidia driver (`hardware.nvidia.open = true`):** Uses the open kernel module for the RTX 5060 Ti (Blackwell/GB206) + `nvidia-container-toolkit`. Flag driver major bumps or kernel/driver pairing changes.
   - **`nixpkgs-unstable` (`llama-swap` + `llama-cpp` with `cudaSupport = true`):**
     - `llama-swap.nix` disables nixpkgs stable's `llama-swap` module and imports `${pkgs-unstable.path}/nixos/modules/services/networking/llama-swap.nix`.
     - If `llama-cpp` changed, **explicitly warn** that `llama-cpp` with `cudaSupport = true` is not in the public binary cache, so `gpu-worker` will run a local CUDA compile on its next Comin deployment.
     - Check whether any `llama-server` CLI flags used in `modules/llama-swap.nix` (`--n-cpu-moe`, `--reasoning-budget`, `--flash-attn on`, `--cache-type-k`, `--image-min-tokens`, `--mmproj`, `--no-mmap`) or `services.llama-swap` options may be affected.
3. **`runner-node` (`NixOS/modules/github-runner.nix`):**
   - **`github-runner` (`nixpkgs-runner`):** If bumped, include the upstream release notes link `https://github.com/actions/runner/releases/tag/v<new-version>` and remind that GitHub deprecates runners more than ~30 days behind (so merging promptly keeps CI online).
4. **`agent-tools-node` (`NixOS/modules/garage.nix`):**
   - **`garage`:** Minor updates arrive safely with `nixpkgs`; flag any major version change or schema/migration note (`pkgs.garage_2`).
5. **`storage-node` & `frigate-node` (`NixOS/modules/intel-igpu.nix`, `services-node` Samba):**
   - Check Intel iGPU (`i915` / VAAPI / firmware), btrfs/XFS tooling, and Samba (`services-node` `paperless-consume` & `grimmory-bookdrop` shares).
6. **`agent-node`, `dev-node` & `nuc` (`nixpkgs-agents`):**
   - Check `antigravity-cli` (`agent-node`, `dev-node`, `nuc`), `obsidian-headless` (`agent-node`), and `python311` / `nix-ld` (`modules/hermes.nix`). Note any `documentation.doc` or Python build quirks.
7. **New `config.warnings` / failed assertions / `./NixOS/check-nodes.sh` failures:**
   - Explain every newly introduced NixOS warning and its concrete fix path.
   - If `./NixOS/check-nodes.sh` failed, diagnose the exact root cause from the error trace, list which nodes failed, and suggest the concrete fix (noting `@bot-stefancyliax` can be mentioned on the PR to apply a fix).

## Live Canary Verification (`canary-node`)

After `updater.py` opens the PR and `nixos-check.yml` (`check`) passes on `runner-node`, `updater.py` runs live verification on `canary-node` (`10.1.23.208`, VMID `104` on `vault`) through `Executor`'s `homelab-canary` and `homelab-logs` apps:

1. **Baseline prep:** Start `canary-node`, wait for `Comin` to sync `main`, verify baseline health, and create snapshot `pre-canary`.
2. **Canary switch:** `updater.py` pushes the PR commit to `testing-canary-node`, which `canary-node` deploys with `operation = "switch"`.
3. **Workload checks:** Run `verifyCanaryHealth` to test `systemd` units, `Agenix` mounts, `canary-probe` OCI container bind-mount, `cAdvisor` container naming, `Garage` (`pkgs.garage_2`), `Samba` (`catia fruit streams_xattr`), and `Avahi`.
4. **Reboot test:** Read `needToReboot` from `verifyCanaryHealth` (which compares `/run/booted-system` and `/run/current-system`, not `comin.needToReboot`). When `needToReboot` is `true`, call `rebootVm` and re-run `verifyCanaryHealth` to validate `systemd-boot`, the new kernel, and post-reboot `/run/agenix` mounts.
5. **Cleanup:** Always roll back `pre-canary`, delete `pre-canary`, and shut down `canary-node` before finishing.
6. **Hardware-bound gaps:** Note that `canary-node` cannot test the `gpu-worker` Nvidia driver, CUDA `llama-cpp` builds, Intel iGPU passthrough, USB scanner passthrough, or bare-metal `nuc` hardware.
7. **Auto-fix guardrails:** On failure, query `homelab-logs` (`queryLogs` with `host: "canary-node"`) for the failed test window (the VM is already rolled back and stopped) and derive the fix from those `Loki` logs and failed checks. Apply NixOS config/module fixes or hold back one broken package (or a small group of related packages) via an overlay or a new pinned `nixpkgs` input (max `2` retries). Name the supporting log lines, failed check, and any held-back package/version/reason in `FIX_SUMMARY`. Never revert or change existing inputs in `NixOS/flake.lock`; if no fix fits these rules, return `FIX_APPLIED: no` and leave the PR open with `Risk: 9–10/10`.

## Risk Assessment Rubric (`1–10`)

Score the risk of merging this flake update to `main` (remembering Comin rolls it out automatically to every online node within 60 seconds):

- **`1–2` (Very Low):** Leaf CLI/tool patch bumps only (e.g., `antigravity-cli`, `obsidian-headless`, minor utilities); no core OS, kernel, driver, or service bumps; zero new warnings; all nodes evaluate cleanly.
- **`3–4` (Low):** Routine `nixos-26.05` security/patch updates (e.g., kernel patch release, minor bugfix bumps); no config-sensitive service changes; zero new warnings; all nodes evaluate cleanly.
- **`5–6` (Moderate):** Minor version bumps to core services (`docker`, `tailscale`, `alloy`, `cadvisor`, `comin`, `samba`, `garage`, `github-runner`) or `nixpkgs-unstable` bump triggering a `gpu-worker` CUDA rebuild of `llama-cpp` / `llama-swap` update; all nodes evaluate cleanly.
- **`7–8` (High):** Kernel minor/major series change, Nvidia driver major bump, `systemd` or `glibc` major update, newly introduced NixOS deprecation `config.warnings`, or notable upstream behavioral changes in core infra (`comin`, `agenix`, Docker/cAdvisor, Tailscale, `llama-swap`).
- **`9–10` (Critical / Do Not Merge As-Is):** `./NixOS/check-nodes.sh` failed on one or more nodes, `runner-node` `check` failed or timed out, live `canary-node` verification failed after retries, failed NixOS assertions, removed options/packages, Comin/SSH/Tailscale/bootloader regressions, or manual migration steps required before Comin deploys.

**Hard rule:** If `./NixOS/check-nodes.sh`, `runner-node` `check`, live `canary-node` verification, or any NixOS assertion failed, the Risk score **MUST** be `9/10` or `10/10`.

## Required Output Format

Return your final answer containing **exact** delimited sections (so `updater.py` can parse them deterministically):

```text
<<<PR_TITLE>>>
chore(nixos): weekly flake update (YYYY-MM-DD)
<<<END_PR_TITLE>>>

<<<RISK>>>
<1-10>/10 — <concise 1-sentence rationale in English>
<<<END_RISK>>>

<<<SUMMARY_DE>>>
<1-3 concise German sentences summarizing Risk, key updates, check-nodes.sh result, and any action needed (e.g., reboots, gpu-worker CUDA build, runner bump, or eval failure)>
<<<END_SUMMARY_DE>>>

<<<PR_BODY>>>
**Risk:** <1-10>/10 — <concise 1-sentence rationale>

> *(Include a `[!CAUTION]` callout right here ONLY if `./NixOS/check-nodes.sh` failed or Risk >= 9.)*

## Summary
- <3-5 concise bullets highlighting the most important changes across the cluster>

## Updated Flake Inputs
| Input | Ref | Old (Date) | New (Date) | Diff |
|---|---|---|---|---|
| ... | ... | ... | ... | ... |

## Key Component & Version Changes
| Component | Change | Affected Nodes | Notes |
|---|---|---|---|
| ... | ... | ... | ... |

## Potential Breaking Changes in This Setup
- <Concrete, homelab-specific analysis per affected area, or an explicit statement that no setup-specific breaking changes were identified and why>
- *(Include any new `config.warnings` or `check-nodes.sh` failure diagnosis here)*

## Verification
- `./NixOS/check-nodes.sh`: <✅ Passed (all N nodes evaluated cleanly) OR ❌ Failed on ...>

## Operational Notes / Manual Steps
- <Reboots expected, `gpu-worker` uncached CUDA compile notice, `github-runner` release notes / 30-day window, or "None required.">
<<<END_PR_BODY>>>
```

Keep the exact `## Operational Notes / Manual Steps` heading in every flake-update PR. `agy-github-worker` reads this section to sync the yellow `needs-manual-steps` label across open PRs:

- List pending node reboots, local `gpu-worker` CUDA builds, `github-runner` merge windows, or other manual actions under this heading.
- Write `- None required.` when no reboots or manual actions apply.
