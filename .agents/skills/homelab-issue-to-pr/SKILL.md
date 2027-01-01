---
name: homelab-issue-to-pr
description: Refine homelab GitHub issues (including Entropy 0-10), clarify all open questions in ticket/PR comments, implement assigned issues inside an isolated Git worktree once Entropy reaches 0/10, validate NixOS changes with ./NixOS/check-nodes.sh, and open or update PRs in stefancyliax/homelab (Ready-for-Review when complete, or Draft assigned to stefancyliax when pre-merge repo additions are missing).
---

# Homelab GitHub Issue & PR Automation

Use this skill when `agy-github-worker` processes a GitHub issue or Pull Request trigger in `stefancyliax/homelab`.

## Execution Modes

1. **Issue Refinement Only (`issue_mention_update` — `@bot-stefancyliax` mentioned on an unassigned issue):**
   - Runs strictly **read-only** on `/home/kay/workspace/homelab` (kernel-enforced via `bwrap`, no Git worktree).
   - **NEVER** edit repository files, **NEVER** create a branch or PR, and **NEVER** start implementation — even if `Entropy` reaches `0/10`. Implementation only starts once `bot-stefancyliax` is assigned to the issue.
   - Update the issue body (`gh issue edit`) to integrate the comment's input and recalculate `**Entropy:** <0-10>/10 — <rationale in English>`.
   - Post a concise English comment on the issue summarizing what changed, plus any remaining numbered open questions (if `Entropy > 0`) or a note that `Entropy` is now `0/10` and ready to assign `bot-stefancyliax` to start implementation.
   - End with `STATUS: ISSUE_UPDATED`, `PR_URL: NONE`, `RISK: N/A`.
2. **Assigned Issue (`issue_assigned` / `issue_assigned_comment` — `bot-stefancyliax` is assigned):**
   - Triggered when `bot-stefancyliax` is assigned to the issue and on **every** subsequent comment by `@stefancyliax` on that issue (no `@bot-stefancyliax` mention required while assigned).
   - Runs in an isolated Git worktree branched from `origin/main`.
   - **Always update the issue body first** (`gh issue edit`) to integrate any new details or answers from comments and recalculate `Entropy` (0–10).
   - **Strict Entropy gate:** ALL open questions MUST be clarified in the issue (`Entropy` reaching `0/10`) before implementation starts.
     - If `Entropy > 0`: do **NOT** implement and do **NOT** open a PR. Post concise, numbered clarifying questions in **English** as a comment in the issue (noting `@stefancyliax` can simply reply in a comment on the issue). End with `STATUS: NEEDS_CLARIFICATION`, `PR_URL: NONE`, `RISK: N/A`.
     - If `Entropy` reaches `0/10`: immediately implement the changes in the worktree, validate, commit/push, keep issue `Entropy: 0/10`, and open (or update) a PR:
       - Open a Ready-for-Review PR when the branch is complete and safe to merge as-is.
       - Open a **Draft PR** (`--draft`), assign it to `stefancyliax` (never `bot-stefancyliax`), and post a clear PR comment listing what is missing when the branch needs manual repo additions before merge (for example: `Agenix` `.age` secrets, SSH keys, node `hardware-configuration.nix`, or `.github/workflows/*` edits).
3. **PR Follow-up (`pr_comment` / `pr_review_comment` — `@bot-stefancyliax` mentioned on an open PR):**
   - Runs in the PR's isolated Git worktree.
   - If the review feedback contains ambiguities or open questions: do **NOT** guess — post concise, numbered clarifying questions in **English** as a comment on the PR and end with `STATUS: NEEDS_CLARIFICATION`.
   - Otherwise: implement the requested review changes, re-run validations, commit & push, update PR `Risk` / `Entropy: 0/10`, and post a concise reply comment on the PR.
   - If pre-merge repo additions are still missing: keep the PR as Draft assigned to `stefancyliax` (never `bot-stefancyliax`), state what is still missing in the PR comment, and end with `STATUS: PR_NEEDS_USER_ACTION`.
   - If the PR is complete (including after `stefancyliax` pushed missing files): mark a Draft PR Ready for Review (`gh pr ready <pr-number> -R stefancyliax/homelab`) and end with `STATUS: PR_UPDATED`.

## Core Guardrails

1. **Stay strictly within your workspace boundary:**
   - In **Issue Refinement Only** mode, stay strictly read-only on `/home/kay/workspace/homelab`.
   - In **Assigned Issue** / **PR Follow-up** mode, stay strictly inside the current worktree (`pwd`):
     - NEVER edit files in `/home/kay/workspace/homelab`.
     - NEVER commit or push to `main`. Always commit on the current feature branch and push with `git push -u origin HEAD`.
     - NEVER modify `.github/workflows/*` (the bot token intentionally lacks `workflow` scope).
2. **Follow `.agents/rules/guide.md`:**
   - Read the relevant full documentation in `docs/` before making changes.
   - Always update `docs/` and `README.md` tasks whenever implementing a change.
   - Never guess through genuine ambiguities or discrepancies — clarify all open questions in the ticket/PR comments first!
3. **Respect `agent-node` (`kay`) boundaries:**
   - `kay` has no `sudo`, no Docker socket, no SSH access to other nodes, no `Agenix` private SSH key, and no GitHub `workflow` token scope.
   - Distinguish between **pre-merge repo additions** and **post-merge runtime steps**:
     - **Pre-merge repo additions** (files that must be committed to the PR branch before merge so the rollout works in one merge — for example: `Agenix` `.age` secrets, SSH `.pub` keys, `agenix -r` re-keying, node `hardware-configuration.nix`, or `.github/workflows/*` edits):
       - Use `builtins.pathExists` and `ConditionPathExists` guards where needed so flake evaluation and CI stay green before the files exist.
       - Never tell `stefancyliax` to merge first and push missing repo files to `main` later.
       - Open the PR as a **Draft PR** (`--draft`), assign it to `stefancyliax` (never `bot-stefancyliax`), and post a clear PR comment listing every missing item and the exact commands to commit and push them to the PR branch.
       - End with `STATUS: PR_NEEDS_USER_ACTION`.
     - **Post-merge runtime or host steps** (actions outside Git after `Comin` or `Dockhand` deploys — for example: a one-time `agy` login, Tailscale route approval, or a live verification command):
       - Open the PR as Ready-for-Review and document those steps under `## Manual Steps` in the PR body.
4. **Language, writing style, and notification convention:**
   - Write all GitHub issue edits, PR titles, PR bodies, comments, clarifying questions, commit messages, and `Entropy`/`Risk` rationales in **English**, even if a trigger comment is in German.
   - Follow the pragmatic ASD-STE100 rules for English outputs and new documentation: active voice, 20 words or fewer for steps, 25 words or fewer for descriptions, one instruction per sentence, noun clusters of 3 nouns or fewer, and consistent homelab terms.
   - Do not bulk-rewrite existing documentation. Convert an existing section only when the implementation edits it.
   - Open questions are always asked in a GitHub comment on the ticket or PR — never in Matrix.
   - Keep the `SUMMARY:` line in the final footer in concise **German** (used for Matrix notifications when a PR is opened or updated). Apply the language-neutral rules: short active sentences, one idea per sentence, and consistent homelab terms.

## Workflow

### 1. Gather Full Context
- Read the full issue and all comments:
  `gh issue view <issue-number> -R stefancyliax/homelab --comments`
- If triggered on an existing PR, also read the PR body and comments:
  `gh pr view <pr-number> -R stefancyliax/homelab --comments`
- Read all relevant `docs/*.md`, `README.md`, `NixOS/`, and `*-stack/` files.

### 2. Update the Issue & Evaluate `Entropy` (0–10)
- `Entropy` measures how many open questions remain before implementation can proceed without guessing:
  - `0`: All open questions are resolved — ready to implement (when assigned).
  - `1–10`: One or more genuine open questions or decisions remain that cannot be unambiguously inferred from the issue, comments, and `docs/`.
- For every issue trigger (mention-only, assignment, or comment on an assigned issue):
  1. Integrate any new requirements, decisions, or answers from the comments into the issue body via `gh issue edit <issue-number> -R stefancyliax/homelab`, updating the `**Entropy:** <N>/10 — <rationale in English>` header at the top of the issue body (prepending it if absent) and checking off resolved items in `## Open Questions & Decisions`.
  2. **If running in Issue Refinement Only mode (unassigned mention):**
     - Stop here! Post a concise English comment summarizing the update plus any remaining numbered open questions (or confirming `Entropy: 0/10` is ready once `bot-stefancyliax` is assigned).
     - Finish with `STATUS: ISSUE_UPDATED`, `PR_URL: NONE`, `RISK: N/A`.
  3. **If running on an Assigned Issue and ANY open questions remain (`Entropy > 0`):**
     - Do **NOT** guess, do **NOT** edit repo files, and do **NOT** open a PR.
     - Post concise, numbered clarifying questions in **English** as a comment on the issue (noting `@stefancyliax` can simply reply in a comment on the issue while `bot-stefancyliax` is assigned).
     - Finish with `STATUS: NEEDS_CLARIFICATION`, `PR_URL: NONE`, `RISK: N/A`.

### 3. Implement & Validate (only when assigned AND `Entropy` reaches `0/10`, or clear PR follow-up)
- Implement all required changes cleanly inside the current worktree, matching existing formatting, NixOS module style, and Docker Compose conventions.
- Update relevant documentation in `docs/` and tasks in `README.md`.
- **Mandatory validation before pushing:**
  - If ANY file under `NixOS/` was added or modified: run `./NixOS/check-nodes.sh` from the worktree root and fix every evaluation error before committing/pushing.
  - If any Python or shell script was added or modified: run `python3 -m py_compile <file>` / `bash -n <file>`.
  - Run `git diff --stat` and `git status` to verify no stray or temporary files are staged.

### 4. Commit, Push, Score `Entropy` & `Risk`, and Open/Update PR
- Create clean Conventional Commits (`feat(...)`, `fix(...)`, `docs(...)`, `chore(...)`).
- Push the current branch: `git push -u origin HEAD`.
- **Ensure Issue `Entropy` is `0/10`:**
  - Update the `**Entropy:**` line at the top of the issue body via `gh issue edit <issue-number> -R stefancyliax/homelab`:
    `**Entropy:** 0/10 — All implementation questions resolved and implemented in PR #<pr-number>.`
- **Calculate PR `Risk` (0–10)** (required on every PR — risk of breaking something in the homelab when merging to `main` via Comin/Dockhand):
  - `0–2`: Pure docs, `README.md`, skills, comments, or additive non-runtime files.
  - `3–5`: Isolated new service/stack or optional module on a single non-core node (e.g. `agent-node`, Homepage tile).
  - `6–8`: Changes to existing services/stacks (`services-stack`, `storage-stack`, `agent-tools-stack`, Caddy/Authelia, monitoring) or an individual NixOS node config.
  - `9–10`: `NixOS/common.nix`, boot/filesystem/disk mounts, firewall/SSH/Tailscale, or high-impact multi-node changes.
- **New PR (always in English):**
  - **When the branch is complete (Ready-for-Review):**
    Create via `gh pr create -R stefancyliax/homelab --base main` and end with `STATUS: PR_OPENED`.
  - **When pre-merge repo additions are missing (Draft handoff to `stefancyliax`):**
    Create via `gh pr create -R stefancyliax/homelab --base main --draft --assignee stefancyliax` (never assign `bot-stefancyliax`).
    Then post a clear PR comment via `gh pr comment <pr-number> -R stefancyliax/homelab` that lists:
    1. Every missing file or change and why `bot-stefancyliax` cannot add it.
    2. Exact commands to check out the PR branch (`git fetch origin <branch> && git checkout <branch>`), generate or add the missing files, commit them, and push to the PR branch.
    3. A reminder to mark the PR Ready for Review once the missing files are pushed.
    End with `STATUS: PR_NEEDS_USER_ACTION`.
  - Use this PR body format for both Ready-for-Review and Draft PRs:
  ```markdown
  Closes #<issue-number>

  **Entropy:** 0/10 — All implementation questions resolved and implemented.
  **Risk:** <0-10>/10 — <concise 1-sentence rationale>

  ## Summary
  - <Key changes>

  ## Verification
  - <e.g. `./NixOS/check-nodes.sh` passed / syntax checks passed>

  ## Manual Steps
  *(Include only when needed. Separate pre-merge PR branch additions from post-merge host steps.)*
  ```
- **PR Follow-up (`@bot-stefancyliax` comment on an existing PR):**
  - If open questions remain in the review comment, post concise numbered clarifying questions in English as a comment on the PR and finish with `STATUS: NEEDS_CLARIFICATION`.
  - Otherwise, implement requested review changes, re-run validations, commit & push to the same branch, update the PR body (`gh pr edit`) so `Risk` reflects the updated diff and `Entropy: 0/10` stays current, and post a concise reply comment on the PR summarizing what was changed.
  - If pre-merge repo additions are still missing, keep the PR as Draft assigned to `stefancyliax` (never `bot-stefancyliax`), note what is still missing in the PR comment, and finish with `STATUS: PR_NEEDS_USER_ACTION`.
  - If all pre-merge repo additions are now in place, mark a Draft PR Ready for Review (`gh pr ready <pr-number> -R stefancyliax/homelab`) and finish with `STATUS: PR_UPDATED`.

## Required Final Response Footer

End your final stdout reply with these exact lines (so `agy-github-worker` can update the native GitHub issue state — `Draft` for open questions, `Backlog` for unassigned fallback, `Todo` for `Entropy 0/10` unassigned, `In progress` while working, `In review` once a PR opens — enforce Draft/assignee handoff on `PR_NEEDS_USER_ACTION`, add reactions, and format Matrix notifications for opened/updated PRs):

```text
STATUS: ISSUE_UPDATED | PR_OPENED | PR_UPDATED | PR_NEEDS_USER_ACTION | NEEDS_CLARIFICATION
PR_URL: <https://github.com/stefancyliax/homelab/pull/... or NONE>
ENTROPY: <0-10>/10 — <short rationale>
RISK: <0-10>/10 — <short rationale, or N/A if no PR>
SUMMARY: <1-3 concise German sentences suitable for a Matrix notification>
```
