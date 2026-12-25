# Agents

This document describes the AI agents on `agent-node` and the services on `agent-tools-node` that they use.

## Agents

| | Antigravity (`agy`) | Hermes |
|---|---|---|
| Status | ✅ Operates | 🔲 Not installed |
| Access | Antigravity Remote Control, [Matrix](#matrix-bridge), [GitHub](#github-issue-worker) | Matrix |
| Location | `/home/kay/.local/bin/agy` | `/home/kay/.hermes` |
| Background service | `agy remote-control start --name agent-node` | `hermes gateway install` |

- The two agents use the same user, `kay`. Thus they share the repositories, the Obsidian vault and the credentials.
- `kay` has no sudo and no Docker access. `stefan` is the administrator.
- The agents are not in the NixOS configuration. They come from their own installers, thus they can update themselves. `modules/hermes.nix` supplies nix-ld and the tools for them.
- The background services are systemd user services. They run without a login because linger is on for `kay`.
- Claude Code is not used on this node.
- A global rule applies ASD-STE100 to the text that `agy` writes. The rule is `nodes/agent-node/agy-rules/asd-ste100.md`. It also lists the exempt rooms and jobs.

To install Antigravity again, run this command as `kay`:

```bash
curl -fsSL https://antigravity.google/cli/install.sh | bash
```

### Install Hermes (🔲 Planned)

Do these steps as `kay`:

1. Install Hermes with its `scripts/install.sh`. Do not use the Nix package. Plugins with Python dependencies cannot be installed in it.
2. Run `hermes auth add nous`.
3. Run `hermes model` and select a model.
4. Add these variables to `~/.hermes/.env`:
   - `MATRIX_HOMESERVER=http://10.1.23.12:8008`
   - the access token of the `hermes` bot
   - `MATRIX_ALLOWED_USERS`
5. Set these values in `~/.hermes/config.yaml`:
   - `stt.provider`: `openai`
   - `stt.openai.base_url`: `http://10.1.23.12:8000/v1`
   - `stt.openai.model`: `deepdml/faster-whisper-large-v3-turbo-ct2`
6. Run `hermes gateway install`.

## Shared Data

| Item | Description |
|---|---|
| Repositories | `/home/kay/workspace`. Every 15 minutes, `workspace-repo-sync` updates each repository that is on its default branch and has no local changes |
| Obsidian vault | `/home/kay/knowledgebase`. The `obsidian-sync` service synchronizes it in the two directions with `obsidian-headless` |
| Vault skills | `_Meta/Skills/` in the vault. Obsidian Sync ignores dot folders, thus `.agents/skills` is a link to this folder |
| GitHub account | `bot-stefancyliax`, with write access to `stefancyliax/homelab`. Its token has no `workflow` scope. The secret is `kay-gh-hosts.age` |
| Garage key | `/home/kay/.aws/credentials`, profile `garage`. Put other AWS profiles in the same secret, `garage-agent-node-key.age` |

A ruleset protects `main`: a pull request and a successful `check` are necessary. Repository administrators can bypass it.

## Matrix Bridge

`agy-matrix-bridge` connects Matrix to Antigravity. It accepts messages only from `@stefan`. The room ID selects the skill, the model and the file access:

| Room | Function | Model |
|---|---|---|
| `Knowledgebase Input` | Adds a message to the daily note or to a list | `gemini-helium-medium` |
| `Ask` | Answers questions about the vault and the repositories. `bwrap` makes them read-only | `gemini-helium-medium` |
| `Kleinanzeigen` | Prepares sales listings | `gemini-helium-medium` |
| `Homelab` | Makes a GitHub issue from an idea. The issue gets an `Entropy` score from 0 to 10 for open questions | `gemini-4-neon-high` |
| `Homelab Logs` | Answers questions about the log report and mutes log patterns | `gemini-4-neon-medium` |
| `Food Tracker` | Writes meals, drinks and symptoms to `70 Food Log/YYYY-MM.md` in the vault | `gemini-helium-medium` |

- The bridge accepts text, voice messages, images and files. [Speaches](#speaches) changes voice messages to text.
- A reply in a thread continues the same `agy` session.
- The bridge deletes downloaded files after 24 hours.
- The bridge ignores rooms that are not in the configuration.
- The bridge changes vault paths in replies to links that open Obsidian. Caddy supplies the page at `obsidian.home.stefancyliax.de`.

To add a room:

1. Invite `@agy` to the room. The bot sends the room ID one time.
2. Add the ID to `rooms` in `modules/agy-matrix-bridge.nix`.

## GitHub Issue Worker

`agy-github-worker` improves issues and changes them into pull requests. It uses the skill `homelab-issue-to-pr`. It reacts only to `stefancyliax`:

| Action | Result |
|---|---|
| Write `@bot-stefancyliax` in an issue that is not assigned to the bot | The worker updates the issue and its `Entropy` score. It cannot change the repository |
| Assign an issue to `bot-stefancyliax`, or write a comment in an assigned issue | The worker updates the issue. When `Entropy` is 0, it opens a pull request |
| Write `@bot-stefancyliax` in a pull request | The worker continues the same session and changes the pull request |

- If there are open questions, the worker asks them in a GitHub comment, not in Matrix.
- Each pull request has a `Risk` score from 0 to 10.
- The worker makes its changes in a separate Git worktree. It deletes the worktree after the issue or the pull request is closed.
- The Matrix room `Homelab` gets a message only for a new or changed pull request or for an error.

## Scheduled Jobs

All times are Europe/Berlin. The configuration is in `nodes/agent-node/configuration.nix` and `modules/`.

| Job | Time | Function |
|---|---|---|
| `kb-triage-daily-notes` | Each day, 02:00 | Makes short inbox notes from the daily notes. `kb_triage_guard.py` sets `enriched: false` on all new notes |
| `kb-enrich-my-inbox` | Each day, 03:00 | Adds information and product images to the inbox notes |
| `kb-git-backup` | Each day, 04:00 | Pushes the vault to GitHub. See [backup.md](backup.md) |
| `kb-vault-health-check` | Sunday, 06:00 | Examines the vault |
| `homelab-log-review` | Each day, 07:00 | Finds new problems in the logs. See [Log Review](#log-review) |
| `nixos-flake-updater` | Sunday, 08:00 | Opens a pull request with NixOS updates. See [Flake Updates](#flake-updates) |

If a job fails, it sends an alert to the ntfy topic `homelab-alerts`. The logs go to Loki.

### Log Review

The job reads Loki through the Executor app `homelab-logs`. It compares the last day with the 7 days before it and with a local baseline of 90 days. Then it sends a report to the Matrix room `Homelab Logs`. If there are no problems, the report says so.

- The file `known-noise.md` in `.agents/skills/homelab-log-review/` contains the patterns to ignore.
- To mute a pattern, reply in the thread. The tool `homelab-log-baseline` keeps the mutes in `/home/kay/.local/state/homelab-log-review`.
- `gpu-worker` and `nuc` can be off. The job does not report this as a problem.

### Flake Updates

The job updates all inputs in `NixOS/flake.lock` in a temporary worktree. It evaluates all nodes and compares the versions before and after the update. `agy` then writes an analysis of breaking changes with a `Risk` score from 1 to 10.

The result is one pull request on the branch `chore/flake-update`. If the evaluation fails, the pull request has a `Risk` score of 9 or 10. A summary goes to the Matrix room `Homelab`.

## Hindsight

[Hindsight](https://github.com/vectorize-io/hindsight) is the memory of the agents. Its UI is at `hindsight.home.stefancyliax.de` and its API is at `hindsight-api.home.stefancyliax.de`. It uses three models:

| Task | Model | Location |
|---|---|---|
| Embeddings | EmbeddingGemma 2 (Q8_0, 768 dimensions) | `hindsight-embeddings`, `10.1.23.12:8082` |
| Retain and consolidation | Gemma 4 E2B (Q4_K_M), CPU only | `hindsight-llm`, `10.1.23.12:8081` |
| Reflect | `qwen3.6-35b` | [`gpu-worker`](gpu-worker.md) |

Hindsight can keep and find memories when `gpu-worker` is off. The work instance on `work-tools-node` uses the first two models for all tasks.

**CAUTION:** Do not change the embedding model or its dimensions. Hindsight cannot convert memories that it already contains.

## Speaches

[Speaches](https://github.com/speaches-ai/speaches) changes speech to text. Its API is compatible with OpenAI and is at `http://10.1.23.12:8000/v1`. The model is `deepdml/faster-whisper-large-v3-turbo-ct2`. A short message takes approximately 9 seconds.

The model is in the volume `speaches_hf_cache`. If the volume is new, download the model one time:

```bash
curl -X POST http://10.1.23.12:8000/v1/models/deepdml/faster-whisper-large-v3-turbo-ct2
```

## Executor

[Executor](https://executor.sh/) is an MCP gateway. It gives the agents one endpoint for all connected accounts and services: `https://executor.home.stefancyliax.de/org/<org>/mcp`. Persons log in through [Authelia](deployment.md#executor). Caddy does not use forward auth here, because the agents send a bearer token.

| App | Function |
|---|---|
| `s3-publish` | Publishes files to [Garage](#garage) |
| `agent-browser` | Controls the [Agent Browser](#agent-browser) |
| `homelab-logs` | Reads Loki |
| `home-assistant` | Connects to the MCP server of [Home Assistant](home-assistant.md#agent-access) |
| `grimmory` | Finds books and reads EPUB chapters. It uses its own OPDS user in Grimmory, not the Authelia login |

The source of the last three apps is in `agent-tools-stack/executor-apps/`.

**CAUTION:** Install only apps that you wrote or examined. `EXECUTOR_APPS_ALLOW_PRIVATE_FETCH` gives all apps access to the LAN and Tailscale.

The volume `executor_data` contains the database and the apps. Dockhand supplies the two keys as `BETTER_AUTH_SECRET` and `EXECUTOR_ENCRYPTION_KEY`.

**CAUTION:** Keep a copy of `EXECUTOR_ENCRYPTION_KEY` in the password manager. Without this key, you must connect each account again.

### Complete the SSO Setup

If the variables are not set, Executor uses the key files in the volume and SSO is off.

1. Set `BETTER_AUTH_SECRET` and `EXECUTOR_ENCRYPTION_KEY` in Dockhand. Use the original values from `auth-secret.key` and `encryption.key` in the volume.
2. Set `EXECUTOR_CLIENT_SECRET` in Dockhand. This variable enables SSO.
3. Deploy the stack.
4. Log in with the password of the owner account.
5. Connect the account to SSO on its Security page. The email address must be the same as in Authelia.
6. Make sure that the SSO login operates.
7. Delete the two key files from the volume.

## Agent Browser

The agents share one Chromium browser with a display. Many sites block headless browsers.

- **Access for persons:** Use `https://browser.home.stefancyliax.de` (behind Authelia). Log in to sites or complete a 2FA step there.
- **Access for agents:** Use the Executor app `agent-browser`. The ports of CDP (`9222`) and Playwright MCP (`8931`) are not open on the LAN.
- **Profile:** The volume `chromium_config` contains the logins and cookies. Do not change `--user-data-dir` or `hostname: chromium`. Without them, remote debugging or the profile lock fails.

## Garage

[Garage](https://garagehq.deuxfleurs.fr/) is an S3 server for development data. It has one node, no redundancy and no backup. `modules/garage.nix` contains the service, the disk and the RPC secret.

| Item | Value |
|---|---|
| S3 API | `https://s3.home.stefancyliax.de`, region `garage`, path-style |
| Web address | `https://artifacts.home.stefancyliax.de`. The host name selects the bucket |
| Bucket | `artifacts`. The file `demo/index.html` is at `https://artifacts.home.stefancyliax.de/demo/` |
| Keys | One key with write access for each machine: `agent-node`, `desktop` |

To publish an artifact, use the skill `publish-s3`. A login is not necessary to read an artifact.

The layout, the buckets and the keys are not in the repository. On a new node, set them manually:

```bash
sudo garage status                                            # shows the node ID
sudo garage layout assign -z dc1 -c 230G <node-id>
sudo garage layout apply --version 1                          # current layout version + 1
sudo garage bucket create artifacts && sudo garage bucket website --allow artifacts
sudo garage key create <machine> && sudo garage bucket allow --read --write artifacts --key <machine>
sudo garage key info <machine> --show-secret                  # shows the secret again
```

For a new major version of Garage, read its migration notes. Then change `pkgs.garage_2` in the module.

## Matrix Homeserver

A private [Synapse](https://github.com/element-hq/synapse) server connects you to the agents. The server name is `matrix.home.stefancyliax.de`. You cannot change this name later.

| Item | Description |
|---|---|
| Clients | Element or Element X, on the LAN or Tailscale |
| Agents | Connect directly to `http://10.1.23.12:8008`, thus they do not depend on `phil` |
| Security | No federation and no registration. Rooms with the agents are not encrypted |
| Public configuration | `synapse_homeserver` in `agent-tools-stack/docker-compose.yml`. Hawser deploys only the Compose file, thus the configuration is in that file |
| Secret configuration | `/data/secrets.yaml` in the volume `synapse_data`. The database password is also in Dockhand as `SYNAPSE_DB_PASSWORD` |
| Push messages | [ntfy](monitoring.md#notifications) is the UnifiedPush gateway. `ip_range_whitelist` must contain `10.1.23.184`, because Synapse blocks private addresses |

### Install Synapse

Do these steps on `agent-tools-node` before the first start. Find the volume name with `docker volume ls`.

1. Write `secrets.yaml` to the volume. Use the same password as in Dockhand. The password must not contain `"` or `\`.
   ```bash
   read -rsp "SYNAPSE_DB_PASSWORD: " DBPW; echo
   REGSECRET=$(tr -dc 'A-Za-z0-9' </dev/urandom | head -c 64)
   cat <<EOF_SECRETS | docker run --rm -i -v agent-tools-stack_synapse_data:/data alpine sh -c 'cat > /data/secrets.yaml && chmod 600 /data/secrets.yaml'
   database:
     name: psycopg2
     args:
       user: synapse
       password: "$DBPW"
       dbname: synapse
       host: synapse-db
       cp_min: 5
       cp_max: 10
   registration_shared_secret: "$REGSECRET"
   EOF_SECRETS
   ```
2. Make the signing key and set the file owner:
   ```bash
   docker run --rm -v agent-tools-stack_synapse_data:/data --entrypoint generate_signing_key \
     ghcr.io/element-hq/synapse:latest -o /data/matrix.home.stefancyliax.de.signing.key
   docker run --rm -v agent-tools-stack_synapse_data:/data alpine chown -R 991:991 /data
   ```
3. Start the stack in Dockhand.
4. Make the accounts:
   ```bash
   docker exec -it synapse register_new_matrix_user -c /data/secrets.yaml -u stefan --admin http://localhost:8008
   docker exec -it synapse register_new_matrix_user -c /data/secrets.yaml -u hermes --no-admin http://localhost:8008
   docker exec -it synapse register_new_matrix_user -c /data/secrets.yaml -u agy --no-admin http://localhost:8008
   ```
5. Open `https://ntfy.home.stefancyliax.de/_matrix/push/v1/notify`. The correct answer is `{"unifiedpush":{"gateway":"matrix"}}`.

## Tag Watcher (🔲 Planned)

`kb-tag-watcher` will find the tag `#agy` in the vault and give the task to `agy`. It will run as `kay` on `agent-node`, thus the tag operates from each device.

- It will write to the note only one time, after the task is complete. This prevents Obsidian Sync conflicts.
- It will keep its state in `/home/kay/.local/state/`.
- It will ignore `.obsidian/`, `.agents/`, `_Meta/Templates/`, `_Meta/Skills/`, `attachments/` and code blocks.
- It will send an alert to `homelab-alerts` if a task fails.

For the open questions, see the [README](../README.md#agents).
