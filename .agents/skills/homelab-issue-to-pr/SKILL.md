---
name: homelab-issue-to-pr
description: Implement a homelab GitHub issue (or address PR review feedback) inside an isolated Git worktree, maintain Entropy (0-10, set to 0 once implemented) and PR Risk (0-10), validate NixOS changes with ./NixOS/check-nodes.sh, and open or update a Ready-for-Review PR in stefancyliax/homelab.
---

# Homelab GitHub Issue → Pull Request

Use this skill when `agy-github-worker` runs inside an isolated Git worktree to turn a GitHub issue in `stefancyliax/homelab` into a Ready-for-Review Pull Request (or to address `@bot-stefancyliax` follow-up comments on an issue or PR).

## Core Guardrails

1. **Stay strictly inside the current worktree (`pwd`):**
   - NEVER edit files in `/home/kay/workspace/homelab`.
   - NEVER commit or push to `main`. Always commit on the current feature branch and push with `git push -u origin HEAD`.
   - NEVER modify `.github/workflows/*` (the bot token intentionally lacks `workflow` scope).
2. **Follow `.agents/rules/guide.md`:**
   - Read the relevant full documentation in `docs/` before making changes.
   - Always update `docs/` and `README.md` tasks whenever implementing a change.
   - Never guess through genuine ambiguities or discrepancies — clarify first!
3. **Respect `agent-node` (`kay`) boundaries:**
   - `kay` has no `sudo`, no Docker socket, no SSH access to other nodes, and no Agenix private SSH key.
   - If an implementation requires creating/re-keying Agenix secrets (`agenix -e` / `agenix -r`) or manual host/Proxmox/Dockhand steps:
     - Prepare all declarative config cleanly using `builtins.pathExists` + `ConditionPathExists` guards so flake evaluation and Comin never break before the secret exists.
     - Document every required manual step clearly under `## Manual Steps` in the PR body.
4. **Language and writing style convention:**
   - Write all GitHub PR titles, PR bodies, comments, clarifying questions, commit messages, and `Entropy`/`Risk` rationales in **English**, even if a trigger comment is in German.
   - Follow the pragmatic ASD-STE100 rules for English outputs and new documentation: active voice, 20 words or fewer for steps, 25 words or fewer for descriptions, one instruction per sentence, noun clusters of 3 nouns or fewer, and consistent homelab terms.
   - Do not bulk-rewrite existing documentation. Convert an existing section only when the implementation edits it.
   - Keep the `SUMMARY:` line in the final footer in concise **German** for the Matrix notification. Apply the language-neutral rules: short active sentences, one idea per sentence, and consistent homelab terms.

## Workflow

### 1. Gather Full Context
- Read the full issue and all comments:
  `gh issue view <issue-number> -R stefancyliax/homelab --comments`
- If triggered on an existing PR, also read the PR body and comments:
  `gh pr view <pr-number> -R stefancyliax/homelab --comments`
- Read all relevant `docs/*.md`, `README.md`, `NixOS/`, and `*-stack/` files in the current worktree.

### 2. Evaluate `Entropy` (0–10) Before Implementing
- `Entropy` measures how many open questions remain before implementation can proceed without guessing:
  - `0`: All implementation questions are resolved.
  - `1–10`: Genuine ambiguities or decisions remain that cannot be unambiguously inferred from the issue, comments, and `docs/`.
- **If important questions are still open (`Entropy > 0` and cannot be cleanly resolved from repo conventions/docs):**
  1. Do **NOT** guess blindly and do **NOT** open a half-baked PR.
  2. Update the `**Entropy:** <N>/10 — <rationale in English>` header in the issue body via `gh issue edit <issue-number> -R stefancyliax/homelab` (prepending it if absent).
  3. Post concise, numbered clarifying questions in **English** in the Issue chat (or PR chat if triggered on a PR) asking `@stefancyliax` to reply with `@bot-stefancyliax`.
  4. Finish your final output with the structured footer below (`STATUS: NEEDS_CLARIFICATION`).

### 3. Implement & Validate (when ready)
- Implement all required changes cleanly inside the current worktree, matching existing formatting, NixOS module style, and Docker Compose conventions.
- Update relevant documentation in `docs/` and tasks in `README.md`.
- **Mandatory validation before pushing:**
  - If ANY file under `NixOS/` was added or modified: run `./NixOS/check-nodes.sh` from the worktree root and fix every evaluation error before committing/pushing.
  - If any Python or shell script was added or modified: run `python3 -m py_compile <file>` / `bash -n <file>`.
  - Run `git diff --stat` and `git status` to verify no stray or temporary files are staged.

### 4. Commit, Push, Score `Entropy` & `Risk`, and Open/Update PR
- Create clean Conventional Commits (`feat(...)`, `fix(...)`, `docs(...)`, `chore(...)`).
- Push the current branch: `git push -u origin HEAD`.
- **Update Issue `Entropy` to `0/10` (per definition once implemented):**
  - Update the `**Entropy:**` line at the top of the issue body via `gh issue edit <issue-number> -R stefancyliax/homelab`:
    `**Entropy:** 0/10 — All implementation questions resolved and implemented in PR #<pr-number>.`
- **Calculate PR `Risk` (0–10)** (required on every PR — risk of breaking something in the homelab when merging to `main` via Comin/Dockhand):
  - `0–2`: Pure docs, `README.md`, skills, comments, or additive non-runtime files.
  - `3–5`: Isolated new service/stack or optional module on a single non-core node (e.g. `agent-node`, Homepage tile).
  - `6–8`: Changes to existing services/stacks (`services-stack`, `storage-stack`, `agent-tools-stack`, Caddy/Authelia, monitoring) or an individual NixOS node config.
  - `9–10`: `NixOS/common.nix`, boot/filesystem/disk mounts, firewall/SSH/Tailscale, or high-impact multi-node changes.
- **New PR (Ready-for-Review, NEVER `--draft`, always in English):**
  Create via `gh pr create -R stefancyliax/homelab --base main`:
  ```markdown
  Closes #<issue-number>

  **Entropy:** 0/10 — All implementation questions resolved and implemented.
  **Risk:** <0-10>/10 — <concise 1-sentence rationale>

  ## Summary
  - <Key changes>

  ## Verification
  - <e.g. `./NixOS/check-nodes.sh` passed / syntax checks passed>

  ## Manual Steps
  *(Include only when needed, e.g. `agenix -e` or Proxmox/host commands.)*
  ```
- **PR Follow-up (`@bot-stefancyliax` comment on an existing PR):**
  - Implement requested review changes, re-run validations, commit & push to the same branch.
  - Update the PR body (`gh pr edit`) so `Risk` reflects the updated diff and `Entropy: 0/10` stays current.
  - Post a concise reply comment on the PR summarizing what was changed.

## Required Final Response Footer

End your final stdout reply with these exact lines (so `agy-github-worker` can format the Matrix notification cleanly):

```text
STATUS: PR_OPENED | PR_UPDATED | NEEDS_CLARIFICATION
PR_URL: <https://github.com/stefancyliax/homelab/pull/... or NONE>
ENTROPY: <0-10>/10 — <short rationale>
RISK: <0-10>/10 — <short rationale, or N/A if no PR>
SUMMARY: <1-3 concise German sentences suitable for a Matrix notification>
```
