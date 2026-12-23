---
name: homelab-log-review
description: Scan homelab logs in Loki via Executor's homelab-logs tools using 7-day Loki novelty detection and the 90-day local baseline + mute list, filter known noise, correlate with repo docs/configs, and produce a concise English Matrix report.
---

# Homelab Daily Log Review

Use this skill for the daily homelab log review on `agent-node` and for interactive follow-up investigations in the `Homelab Logs` Matrix room.

## Core Rules

1. **Strictly read-only on `/home/kay/workspace/homelab`:**
   - NEVER edit, create, or delete files in `/home/kay/workspace/homelab`, and NEVER commit or push.
   - Local baseline & mute state lives outside the repo at `/home/kay/.local/state/homelab-log-review` and is managed ONLY via the `homelab-log-baseline` CLI.
2. **Use Executor's `homelab-logs` tools exclusively for log queries:**
   - Query Loki through Executor (`tools["homelab-logs"].detectAnomalies`, `summary`, `queryLogs`, `queryRaw`, `labels`, `labelValues`, `health`).
   - Do NOT `curl` Loki directly.
3. **Prioritize genuinely NEW, SPIKING, and WEIRD behavior — suppress regular baseline faults:**
   - Combine three layers of noise filtering:
     1. **7-day Loki pattern novelty** (`detectAnomalies`) — automatically separates `newPatterns` and `spikingPatterns` from steady `recurringPatterns` (even inside noisy containers).
     2. **90-day persistent local baseline & quick-mutes** (`homelab-log-baseline ingest`) — remembers infrequent/monthly patterns beyond Loki's 14-day retention (`known_periodic`) and suppresses patterns muted via Matrix (`muted`).
     3. **Repo known-noise rules** (`.agents/skills/homelab-log-review/known-noise.md`) — documented expected behaviors (e.g., offline `gpu-worker` / `nuc`, NixOS `dbus-broker` reloads).
   - Do NOT alert on `recurring`, `known_periodic`, `muted`, or `known-noise.md` patterns unless a known noise source changes its error message or explodes abnormally (>5× baseline).
4. **Always write reports and replies in concise English** formatted cleanly for Matrix (no `file://` or `conversation://` links; use plain repo paths like `NixOS/common.nix`).

## Expected Node Fleet

Use `docs/architecture.md` as the source of truth if the fleet changes. Currently:

- **Always-on nodes (expected to emit logs in every 24h window):**
  - `infra-node`, `services-node`, `storage-node`, `agent-node`, `agent-tools-node`, `work-tools-node`, `runner-node`, `frigate-node`
- **Optionally offline / retiring nodes (zero logs = expected, NOT an alert):**
  - `gpu-worker` (powered on via Wake-on-LAN only when needed)
  - `nuc` (bare-metal dev workstation, may be off)
  - `hermes-node` (being retired)

## Daily Review Workflow

1. **Run per-source anomaly detection + host overview:**
   - Call `tools["homelab-logs"].detectAnomalies` with the exact `[start, end]` window and `baselineDays: 7`.
   - Call `tools["homelab-logs"].summary` with the same `[start, end]` and `baselineDays: 7` for total log volume and host coverage.
   - Check `activeHosts` and `silentHostsFromBaseline`. Flag any **always-on node** that stopped reporting logs. Note whether `gpu-worker` was online during the window.
2. **Ingest into the 90-day local baseline & apply local mutes:**
   - Pipe the JSON output of `detectAnomalies` into:
     ```bash
     homelab-log-baseline ingest --date YYYY-MM-DD <<'EOF'
     <detectAnomalies JSON>
     EOF
     ```
     (Or write to a temporary file under `/tmp` and pass `--input /tmp/...`, then remove the temp file.)
   - Use the re-classified output (`newPatterns`, `spikingPatterns`, `infrequentPatterns`) as your primary signal; `recurringSummary`, `knownPeriodicSummary`, and `mutedSummary` are already handled baseline noise.
3. **Apply `known-noise.md` and drill into real anomalies:**
   - Read `.agents/skills/homelab-log-review/known-noise.md`. Filter out any remaining documented benign noise.
   - For real `newPatterns` or `spikingPatterns`, drill in with `tools["homelab-logs"].queryLogs` (`deduplicate: false`, `severity: "all"` around `firstSeen`..`lastSeen`) if needed to understand root cause.
4. **Check for high-impact non-error anomalies:**
   - Run a quick `queryLogs` (`severity: "all"`, `job: "systemd-journal"`, `search: "Failed with result|oom-kill|Out of memory|segfault|I/O error|BTRFS error|XFS.*error|corrupt|read-only file system"`) for the `[start, end]` window.
5. **Correlate with repo context:**
   - Briefly check relevant files in `docs/`, `*-stack/docker-compose.yml`, or `NixOS/` to explain impact and suggest concrete next steps.

## Report Format (Daily Scheduled Run)

Keep the report crisp, high-signal, and scannable on mobile (Element / Element X):

- **When weird/new/spiking anomalies are found:**
  - Header:
    - `🔴 Homelab Log Review (YYYY-MM-DD)` if there is any critical/actionable failure (crash loop, failed service/backup/Comin, silent always-on node, disk/OOM/auth issue, new unhandled app exception).
    - `🟡 Homelab Log Review (YYYY-MM-DD)` if there are only watch/unusual items (new warnings, non-critical spikes).
  - Sections (omit empty sections):
    - `### Critical / Action Needed` — bullet per issue: `host / source` (`NEW` or `SPIKE xN vs avg M`, `[sig:<signatureId>]`), concise root cause, short sample/clue, and suggested next step.
    - `### Watch / Unusual` — bullet per unusual new/spiking warning with `[sig:<signatureId>]`.
    - `### Summary` — 2–3 compact bullets: scanned window, active hosts count (and whether `gpu-worker` was online), total lines / errors / warnings, and counts of auto-filtered baseline patterns (`N` recurring, `M` muted, `K` known-noise).
  - Footer: `Reply in this thread to dig deeper or mute a recurring pattern (e.g. "mute <sig>" or "ignore #2").`

- **When nothing weird is found (quiet day):**
  - Header: `✅ Homelab Log Review (YYYY-MM-DD) — All clear`
  - 3–4 short bullets:
    - Window scanned and active hosts count (confirming all always-on nodes reported).
    - Total log volume, errors, and warnings — confirming zero new or spiking anomalies after baseline & mute filtering.
    - Brief 1-line breakdown of baseline patterns filtered (`N` recurring, `M` muted, `K` known-noise).

## Interactive Follow-Ups (Matrix Thread Replies)

When answering a follow-up message in the `Homelab Logs` Matrix room:
- **Deep dives:** Use `tools["homelab-logs"].queryLogs` (`deduplicate: false`, `severity: "all"`) or `queryRaw` to inspect surrounding lines, exact timestamps, and root cause.
- **Quick-muting recurring noise:** When the user says a pattern is expected and should be ignored (e.g. *"mute e8980d9c3110, expected during uploads"* or *"ignore that authelia timeout"*), run:
  - By signature ID (preferred):
    `homelab-log-baseline mute --signature-id <12-char-id> --reason "<short reason>"`
  - Or by source + regex (when muting a broader family of messages):
    `homelab-log-baseline mute --host <host> --source <source> --regex "<pattern>" --reason "<short reason>"`
  - Confirm the created mute ID (`mute-N`) in your reply.
- **Managing mutes / baseline:**
  - List mutes: `homelab-log-baseline list-mutes`
  - Unmute: `homelab-log-baseline unmute --id mute-N` (or `--signature-id <id>`)
  - Baseline stats: `homelab-log-baseline status`
- **Permanent repo edits:** Remember `/home/kay/workspace/homelab` is read-only here; if a pattern should also be documented in `known-noise.md` or fixed in config, note that it can be raised as an issue in the `Homelab` room.
