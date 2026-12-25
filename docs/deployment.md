# Deployment

This document describes how the nodes and the containers get their configuration. A push to `main` starts each deployment.

| Layer | Tool | Operation |
|---|---|---|
| NixOS nodes | [Comin](https://github.com/nlewo/comin) | Each node gets its configuration from GitHub |
| Containers | [Dockhand](https://github.com/nicotsx/dockhand) and [Hawser](https://github.com/nicotsx/hawser) | GitHub Actions starts Dockhand through a webhook |

## NixOS Nodes

The configurations are a flake in `NixOS/`:

| Path | Content |
|---|---|
| `flake.nix`, `flake.lock` | Nodes, inputs and their versions |
| `common.nix` | Configuration for all nodes |
| `nodes/` | Configuration for each node. `nodes/nixos-base/` is the VM template |
| `modules/` | Services that one or more nodes use |
| `secrets/`, `secrets.nix` | Encrypted secrets and the keys that can decrypt them |
| `check-nodes.sh` | Evaluates all nodes |

### Comin

All NixOS nodes use Comin. Comin gets the configuration from the `main` branch and applies it. An online node applies a change in approximately 60 seconds. A node that is off applies the change after it starts. The CI runner does not have SSH keys for the nodes.

To see the commit that a node uses, run this command on the node:

```bash
nixos-version --configuration-revision
```

The Grafana dashboard "NixOS Fleet Versions" shows this data for all nodes. See [monitoring.md](monitoring.md#dashboards).

### Flake Inputs

`nixos-flake-updater` updates all inputs each week and opens a pull request. See [ai-agents.md](ai-agents.md#flake-updates). Two inputs supply only one or two packages, thus you can update them separately:

| Input | Packages | Reason |
|---|---|---|
| `nixpkgs-runner` | GitHub runner | GitHub rejects a runner that is more than approximately 30 days behind the latest release |
| `nixpkgs-claude` | Claude Code on `nuc`, `obsidian-headless` on `agent-node` | New Claude models operate only with a recent version of Claude Code |

Do not update `nixpkgs-unstable` for these packages. That update also builds the CUDA packages for `gpu-worker` again.

To update one input manually:

```bash
cd NixOS
nix flake update <input>
```

## Secrets

[Agenix](https://github.com/ryantm/agenix) encrypts the secrets in this repository with SSH public keys. Each node decrypts its secrets with its SSH host key. `secrets.nix` specifies the keys for each secret.

To make or change a secret:

1. Add the secret to `secrets.nix`. Agenix reads the keys from this file.
2. Run these commands:
   ```bash
   cd NixOS
   EDITOR=vim nix run github:ryantm/agenix -- -e secrets/<secret-name>.age
   ```

To encrypt a random value directly:

```bash
openssl rand -hex 32 | nix run github:ryantm/agenix -- -e secrets/<secret-name>.age
```

### Re-key the Secrets

Do this procedure after you add or change a host key in `secrets.nix`:

```bash
cd NixOS
nix run github:ryantm/agenix -- -r
```

## Add a NixOS VM

1. Make a full clone of the NixOS template in Proxmox.
2. If the VM goes on the other host, migrate the clone with Proxmox Datacenter Manager. Do not migrate the template, because a VM with snapshots cannot migrate.
3. Start the VM and read its host key:
   ```bash
   cat /etc/ssh/ssh_host_ed25519_key.pub
   ```
4. Add the node to `flake.nix` and `nodes/`. Copy the hardware configuration and the systemd-boot lines from `nodes/nixos-base/`.
5. Add the host key to `secrets.nix`:
   - If the node uses Hawser, add the key to `systems`.
   - If it does not, add the key only to `github-pat.age` and the other necessary secrets. Comin uses `github-pat.age`.
6. [Re-key the secrets](#re-key-the-secrets).
7. Push the change to `main`.
8. On the VM, apply the configuration for the first time:
   ```bash
   sudo nixos-rebuild switch --flake 'github:stefancyliax/homelab?dir=NixOS#<node-name>'
   ```
9. Make sure that Comin operates. Comin applies all subsequent changes.
   ```bash
   journalctl -u comin.service -n 30 --no-pager
   ```
10. Add the address of the node to `infra-stack/victoriametrics/scrape.yml`.

### Make the VM Template

Before you change a VM into a template, delete its identity. If you do not, the clones have the same identity. This causes problems with Tailscale and Agenix.

```bash
sudo rm /etc/machine-id
sudo rm /etc/ssh/ssh_host_*
sudo shutdown now
```

NixOS makes a new identity at the first start of a clone.

### Install `nuc`

`nuc` is a physical node. Do these steps, then continue with step 3 of [Add a NixOS VM](#add-a-nixos-vm).

1. Install NixOS from the installer ISO with UEFI and systemd-boot.
2. Enable SSH.
3. Connect only Ethernet. See [architecture.md](architecture.md#nuc).
4. Write the output of this command to `nodes/nuc/hardware-configuration.nix`:
   ```bash
   nixos-generate-config --show-hardware-config
   ```

## Containers

Each stack directory contains the Docker Compose files for one node:

| Stack | Node | Workflow |
|---|---|---|
| `infra-stack` | `infra-node` | `dockhand-infra.yml` |
| `services-stack` | `services-node` | `dockhand-services.yml`, `dockhand-paperless.yml` |
| `storage-stack` | `storage-node` | `dockhand-storage.yml` |
| `agent-tools-stack` | `agent-tools-node` | `dockhand-agent-tools.yml` |
| `work-tools-stack` | `work-tools-node` | `dockhand-work-tools.yml` |
| `frigate-stack` | `frigate-node` | `dockhand-frigate.yml`. The stack is empty |

A deployment has this sequence:

1. A push to `main` changes a stack directory.
2. The workflow for that stack runs on `runner-node` and calls the Dockhand webhook.
3. Dockhand gets the files from Git and deploys the stack. For other nodes, it uses the Hawser agent on that node.

Dockhand connects to Hawser with a token. Thus the Docker API is not open on the network.

To add a service:

1. Select the node. See [Workload Placement](architecture.md#workload-placement).
2. Add the service to the Compose file of that stack.
3. If the service has a web page, add a route to `infra-stack/caddy/Caddyfile`. Also add a tile to `infra-stack/homepage/services.yaml`.
4. If the service has users, [add it to SSO](#add-an-oidc-client).
5. Push the change to `main`.

## Self-Hosted Runner

`runner-node` runs the GitHub Actions workflows. `modules/github-runner.nix` contains its configuration. The labels are `self-hosted` and `nixos`.

`nixos-check.yml` evaluates all nodes for each pull request that changes `NixOS/`. It evaluates one node at a time, because the runner has little memory. Workflows from external contributors run only after approval.

### Register the Runner

Do this procedure in these conditions:

- You built the VM again.
- You changed the name, the labels or the URL of the runner.
- The runner was offline for more than 14 days, and GitHub removed it.

Steps:

1. On GitHub, open **Settings → Actions → Runners → New self-hosted runner**.
2. Copy the value after `--token`. It is valid for one hour.
3. On `runner-node`, run this command. Paste the token, then press Enter and Ctrl-D.
   ```bash
   sudo tee /var/lib/secrets/github-runner-token > /dev/null
   ```
4. Restart the service:
   ```bash
   sudo systemctl restart github-runner-homelab.service
   ```
5. Make sure that the runner waits for jobs:
   ```bash
   journalctl -u github-runner-homelab.service -n 30 --no-pager
   ```

Do not delete the token file. The service does not start without it.

`runner-node` is a clone of an old template with SeaBIOS and GRUB. If you build it from the current template, use the hardware and boot configuration from `nodes/nixos-base/`.

## Single Sign-On (SSO)

[Authelia](https://www.authelia.com/) on `infra-node` is the identity provider. Its address is `https://auth.home.stefancyliax.de`. There are two methods:

- **OIDC:** The application sends the user to Authelia. Use this method if the application supports it.
- **Forward auth:** Caddy asks Authelia before it sends a request to the application.

The users are in `infra-stack/authelia/users_database.yml` with Argon2id password hashes. Agenix supplies the keys and secrets of Authelia. The Compose file mounts them from `/run/agenix/`. All clients use the same OIDC keys, thus a new client does not get its own keys.

### Add an OIDC Client

1. Make a client secret:
   ```bash
   docker run --rm authelia/authelia:latest authelia crypto hash generate pbkdf2 \
     --variant sha512 --random --random.length 72 --random.charset rfc3986
   ```
2. Keep the `Random Password` for the application. You cannot get it from the hash later.
3. Find the redirect URI and the authentication method in the documentation of the application.
4. Add the client to `identity_providers.oidc.clients` in `infra-stack/authelia/configuration.yml`. Use the service name in lowercase letters as the `client_id`. Use the `Digest` as the `client_secret`.
   ```yaml
         - client_id: '<client_id>'
           client_name: '<name>'
           client_secret: '<digest>'
           public: false
           token_endpoint_auth_method: client_secret_post  # or client_secret_basic
           authorization_policy: one_factor
           consent_mode: implicit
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
5. Set these values in the application:
   - Issuer: `https://auth.home.stefancyliax.de`
   - Client ID: the `client_id`
   - Client secret: the `Random Password`, not the hash
   - Scopes: `openid profile email groups`
   - Redirect URI: the same value as in `configuration.yml`
6. Push the change to `main`.
7. After the deployment, restart the Authelia container. Authelia does not load a changed configuration automatically.
8. Add the service to the table below.

### SSO Status

| Service | Method | Notes |
|---|---|---|
| Dockhand, Grimmory, NextExplorer | OIDC | |
| Proxmox VE | OIDC | Uses the built-in OpenID Connect realm. The username claim is `preferred_username` |
| Paperless-ngx | OIDC | `client_secret_basic`, no PKCE |
| ZeroByte | OIDC | See [ZeroByte](#zerobyte) |
| Jellyfin | OIDC | See [Jellyfin](#jellyfin) |
| Executor | OIDC | See [Executor](#executor) |
| Homepage, VictoriaMetrics, Paperless-GPT | Forward auth | |
| Agent Browser UI, Hindsight UI (the two instances) | Forward auth | |
| Grafana | Forward auth | Reads the user from the `Remote-User` header |
| Home Assistant | 🔲 OIDC | Has its own login at this time |
| Frigate | 🔲 Forward auth | |
| Hindsight API (the two instances), Speaches | None | API only, on the private network |
| Garage S3 | None | Uses S3 access keys |
| Synapse | None | Has its own login |
| Artifacts, ntfy, Obsidian link page | None | Open on the LAN and Tailscale |

#### ZeroByte

- Set the provider in **Settings → Organization → Single Sign-On**. The provider ID is `authelia`.
- `BASE_URL` must use HTTPS, and `TRUSTED_ORIGINS` must contain the address of Authelia.
- The client uses `client_secret_basic` and PKCE.

#### Jellyfin

Jellyfin uses the plugin [`9p4/jellyfin-plugin-sso`](https://github.com/9p4/jellyfin-plugin-sso) with the provider name `authelia`, `client_secret_post` and PKCE.

- Set "Disable Pushed Authorization" in the plugin. The plugin uses two different authentication methods, but Authelia permits only one for each client.
- Set "Scheme Override" to `https`, because Jellyfin is behind Caddy.
- In the native applications, log in with Quick Connect.

#### Executor

- The client uses `client_secret_post` and PKCE. The callback path is `/api/auth/callback/sso`.
- The Authelia policy `admins_only` permits only the group `admins`. Without it, each Authelia user gets an Executor account.
- Agents use bearer tokens, not SSO.
- An existing account must connect to SSO one time on its Security page. The email address must be the same as in Authelia.
- You cannot set the password login to off.
