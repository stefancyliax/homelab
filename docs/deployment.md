# Deployment

This document covers how the homelab is deployed and managed — from NixOS system configurations to application containers. Everything follows a GitOps model where this repository is the single source of truth.

## NixOS Provisioning

All Linux-based nodes (aside from HAOS and the NAS) are provisioned using NixOS for reproducible, declarative configurations.

### Flake Structure

The NixOS configurations live in the `NixOS/` directory and are managed as a Nix Flake:

```
NixOS/
├── flake.nix       # Flake entry point, defines inputs (nixpkgs, agenix, comin, ...)
├── flake.lock      # Pinned dependency versions
├── common.nix      # Shared base config (Docker, QEMU guest agent, monitoring, base packages)
├── nodes/          # Per-node configurations
│   ├── infra-node/
│   ├── services-node/
│   ├── gpu-worker/
│   └── runner-node/
├── modules/        # Reusable NixOS modules
│   ├── dockhand.nix
│   ├── hawser.nix
│   └── github-runner.nix
├── secrets/        # Agenix-encrypted secret files (.age)
└── secrets.nix     # Maps SSH public keys to secret files for decryption
```


### Comin (Pull Model)

For nodes that are frequently offline (like the `gpu-worker`), a push model would time out and fail the CI pipeline. These nodes instead run the [Comin](https://github.com/nlewo/comin) service, which:

1. Authenticates to Git when the node powers on.
2. Fetches the latest flake updates automatically.
3. Applies them without manual intervention.

This cleanly decouples intermittent nodes from the rigid timeouts of centralized push deployments. All nodes load `comin.overlays.default` and `comin.nixosModules.comin` through `baseModules` in `NixOS/flake.nix`.

#### Why Migrate All Nodes to Comin?
We are actively transitioning the entire cluster away from Colmena towards Comin for the following architectural benefits:
- **Better Version Handling:** Native Comin deployments accurately stamp the OS with the Git Flake commit. Colmena-deployed hosts often generically show "25.11pre-git" without workarounds.
- **Improved Security (No Centralized Push):** We no longer need a central GitHub Actions runner storing SSH private keys with root access to every single node.
- **Resilience:** Comin natively handles intermittent nodes (like the GPU worker) entering and leaving the network without breaking CI pipelines.
- **Architectural Alignment:** Using a single, unified deployment model across all nodes reduces operational overhead.
- **Native Syntax:** Pull-based deployment allows us to completely omit Colmena-specific syntax (`colmenaHive` mapping and `deployment` attributes), returning fully to standard `nixosConfigurations`.

### Secrets Management (Agenix)

[Agenix](https://github.com/ryantm/agenix) encrypts secrets at rest in the repository using SSH public keys. At deployment time, NixOS decrypts them using the host's private SSH key.

- **`secrets.nix`**: Maps which SSH public keys (host keys + user keys) can decrypt which secret files.
- **`secrets/*.age`**: The encrypted secret payloads (e.g., `hawser-token.age`).
- Secrets are referenced in NixOS configs via `age.secrets.<name>.file` and made available as files on the target system.

#### Creating or Editing Secrets

Agenix is not installed globally — run it via `nix run` from the `NixOS/` directory:

```bash
cd NixOS

# Create or edit a secret (agenix runs with `set -u`, so set EDITOR explicitly if unset)
EDITOR=vim nix run github:ryantm/agenix -- -e secrets/<secret-name>.age

# Re-key all secrets (needed after adding a new host key to secrets.nix)
nix run github:ryantm/agenix -- -r
```

> [!IMPORTANT]
> You must add the secret entry to `secrets.nix` **before** running `agenix -e`. Agenix reads `secrets.nix` to determine which SSH public keys to encrypt the secret for.

To generate a random secret and encrypt it in one step:

```bash
openssl rand -hex 32 | nix run github:ryantm/agenix -- -e secrets/<secret-name>.age
```

### VM Templating & Cloning

When cloning a baseline NixOS VM into a Proxmox template, hardware-tied state must be wiped to avoid conflicts (Tailscale IP allocation, Agenix decryption, etc.):

```bash
# Run on the base VM right before converting to a template
sudo rm /etc/machine-id
sudo rm /etc/ssh/ssh_host_*
sudo shutdown now
```

> [!NOTE]
> NixOS automatically generates fresh SSH host keys and a new `machine-id` on the first boot of a cloned VM.

## Application Deployment

The application layer uses a GitOps pull-model via Docker Compose, orchestrated by Dockhand and Hawser.

### Workflow

1. Docker Compose files are maintained in this repository under `infra-stack/` and `services-stack/`.
2. When code is pushed to `main`, a GitHub Actions workflow fires on the self-hosted runner.
3. The runner triggers Dockhand's internal REST webhooks.
4. Dockhand pulls the updated configurations from Git and routes the deployment to the target nodes via the Hawser agent API.

### Dockhand & Hawser

- **[Dockhand](https://github.com/nicotsx/dockhand):** Runs natively on the Infrastructure Node via NixOS OCI containers (not Docker Compose). It binds to the local Docker socket and orchestrates deployments across the cluster.
- **[Hawser](https://github.com/nicotsx/hawser):** A lightweight agent that runs on remote nodes (like the Services Node). It mounts the local Docker socket and exposes a REST interface secured by an Agenix-encrypted token. Dockhand communicates with Hawser to deploy containers on remote nodes without exposing the raw Docker API.

### Infrastructure vs. Services

The application stacks are split across VMs to prevent monolithic failures:

- **`infra-stack/`** → Infrastructure Node — foundational services (ZeroByte, Homepage, monitoring).
- **`services-stack/`** → Services Node — user-facing applications (Paperless, Grimmory, etc.).
- **`storage-stack/`** → Storage Node on `vault` — NextExplorer, Jellyfin, scanner service. 🔲 Planned: BamBuddy.
- **`agent-tools-stack/`** → Agent Tools Node on `vault` — Speaches (STT), Synapse, Executor, and the shared Agent Browser (Chromium + Playwright MCP). 🔲 Planned: pilot.
- **`frigate-stack/`** → Frigate Node on `phil` — empty so far. 🔲 Planned: Frigate.

See [architecture.md](architecture.md) for the full service-to-node mapping.

### Adding a New Service

1. Create or append to the `docker-compose.yml` in the relevant stack directory (`infra-stack/`, `services-stack/`, `storage-stack/`, …).
2. Commit and push to the `main` branch.
3. The path-bound GitHub Actions workflow detects the change.
4. The runner fires the appropriate Dockhand webhook, deploying the containers automatically via Hawser.

## CI/CD Pipeline

A dedicated NixOS VM (`runner-node`) runs a self-hosted GitHub Actions runner inside the local network:

- **`dockhand-infra.yml`**: Triggers the Dockhand webhook for `infra-stack` changes.
- **`dockhand-services.yml`**: Triggers the Dockhand webhook for `services-stack` changes (`docker-compose.yml`).
- **`dockhand-paperless.yml`**: Triggers the Dockhand webhook for `services-stack/paperless.compose.yml` changes.
- **`dockhand-storage.yml`**: Triggers the Dockhand webhook for `storage-stack` changes (`docker-compose.yml`).
- **`dockhand-frigate.yml`**: Triggers the Dockhand webhook for `frigate-stack` changes (`docker-compose.yml`).
- **`dockhand-agent-tools.yml`**: Triggers the Dockhand webhook for `agent-tools-stack` changes (`docker-compose.yml`).
- **`nixos-check.yml`**: Evaluates every node (`NixOS/check-nodes.sh`, one node per process to stay within the runner's memory) on pushes and pull requests to `NixOS/**`, sending high-priority failure notifications to ntfy.

### Weekly Flake Updates (`nixos-flake-updater`)

`agent-node` runs weekly NixOS flake updates declaratively through `NixOS/modules/nixos-flake-updater.nix`:

- **Schedule:** The timer runs every Sunday at 08:00 `Europe/Berlin` (`Persistent = true`) as `kay`.
- **Scope:** `updater.py` updates all `NixOS/flake.lock` inputs in a detached Git worktree so `/home/kay/workspace/homelab` stays clean.
- **Static analysis & PR:** `updater.py` runs `./NixOS/check-nodes.sh`, captures per-node `nix eval` version and warning diffs, and runs `agy -p` (`gemini-4-neon-high`) with `.agents/skills/homelab-flake-update/`. It then opens or updates a Ready-for-Review PR on `chore/flake-update`.
- **CI gate:** `updater.py` waits for the `check` GitHub Action (`nixos-check.yml`) on `runner-node` to pass for the PR head SHA. If `check` fails or times out, `updater.py` skips the canary run and sets `Risk` to `9–10/10`.
- **Live canary verification:** After `check` passes, `agy` boots `canary-node` (`10.1.23.208`, VMID `104` on `vault`) through `Executor`'s `homelab-canary` app, syncs `main`, and creates a `pre-canary` snapshot. `updater.py` then pushes the PR commit to `testing-canary-node`. `agy` waits for `Comin` (`operation = "switch"`), verifies `canary-health` (`:18081/health`) and `cAdvisor` (`:9280/metrics`), reboots when `canary-health` reports `needToReboot` (comparing `/run/booted-system` against `/run/current-system`), and inspects `Loki` via `homelab-logs`.
- **Bounded auto-fix:** If canary verification fails, `agy` queries `canary-node` logs in `Loki` via `homelab-logs` (`queryLogs` with `host: "canary-node"`) and derives a fix from the logs (up to `2` retries). `agy` may apply NixOS config or module fixes, or hold back one broken package (or a small related group) via an overlay or a new `nixpkgs` input while documenting the package, version, reason, and log evidence in the PR. After `./NixOS/check-nodes.sh`, `updater.py` verifies that all existing `NixOS/flake.lock` inputs remain unchanged (new inputs are allowed) and blocks edits to `.github/workflows/*`, then pushes to `chore/flake-update`, waits for `runner-node` `check`, and re-tests. If failures persist, `updater.py` leaves the PR open with `Risk: 9–10/10`, `[CANARY FAILED]`, and a diagnosis.
- **Cleanup & notifications:** In cleanup, `agy` rolls back and deletes `pre-canary` and shuts down `canary-node`. `updater.py` deletes `origin/testing-canary-node`, updates the PR with the canary outcome, and posts one German summary to the `Homelab` Matrix room via `@agy`. Unexpected service failures alert `ntfy` (`homelab-alerts`).

#### Provisioning the Canary VM (`canary-node`)

1. Clone the OVMF NixOS template on `vault` as VMID `104` (`4` vCPUs, `4 GB` RAM, `30 GB` thin disk on `local-lvm`, static DHCP IP `10.1.23.208`).
2. Boot the VM and read its SSH host key:
   ```bash
   cat /etc/ssh/ssh_host_ed25519_key.pub
   ```
3. Paste the host key into `NixOS/secrets.nix`, add `canary-node` to `secrets/github-pat.age`, and uncomment the two dummy canary secrets.
4. Re-key `github-pat.age` and create the two dummy canary secrets:
   ```bash
   cd NixOS
   nix run github:ryantm/agenix -- -r
   printf 'canary-secret-ok\n' | nix run github:ryantm/agenix -- -e secrets/canary-secret.age
   openssl rand -hex 32 | nix run github:ryantm/agenix -- -e secrets/canary-garage-rpc-secret.age
   ```
5. Commit and push to `main`, then bootstrap `canary-node`:
   ```bash
   sudo nixos-rebuild switch --flake 'github:stefancyliax/homelab?dir=NixOS#canary-node'
   ```
6. Create the least-privilege Proxmox API token on `vault` (see [proxmox-setup.md](proxmox-setup.md#canary-vm-api-token-vault)).
7. Deploy `agent-tools-stack/executor-apps/homelab-canary/` to `Executor` and link the `Proxmox Vault Canary` app account.
8. Verify `http://10.1.23.208:18081/health` returns HTTP `200`, then power `canary-node` off.

### GitHub Issue & PR Worker (`agy-github-worker`)

`agent-node` runs `agy-github-worker` declaratively through `NixOS/modules/agy-github-worker.nix`. The worker orchestrates three specialized role skills (`homelab-spec`, `homelab-implement`, and `homelab-review-risk`) plus deterministic checks in `worker.py`:

- **Spec (`gemini-4-neon-high`):** Runs read-only in `bwrap` as `bot-stefancyliax` to clarify issues and score `Entropy` (`0–10`).
- **Implementation (`gemini-4-neon-high`):** Runs in an isolated Git worktree as `bot-stefancyliax` once `Entropy` reaches `0/10`, immediately when `stefancyliax` assigns `bot-stefancyliax` to an open PR, on every `stefancyliax` comment on PRs assigned to `bot-stefancyliax`, and on `@bot-stefancyliax` mentions on other PRs. Ready-for-Review bot PRs are assigned to `bot-stefancyliax`; Draft PRs awaiting manual pre-merge additions (`PR_NEEDS_USER_ACTION`) are assigned to `stefancyliax`.
- **Deterministic checks (`worker.py`):** Runs `./NixOS/check-nodes.sh` (for `NixOS/` edits), `pytest`, `python3 -m py_compile`, and `bash -n`. Failures feed back to Implementation up to `MAX_FIX_LOOPS` (`3`).
- **Review & Risk (`claude-opus-5-5-high`):** Runs in a fresh `bwrap` read-only session on every new commit (`pr.head.sha`) on open PRs. On quota or capacity errors (`429`, `quota`, `RESOURCE_EXHAUSTED`, `rate limit`, `capacity`, `overloaded`), `worker.py` retries once with `gemini-4-neon-xhigh` and records the fallback in the review header and Check Run summary.
- **GitHub App (`homelab-reviewer[bot]`):** `worker.py` signs local JWTs from `/run/agenix/gh-app-reviewer` (`PyJWT` + `cryptography`) and mints 1-hour installation tokens with webhooks disabled. It submits native PR reviews (`APPROVE`, `REQUEST_CHANGES`, `COMMENT`) and emits a `Review & Risk` Check Run with an independent `Risk` score (`0–10`). `REQUEST_CHANGES` on PRs assigned to `bot-stefancyliax` triggers up to `3` automatic fix loops before escalating and reassigning to `@stefancyliax`.
- **Sync for `needs-manual-steps`:** `worker.py` creates the yellow `needs-manual-steps` (`#fbca04`) label if missing. It syncs the label deterministically across all open PRs from `stefancyliax` and `bot-stefancyliax`. It adds the label when `## Manual Steps` or `## Operational Notes / Manual Steps` lists substantive steps or pending reboots. It removes the label when a later edit clears those sections. It skips API writes when the label state already matches.

#### Provisioning the `homelab-reviewer` GitHub App

1. Open GitHub **Settings → Developer settings → GitHub Apps → New GitHub App**.
2. Name the app `homelab-reviewer` (or a unique slug) and disable **Webhook → Active**.
3. Set repository permissions: `Contents: Read & Write`, `Pull requests: Read & Write`, and `Checks: Read & Write`. GitHub requires `Contents: Read & Write` so app approvals satisfy branch rulesets.
4. Create the app, note its numeric **App ID**, and generate a private `.pem` key.
5. Install the app on `stefancyliax/homelab`.
6. Encrypt the `.pem` key with `Agenix`:
   ```bash
   cd NixOS
   nix run github:ryantm/agenix -- -e secrets/gh-app-reviewer.age < /path/to/homelab-reviewer.private-key.pem
   ```
7. Set `GH_APP_REVIEWER_ID` to the numeric App ID in `NixOS/modules/agy-github-worker.nix`.
8. Commit and push `NixOS/secrets/gh-app-reviewer.age` and `NixOS/modules/agy-github-worker.nix` to `main` so `Comin` deploys them to `agent-node`.

### Self-Hosted Runner

The runner is defined in `modules/github-runner.nix` and deployed to the `runner-node` VM by Comin. It registers itself with the repository under the labels `self-hosted` and `nixos`.

- **Registration token:** The runner is registered by hand with a one-time token from GitHub (**Settings → Actions → Runners → New self-hosted runner**), stored on the VM at `/var/lib/secrets/github-runner-token`. It expires after an hour and is therefore not kept in the repo; no admin-scoped PAT lives on the CI machine. The file must stay in place — the service compares against it on every start and is skipped while it is missing.
- **Re-registration:** Needed after rebuilding the VM, after changing the runner's name, labels or URL, or once GitHub has removed a runner that was offline for more than 14 days. Write a fresh token to the file and restart `github-runner-homelab.service`.
- **Runner version:** GitHub stops serving jobs to runners that are more than ~30 days behind the latest release (`Runner version ... is deprecated and cannot receive messages`). The stable channel stops receiving runner bumps once it is EOL, so the package is taken from a dedicated `nixpkgs-runner` input (`nixos-unstable`) instead of the cluster-wide `nixpkgs`.
- **Keeping it current:** `nixos-flake-updater` on `agent-node` updates `nixpkgs-runner` alongside the rest of `NixOS/flake.lock` every Sunday (08:00 `Europe/Berlin`), runs `NixOS/check-nodes.sh`, and opens (or refreshes) the rolling pull request on `chore/flake-update` with the runner release notes link. Once merged, Comin rolls the new runner out.
- **Egress isolation:** `NixOS/nodes/runner-node/configuration.nix` restricts outbound LAN traffic with a `runner-egress` firewall chain. The chain allows internet access, `DHCP`/`DNS`/`NTP`, and `infra-node` (`10.1.23.184`) on ports `3000` (`Dockhand`), `2586` (`ntfy`), and `3100` (`Loki`). It rejects all other outbound traffic to RFC 1918, `Tailscale`/CGNAT (`100.64.0.0/10`), link-local (`169.254.0.0/16`), and IPv6 ULA (`fc00::/7`) ranges.

> [!NOTE]
> Because `nixos-flake-updater` runs on `agent-node` rather than the self-hosted runner itself, it can still open runner update PRs even if the runner goes offline — though `nixos-check.yml` won't report CI status until the runner is back.

To bump the runner by hand:

```bash
cd NixOS
nix flake update nixpkgs-runner
```

#### Provisioning the Runner VM

1. Full-clone the NixOS base template on `phil`, migrate the clone to `vault` via PDM, boot it and read its host key:
   ```bash
   cat /etc/ssh/ssh_host_ed25519_key.pub
   ```
   Migrate the clone, not the template itself: remote migration does not support VMs with snapshots, and a full clone has none.
   `nodes/runner-node/hardware-configuration.nix` and the GRUB settings match a clone of the old SeaBIOS template. The current template is OVMF (`nodes/nixos-base/`): for a clone of it, copy its `hardware-configuration.nix` and use the systemd-boot lines from its `configuration.nix` instead of the GRUB ones.
2. Set that key as `runner-node` in `secrets.nix`, then re-key so the VM can decrypt the Comin PAT (see [Creating or Editing Secrets](#creating-or-editing-secrets)):
   ```bash
   cd NixOS
   nix run github:ryantm/agenix -- -r
   ```
3. Commit and push to `main`, then bootstrap the VM:
   ```bash
   sudo nixos-rebuild switch --flake 'github:stefancyliax/homelab?dir=NixOS#runner-node'
   ```
4. Register the runner: create a token under **Settings → Actions → Runners → New self-hosted runner** (the value after `--token`), then on the VM paste it into the token file (finish with Enter and Ctrl-D) and start the service:
   ```bash
   sudo tee /var/lib/secrets/github-runner-token > /dev/null
   sudo systemctl start github-runner-homelab.service
   ```
5. Verify that the runner is listening for jobs:
   ```bash
   journalctl -u github-runner-homelab.service -n 30 --no-pager
   ```
6. Add the VM's IP to `infra-stack/victoriametrics/scrape.yml`.

### Provisioning the NUC

`nuc` is a bare-metal node, so its `hardware-configuration.nix` comes from the machine itself. `configuration.nix` turns off the QEMU guest agent from `common.nix` and enables microcode and firmware. The node runs on Ethernet only; don't connect Wi-Fi alongside it (see [architecture.md](architecture.md#intel-nuc-nuc-physical-node)). To provision or reinstall it:

1. Install NixOS on the NUC from the installer ISO (UEFI, systemd-boot) and enable SSH so you can reach it.
2. Replace the placeholder with the generated hardware config and read the host key:
   ```bash
   nixos-generate-config --show-hardware-config
   cat /etc/ssh/ssh_host_ed25519_key.pub
   ```
   Paste the first output over `nodes/nuc/hardware-configuration.nix`.
3. Set the key as `nuc` in `secrets.nix`, add `nuc` to the `github-pat.age` entry and re-key so the node can decrypt the Comin PAT (see [Creating or Editing Secrets](#creating-or-editing-secrets)):
   ```bash
   cd NixOS
   nix run github:ryantm/agenix -- -r
   ```
4. Commit and push to `main`, then bootstrap the node. From here on Comin keeps it up to date:
   ```bash
   sudo nixos-rebuild switch --flake 'github:stefancyliax/homelab?dir=NixOS#nuc'
   ```
5. Verify Comin picked it up. The node is already a scrape target at `10.1.23.5` in `infra-stack/victoriametrics/scrape.yml` (Comin, node exporter, Docker):
   ```bash
   journalctl -u comin.service -n 30 --no-pager
   ```

#### Agent CLI Versions

`agent-node`, `dev-node`, and `nuc` install fast-moving agent CLIs from a dedicated `nixpkgs-agents` input (`nixos-unstable`):

- `antigravity-cli` (`agy`) on `agent-node`, `dev-node`, and `nuc`
- `obsidian-headless` (`ob`) on `agent-node`

These packages cannot self-update from the Nix store. `nixos-flake-updater` bumps `nixpkgs-agents` weekly, and `Comin` restarts `agy-remote-control.service` on the new binary. Keeping `nixpkgs-agents` separate from `nixpkgs-unstable` avoids rebuilding CUDA packages on `gpu-worker`.

Run this command to bump `nixpkgs-agents` by hand:

```bash
cd NixOS
nix flake update nixpkgs-agents
```

### Provisioning `dev-node`

`dev-node` runs on `vault` (`6` vCPUs, `12 GB` RAM, static IP `10.1.23.111`) as a clone of the OVMF NixOS template. Follow these steps to bring `dev-node` online:

1. Full-clone the OVMF NixOS template and migrate the clone to `vault` via `PDM`.
2. Assign `6` vCPUs, `12 GB` RAM, and static IP `10.1.23.111` (DHCP reservation in Unifi).
3. Boot `dev-node` and read its SSH host key:
   ```bash
   cat /etc/ssh/ssh_host_ed25519_key.pub
   ```
4. Add the `dev-node` key to `NixOS/secrets.nix`, include `dev-node` in `secrets/github-pat.age`, and add `secrets/dev-gh-hosts.age`.
5. Re-key existing secrets and encrypt `stefan`'s personal GitHub CLI `hosts.yml`:
   ```bash
   cd NixOS
   nix run github:ryantm/agenix -- -r
   EDITOR=vim nix run github:ryantm/agenix -- -e secrets/dev-gh-hosts.age
   ```
6. Commit and push the updated `NixOS/secrets.nix` and `NixOS/secrets/*.age` files to `main`.
7. Bootstrap `dev-node` over SSH so `Comin` takes over management:
   ```bash
   sudo nixos-rebuild switch --flake 'github:stefancyliax/homelab?dir=NixOS#dev-node'
   ```
8. Sign in to `agy` as `stefan`, connect `Executor`, and start `agy-remote-control.service`:
   ```bash
   agy
   sudo systemctl start agy-remote-control.service
   ```
9. Verify `code-server` at `https://code.home.stefancyliax.de` behind `Authelia` (`two_factor`, `group:admins`).

### SSH Access from `agent-node` and `dev-node`

`NixOS/modules/node-ssh-access.nix` grants direct SSH access from `agent-node` (`kay`) and `dev-node` (`stefan`) to all 11 NixOS nodes. Proxmox hosts (`phil` and `vault`) remain out of scope.

- **Target accounts:** `NixOS/common.nix` imports `node-ssh-access.nix` on every NixOS node. Each node creates the `agent` user (`wheel` and `docker` groups, locked password, passwordless `sudo`). `dev-node` connects to the existing `stefan` account.
- **Key isolation:** `agent-node` and `dev-node` use separate Ed25519 key pairs so you can revoke either key independently. `authorized_keys` pins each key to its source IP (`from="10.1.23.34"` or `from="10.1.23.111"`) and disables agent and X11 forwarding.
- **Client config:** `agent-node` and `dev-node` enable `homelab.sshClient`. The module pins host keys for all 11 NixOS nodes in `/etc/ssh/ssh_known_hosts` and defines host aliases with `IdentitiesOnly yes`.
- **Evaluation guards:** `builtins.pathExists` guards both `.pub` files and both `age.secrets` entries. `./NixOS/check-nodes.sh` and `Comin` continue to pass before you generate the keys.

#### One-Time Key Setup

Run these steps on a workstation with `stefan`'s `Agenix` private key:

1. Generate two passphrase-free Ed25519 key pairs in a temporary directory:
   ```bash
   TMPDIR=$(mktemp -d)
   ssh-keygen -t ed25519 -N "" -C "kay@agent-node" -f "$TMPDIR/agent-node-ssh-key"
   ssh-keygen -t ed25519 -N "" -C "stefan@dev-node" -f "$TMPDIR/dev-node-ssh-key"
   ```
2. Copy both public keys into `NixOS/secrets/`:
   ```bash
   cp "$TMPDIR/agent-node-ssh-key.pub" NixOS/secrets/agent-node-ssh-key.pub
   cp "$TMPDIR/dev-node-ssh-key.pub" NixOS/secrets/dev-node-ssh-key.pub
   ```
3. Encrypt both private keys with `Agenix` from `NixOS/`:
   ```bash
   cd NixOS
   nix run github:ryantm/agenix -- -e secrets/agent-node-ssh-key.age < "$TMPDIR/agent-node-ssh-key"
   nix run github:ryantm/agenix -- -e secrets/dev-node-ssh-key.age < "$TMPDIR/dev-node-ssh-key"
   ```
4. Delete the temporary directory after encryption succeeds:
   ```bash
   rm -rf "$TMPDIR"
   ```
5. Commit the two `.pub` files and the two `.age` files.
6. Push the commit to `main`.
7. Wait for `Comin` to deploy across all NixOS nodes.
8. Verify non-interactive SSH access from `agent-node` as `kay`:
   ```bash
   ssh -o BatchMode=yes infra-node 'whoami && sudo -n true && docker ps >/dev/null && echo OK'
   ```
9. Verify non-interactive SSH access from `dev-node` as `stefan`:
   ```bash
   ssh -o BatchMode=yes infra-node 'whoami && sudo -n true && docker ps >/dev/null && echo OK'
   ```

## Deployment Commands

### Automated Deployment (Comin)

All nodes run the Comin systemd service. Pushing updates to the `NixOS/` directory in the `main` branch of this repository will automatically be pulled and applied by all VMs within 60 seconds without manual intervention or CI/CD pipelines.

### Local Provisioning (Manual Bootstrapping)

If you are provisioning a brand new node for the first time, you must bootstrap it using standard NixOS commands so it can install Comin:

```bash
cd NixOS
sudo nixos-rebuild switch --flake .#<node-name>
```

> [!NOTE]
> Once bootstrapped this exact way, the node permanently manages itself.

### Checking Deployed Version

To check the exact Git commit SHA that a NixOS node is currently running, log into the node and run:

```bash
nixos-version --configuration-revision
```

This returns the `self.rev` (or `self.dirtyRev`) set during the build, allowing you to instantly verify if the running configuration matches the remote repository.

## Single Sign-On (SSO)

Authelia is deployed as the SSO provider on the `infra-stack`, providing OpenID Connect 1.0 (OIDC) identity services for all homelab applications.

### Architecture

- **Identity Provider:** [Authelia](https://www.authelia.com/) (running as a Docker container on `infra-node`)
- **User Database:** File-based (`users_database.yml`) with Argon2id password hashing
- **OIDC Keys:** RSA 2048-bit private key + HMAC secret, managed via Agenix and mounted into the container at runtime
- **Reverse Proxy:** Caddy handles TLS termination and routes traffic to both Authelia and OIDC-enabled services

### Secret Management

OIDC cryptographic secrets are managed via Agenix and never stored in plaintext in the repository.

| Secret | Agenix Path | Container Mount | Purpose |
|---|---|---|---|
| HMAC Secret | `/run/agenix/authelia-oidc-hmac` | `/config/secrets/oidc_hmac` | Signs JWTs and session data |
| RSA Private Key | `/run/agenix/authelia-oidc-rsa` | `/config/secrets/oidc_rsa.pem` | Signs OIDC ID tokens (JWKS) |

These are decrypted by NixOS on boot (`infra-node/configuration.nix`) and mounted read-only into the Authelia container via `docker-compose.yml`.

### Onboarding a New OIDC Client

Follow these steps to enroll a new service into SSO:

#### 1. Generate the Client ID and Secret

Each OIDC client needs a unique `client_id` and `client_secret` pair. Use the Authelia CLI to generate both.

**Choose the `client_id`:**

Use the service name in lowercase as the `client_id` (e.g., `grimmory`, `grafana`, `proxmox`). The client ID is a public identifier — not a secret — so there's no security benefit to randomizing it.

**Generate the `client_secret`:**

Run the same command again to generate a separate secret:

```bash
docker run --rm authelia/authelia:latest authelia crypto hash generate pbkdf2 \
  --variant sha512 --random --random.length 72 --random.charset rfc3986
```

This outputs two values:
- **Random Password:** The plain-text client secret → give this to the application
- **Digest:** The PBKDF2 hash → put this in `configuration.yml` as `client_secret`

> [!IMPORTANT]
> Save the plain-text **Random Password** immediately — it cannot be recovered from the hash. The application needs this value to authenticate with Authelia.

#### 2. Add the Client to Authelia

Add a new entry under `identity_providers.oidc.clients` in `infra-stack/authelia/configuration.yml`:

```yaml
      - client_id: '<client_id>'
        client_name: '<Human Readable Name>'
        client_secret: '<pbkdf2_hash_from_step_1>'
        public: false
        token_endpoint_auth_method: client_secret_post  # or client_secret_basic, check the app's docs
        authorization_policy: one_factor
        consent_mode: implicit  # no consent screen; all clients here are our own apps
        require_pkce: true
        pkce_challenge_method: S256
        response_types:
          - code
        scopes:
          - openid
          - profile
          - email
          - groups
        redirect_uris:
          - https://<service>.home.stefancyliax.de/<callback_path>
```

> [!TIP]
> Check the application's OIDC documentation for the correct `redirect_uris` callback path and whether it uses `client_secret_post` or `client_secret_basic`.

#### 3. Configure the Application

In the application's configuration (usually environment variables), set:
- **Issuer / Provider URL:** `https://auth.home.stefancyliax.de`
- **Client ID:** The `client_id` from step 2
- **Client Secret:** The **plain-text** secret from step 1 (not the hash)
- **Scopes:** `openid profile email groups`
- **Redirect URI:** Must exactly match what's in `configuration.yml`

#### 4. Update the Enrollment Matrix

Mark the service as enrolled in the table below.

### SSO Enrollment Matrix

| Service | SSO Support | Enrollment Status | Protocol | Notes |
|---|---|---|---|---|
| **Infrastructure** | | | | |
| Homepage | ✅ Native | ✅ Enrolled | Auth Proxy | Protected via Authelia forward_auth |
| Grafana | ✅ Native | ✅ Enrolled | Auth Proxy | Configured via Authelia forward_auth / GF_AUTH_PROXY |
| VictoriaMetrics / Prometheus | ❌ None | ✅ Enrolled | Auth Proxy | Protected via Authelia forward_auth |
| Dockhand | ✅ Native | ✅ Enrolled | OAuth2/OIDC | Built-in OIDC support |
| **Services** | | | | |
| Paperless-ngx | ✅ Native | ✅ Enrolled | OAuth2/OIDC | Via `allauth.socialaccount.providers.openid_connect`, `client_secret_basic`, no PKCE |
| Paperless-GPT | ❌ None | ✅ Enrolled | Auth Proxy | Protected via Authelia forward_auth |
| ZeroByte | ✅ Native | ✅ Enrolled | OAuth2/OIDC | Provider registered in the UI (Settings → Organization → Single Sign-On), provider ID `authelia`. Needs `BASE_URL` on HTTPS and Authelia in `TRUSTED_ORIGINS`; `client_secret_basic`, PKCE |
| Grimmory | ✅ Native | ✅ Enrolled | OAuth2/OIDC | Built-in OIDC support |
| NextExplorer | ✅ Native | ✅ Enrolled | OAuth2/OIDC | Built-in OIDC support |
| Speaches | ❌ None | ⏭️ Skip | — | API-only, UI disabled |
| Executor | ✅ Native | ✅ Enrolled | OAuth2/OIDC | `SSO_*` env, callback `/api/auth/callback/sso`, `client_secret_post`, PKCE. Restricted to `admins` (`admins_only` policy), because Executor creates a member account for everyone Authelia lets through. An existing password account has to connect SSO once on its Security page, and the emails must match. Password login can't be turned off. Agents use bearer tokens, not SSO |
| Artifact hosting | ❌ None | ⏭️ Skip | — | Deliberately open on LAN/Tailscale; static pages served by Garage |
| Obsidian URI Opener (`obsidian.home.stefancyliax.de`) | ❌ None | ⏭️ Skip | — | Static client-side HTML opener served by Caddy (`infra-stack/caddy/obsidian/index.html`) to hand off `obsidian://open` / Android `intent://` links from Matrix/Element |
| Garage S3 API | ❌ None | ⏭️ Skip | — | API-only, authenticated by S3 access keys |
| Agent Browser (Chromium UI) | ❌ None | ✅ Enrolled | Auth Proxy | Protected via Authelia `forward_auth` (`browser.home.stefancyliax.de`) |
| Agent Browser (Playwright MCP / CDP) | ❌ None | ⏭️ Skip | — | Internal to the `agent-tools-stack` Docker network (not published on the LAN); reached only through Executor |
| Jellyfin | ✅ Native | ✅ Enrolled | OAuth2/OIDC | Via the SSO plugin (`9p4/jellyfin-plugin-sso`), provider name `authelia`, `client_secret_post`, PKCE. Tick "Disable Pushed Authorization" in the plugin: it sends Basic auth to Authelia's PAR endpoint but posts the secret to the token endpoint, and an Authelia client allows only one method. Needs Scheme Override `https` behind Caddy. Native apps sign in via Quick Connect |
| Frigate | ❌ None | 🔲 Planned | Reverse proxy | Needs auth proxy in front |
| **Dedicated VMs / Nodes** | | | | |
| Code Server (`code.home.stefancyliax.de`) | ❌ None | ✅ Enrolled | Auth Proxy | Protected via `Authelia` `forward_auth` (`two_factor`, `group:admins` only); `dev-node` firewall restricts port `4444` to `10.1.23.184` |
| Home Assistant | ✅ Native | 🔲 Planned | OAuth2/OIDC | Via auth provider integration |
| Proxmox VE | ✅ Native | ✅ Enrolled | OAuth2/OIDC | Built-in OpenID Connect realm, username-claim set to `preferred_username` |

### Implementation Notes

- Services marked **Reverse proxy** will need Caddy's `forward_auth` middleware placed in front of them.
- Services marked **Skip** are internal/API-only and don't require user-facing SSO.
- The OIDC JWKS keys and HMAC secret are shared across all clients — you do **not** need to generate new keys per service.
- Only the `client_id` / `client_secret` pair is unique per service.

## Deployment Monitoring

Monitoring the health and status of deployments is managed using VictoriaMetrics and Grafana.

- **Comin metrics:** Comin nodes export GitOps status metrics on port 4243, which VictoriaMetrics scrapes to track pull-based deployment success and revision history.
- **Deployment dashboards:** Grafana visualizes rollout status, Comin failures, pending reboots, and current running revisions across the cluster via the provisioned `NixOS Fleet Versions` dashboard (`nixos_versions.json`).

See [monitoring.md](monitoring.md) for the full monitoring stack design.
