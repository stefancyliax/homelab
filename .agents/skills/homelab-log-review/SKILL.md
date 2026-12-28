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
3. **Be ruthless about signal over noise — only report genuinely weird, persistent, or actionable issues:**
   - Filter through all three layers:
     1. **7-day Loki pattern novelty** (`detectAnomalies`) — separates `newPatterns` and `spikingPatterns` from steady `recurringPatterns`.
     2. **90-day persistent local baseline & quick-mutes** (`homelab-log-baseline ingest`) — downgrades periodic patterns (`known_periodic`) and suppresses local mutes (`muted`).
     3. **Repo known-noise rules** (`.agents/skills/homelab-log-review/known-noise.md`) — always skip patterns documented there.
   - **Collapse incidents by root cause, NEVER list individual log lines:**
     - If one service restart or outage triggers 10 related lines (retries, tracebacks, `connection refused` in Caddy, DB-closed warnings during shutdown) within the same ~2-minute window, correlate their timestamps and treat them as **one** event.
     - If a container/stack restart recovered cleanly on its own (e.g. a Dockhand or Comin deploy), **omit it from alerts** (you may mention it in 4 words in the Summary line if relevant).
   - **Ignore low-value one-off warnings** (`infrequentPatterns` or single isolated warnings) unless they point to data loss, disk/filesystem errors, OOM kills, security/auth anomalies, or a broken service.
4. **Write reports and replies in pragmatic ASD-STE100 English:**
   - Use active voice, 20 words or fewer for steps, 25 words or fewer for descriptions, one idea per sentence, noun clusters of 3 nouns or fewer, and consistent homelab terms.
   - Format reports cleanly for Matrix. Do not use `file://` or `conversation://` links; use plain repo paths like `NixOS/common.nix`.

## Expected Node Fleet

Use `docs/architecture.md` as the source of truth if the fleet changes. Currently:

- **Always-on nodes (expected to emit logs in every 24h window):**
  - `infra-node`, `services-node`, `storage-node`, `agent-node`, `agent-tools-node`, `runner-node`, `frigate-node`, `dev-node`
- **Optionally offline nodes (zero logs = expected, NOT an alert):**
  - `gpu-worker` (powered on via Wake-on-LAN only when needed)
  - `nuc` (bare-metal dev workstation, may be off)
  - `canary-node` (on-demand VM on `vault`, powered on only during weekly flake update tests)

## Daily Review Workflow

1. **Run per-source anomaly detection + host overview:**
   - Call `tools["homelab-logs"].detectAnomalies` with the exact `[start, end]` window and `baselineDays: 7`.
   - Call `tools["homelab-logs"].summary` with the same `[start, end]` and `baselineDays: 7` for total log volume and host coverage.
   - Flag any **always-on node** missing from `activeHosts`. Note whether `gpu-worker` was online.
2. **Ingest into the 90-day local baseline & apply local mutes:**
   - Pipe the `detectAnomalies` JSON into `homelab-log-baseline ingest --date YYYY-MM-DD` (via stdin or a temp file in `/tmp` removed afterwards).
   - Focus ONLY on `newPatterns` and `spikingPatterns` (ignore `recurringSummary`, `knownPeriodicSummary`, `mutedSummary`, and routine `infrequentPatterns`).
3. **Apply `known-noise.md`, correlate timestamps, and verify root cause:**
   - Read `.agents/skills/homelab-log-review/known-noise.md` and drop every matching pattern.
   - Check `firstSeen`/`lastSeen` across services: if multiple errors cluster in the exact same 1–2 minute window of a stack restart and do not recur afterwards, treat them as a single clean restart rather than an active failure.
   - For genuine remaining anomalies, drill in briefly with `queryLogs` (`deduplicate: false`) and check `docs/` or service configs to confirm root cause and impact.
4. **Check for high-impact non-error anomalies:**
   - Run one targeted `queryLogs` (`severity: "all"`, `job: "systemd-journal"`, `search: "Failed with result|oom-kill|Out of memory|segfault|I/O error|BTRFS error|XFS.*error|corrupt|read-only file system"`) for `[start, end]`.

## Report Format (Daily Scheduled Run)

Keep every report **short and scannable in 10 seconds on a phone** (target under ~15–20 lines total):

- **Hard cap:** Maximum **5 bullets** in `Critical / Action Needed` and **5 bullets** in `Watch / Unusual`. One bullet per root-cause incident (never multiple bullets for the same failure). If more minor items remain, add a single line: `(+ N minor items — reply to inspect)`.
- **When genuinely weird/actionable anomalies are found:**
  - Header:
    - `🔴 Homelab Log Review (YYYY-MM-DD)` — critical/actionable failure (crash loop, failed service/backup/Comin, silent always-on node, disk/OOM/auth issue, ongoing unhandled app exceptions).
    - `🟡 Homelab Log Review (YYYY-MM-DD)` — watch items only (unexplained spikes or persistent new warnings).
  - Sections (omit empty sections):
    - `### Critical / Action Needed` — concise bullet: **`host / source`** (`NEW` or `SPIKE xN vs avg M`, `[sig:<signatureId>]`): 1-sentence root cause + concrete next step.
    - `### Watch / Unusual` — concise bullet with `[sig:<signatureId>]`: 1-sentence summary.
    - `### Summary` — 1–2 compact lines: window, active hosts count, total lines, and auto-filtered counts (`N` recurring, `M` muted, `K` known-noise).
  - Footer: `Reply in thread to dig deeper or mute (e.g. "mute <sig>").`

- **When nothing weird is found (quiet day):**
  - Header: `✅ Homelab Log Review (YYYY-MM-DD) — All clear`
  - 2–3 short bullets: window & all always-on hosts reporting, total lines scanned, and 1-line summary of filtered baseline noise.

## Interactive Follow-Ups (Matrix Thread Replies)

When answering a follow-up message in the `Homelab Logs` Matrix room:
- **Deep dives:** Use `tools["homelab-logs"].queryLogs` (`deduplicate: false`, `severity: "all"`) or `queryRaw` to inspect surrounding lines, exact timestamps, and root cause.
- **Quick-muting recurring noise:** When the user says a pattern is expected and should be ignored (e.g. *"mute e8980d9c3110, expected during uploads"* or *"ignore that authelia timeout"*), run:
  - By signature ID (preferred):
    `homelab-log-baseline mute --signature-id <12-char-id> --reason "<short reason>"`
  - Or by source + regex:
    `homelab-log-baseline mute --host <host> --source <source> --regex "<pattern>" --reason "<short reason>"`
  - Confirm the created mute ID (`mute-N`) in your reply.
- **Managing mutes / baseline:**
  - `homelab-log-baseline list-mutes`
  - `homelab-log-baseline unmute --id mute-N` (or `--signature-id <id>`)
  - `homelab-log-baseline status`
- **Permanent repo edits:** Remember `/home/kay/workspace/homelab` is read-only here; if a pattern should also be added to `known-noise.md` or fixed in config, note that it can be raised as an issue in the `Homelab` room.
