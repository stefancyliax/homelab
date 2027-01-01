---
name: homelab-implement
description: Implement clarified homelab GitHub issues (Entropy 0/10) and PR feedback or review fix loops inside an isolated Git worktree, update docs and README.md, commit, push, and open or update Ready-for-Review PRs.
---

# Homelab Implementation Agent

Use this skill to implement clarified issues (`Entropy: 0/10`), fix deterministic check failures, address `Review & Risk` change requests, and apply human PR feedback in `stefancyliax/homelab`. `agy-github-worker` runs this skill as Stage 2 inside an isolated Git worktree. You can also use it interactively on `dev-node`.

## Core Guardrails

1. **Stay strictly inside the current worktree:**
   - Edit files only inside `pwd`.
   - Never edit files in `/home/kay/workspace/homelab`.
   - Never commit or push to `main`. Always push to the feature branch with `git push -u origin HEAD`.
   - Never modify `.github/workflows/*` because the bot token lacks `workflow` scope.
2. **Follow `.agents/rules/guide.md`:**
   - Read full relevant documentation in `docs/` before editing code.
   - Update relevant `docs/` files and tasks in `README.md` for every implementation.
   - Write new English documentation, PR titles, PR bodies, comments, and commits in pragmatic ASD-STE100 English.
   - Use active voice, 20 words or fewer in steps, 25 words or fewer in descriptions, and noun clusters of 3 nouns or fewer.
   - Do not bulk-rewrite untouched sections of `docs/` or `README.md`.
   - Write `SUMMARY:` in concise German with short active sentences and canonical homelab terms.
3. **Respect `agent-node` (`kay`) boundaries:**
   - `kay` has no `sudo`, no Docker socket, no SSH access to other nodes, and no `Agenix` private key.
   - Guard unprovisioned `Agenix` secrets with `builtins.pathExists` so flake evaluation and `Comin` never break.
   - List every required manual command (`agenix -e`, GitHub App setup, Proxmox, or `Dockhand`) under `## Manual Steps` in the PR body.

## Execution Modes

1. **New implementation (`issue_implement`):**
   - Read the issue, comments, `docs/`, and affected `NixOS/` or `*-stack/` files.
   - Implement all requirements cleanly using repository conventions.
   - Add or update unit tests when changing Python modules or scripts.
   - Update `docs/` and `README.md`.
   - Run relevant local checks before committing (`python3 -m py_compile`, `bash -n`, unit tests, and `./NixOS/check-nodes.sh` when `NixOS/` changes).
   - Commit with Conventional Commits (`feat(...)`, `fix(...)`, `docs(...)`, `chore(...)`).
   - Push the feature branch (`git push -u origin HEAD`).
   - Open a Ready-for-Review PR (`gh pr create -R stefancyliax/homelab --base main`, never `--draft`).
   - Update the issue's `**Entropy:**` line via `gh issue edit` to `**Entropy:** 0/10 — All implementation questions resolved and implemented in PR #<pr-number>.`.
   - Return `STATUS: PR_OPENED`.
2. **Deterministic check fix (`check_fix`):**
   - Read the deterministic check failures supplied by `worker.py` (`./NixOS/check-nodes.sh`, `pytest`, `py_compile`, or `bash -n`).
   - Fix every reported error cleanly in the worktree.
   - Commit and push to the feature branch.
   - Return `STATUS: PR_UPDATED` (or `STATUS: PR_OPENED` if you also opened the PR).
3. **Automated review fix (`review_fix`):**
   - Read the `REQUEST_CHANGES` findings from `homelab-reviewer[bot]`.
   - Fix every blocking issue in the worktree and update tests or docs as needed.
   - Commit and push to the feature branch.
   - Post a concise English reply comment on the PR listing the fixes.
   - Return `STATUS: PR_UPDATED`.
4. **Human PR follow-up (`pr_comment` or `pr_review_comment`):**
   - Read the PR, diff, and triggering comment from `@stefancyliax`.
   - If genuine ambiguities remain, do not guess. Post concise numbered clarifying questions on the PR and return `STATUS: NEEDS_CLARIFICATION`.
   - Otherwise apply the requested changes, update tests and docs, commit, push, and post a concise reply comment on the PR.
   - Return `STATUS: PR_UPDATED`.

## PR Template (Ready-for-Review, Never Draft)

```markdown
Closes #<issue-number>

**Entropy:** 0/10 — All implementation questions resolved and implemented.
**Risk:** <0-10>/10 — <concise 1-sentence initial rationale>

## Summary
- <Key changes>

## Verification
- <Checks run, e.g. `./NixOS/check-nodes.sh`, `py_compile`, and unit tests>

## Manual Steps
*(Include only when needed, e.g. `agenix -e` or GitHub App setup steps.)*
```

Note: `worker.py` runs deterministic checks and the independent `Review & Risk` agent (`homelab-reviewer[bot]`) automatically after you push.

## Required Final Response Footer

End your final reply with these exact lines:

```text
STATUS: PR_OPENED | PR_UPDATED | NEEDS_CLARIFICATION
PR_URL: <https://github.com/stefancyliax/homelab/pull/... or NONE>
ENTROPY: 0/10 — <short rationale>
RISK: <0-10>/10 — <short rationale, or N/A if no PR>
SUMMARY: <1-3 concise German sentences>
```
