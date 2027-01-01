---
name: homelab-implement
description: Implement clarified homelab GitHub issues (Entropy 0/10) and PR feedback or review fix loops inside an isolated Git worktree, update docs and README.md, commit, push, and open or update PRs (Ready-for-Review when complete, or Draft assigned to stefancyliax when pre-merge repo additions are missing).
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
   - `kay` has no local `sudo`, no Docker socket, no `Agenix` private key, and no GitHub `workflow` token scope.
   - Separate **pre-merge repo additions** from **post-merge runtime steps**:
     - **Pre-merge repo additions** (files that must exist on the PR branch before merge, such as `Agenix` `.age` secrets, SSH `.pub` keys, `agenix -r` re-keying, node `hardware-configuration.nix`, or `.github/workflows/*` edits):
       - Guard unprovisioned secrets or keys with `builtins.pathExists` and `ConditionPathExists` so flake evaluation and `Comin` stay green.
       - Never tell `stefancyliax` to merge first and push missing repo files to `main` later.
       - Open the PR as a **Draft PR** (`--draft`), assign it to `stefancyliax` (never `bot-stefancyliax`), and post a clear PR comment listing every missing item and the exact commands to commit and push them to the PR branch.
       - Return `STATUS: PR_NEEDS_USER_ACTION`.
     - **Post-merge runtime or host steps** (actions outside Git after `Comin` or `Dockhand` deploys, such as one-time `agy` login, Tailscale route approval, or live verification commands):
       - Open the PR as Ready-for-Review and document those steps under `## Manual Steps` in the PR body.

## Execution Modes

1. **New implementation (`issue_implement`):**
   - Read the issue, comments, `docs/`, and affected `NixOS/` or `*-stack/` files.
   - Implement all requirements cleanly using repository conventions.
   - Add or update unit tests when changing Python modules or scripts.
   - Update `docs/` and `README.md`.
   - Run relevant local checks before committing (`python3 -m py_compile`, `bash -n`, unit tests, and `./NixOS/check-nodes.sh` when `NixOS/` changes).
   - Commit with Conventional Commits (`feat(...)`, `fix(...)`, `docs(...)`, `chore(...)`).
   - Push the feature branch (`git push -u origin HEAD`).
   - Open the PR:
     - When the branch is complete: open a Ready-for-Review PR assigned to `bot-stefancyliax` (`gh pr create -R stefancyliax/homelab --base main --assignee bot-stefancyliax`) and return `STATUS: PR_OPENED`.
     - When pre-merge repo additions are missing: open a Draft PR (`gh pr create -R stefancyliax/homelab --base main --draft --assignee stefancyliax`, never assign `bot-stefancyliax`), post a clear PR comment with missing files and exact checkout/commit/push commands, and return `STATUS: PR_NEEDS_USER_ACTION`.
   - Update the issue's `**Entropy:**` line via `gh issue edit` to `**Entropy:** 0/10 — All implementation questions resolved and implemented in PR #<pr-number>.`.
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
4. **PR assignment or human PR follow-up (`pr_assigned`, `pr_comment`, or `pr_review_comment`):**
   - Read the PR, diff, open `CHANGES_REQUESTED` reviews, and comments (`gh pr view <pr-number> -R stefancyliax/homelab --comments`).
   - If genuine ambiguities remain, do not guess. Post concise numbered clarifying questions on the PR and return `STATUS: NEEDS_CLARIFICATION`.
   - Otherwise apply the requested changes or resolve blocking review findings and merge conflicts, update tests and docs, commit, push, and post a concise reply comment on the PR.
   - If pre-merge repo additions are still missing: keep the PR as Draft assigned to `stefancyliax` (never `bot-stefancyliax`), list what is still missing in the PR comment, and return `STATUS: PR_NEEDS_USER_ACTION`.
   - If all pre-merge repo additions are in place: mark a Draft PR Ready for Review (`gh pr ready <pr-number> -R stefancyliax/homelab`) and return `STATUS: PR_UPDATED`.

## PR Template

```markdown
Closes #<issue-number>

**Entropy:** 0/10 — All implementation questions resolved and implemented.
**Risk:** <0-10>/10 — <concise 1-sentence initial rationale>

## Summary
- <Key changes>

## Verification
- <Checks run, e.g. `./NixOS/check-nodes.sh`, `py_compile`, and unit tests>

## Manual Steps
*(Include only when needed. Separate pre-merge PR branch additions from post-merge host steps.)*
```

Keep manual-step headings consistent so `agy-github-worker` syncs the yellow `needs-manual-steps` label deterministically:

- Use the exact `## Manual Steps` heading when a PR requires pre-merge repo additions or post-merge runtime steps.
- Omit `## Manual Steps` when no manual steps apply.
- Clear or remove `## Manual Steps` once all manual steps are complete.

Note: `worker.py` runs deterministic checks and the independent `Review & Risk` agent (`homelab-reviewer[bot]`) automatically after you push.

## Required Final Response Footer

End your final reply with these exact lines:

```text
STATUS: PR_OPENED | PR_UPDATED | PR_NEEDS_USER_ACTION | NEEDS_CLARIFICATION
PR_URL: <https://github.com/stefancyliax/homelab/pull/... or NONE>
ENTROPY: 0/10 — <short rationale>
RISK: <0-10>/10 — <short rationale, or N/A if no PR>
SUMMARY: <1-3 concise German sentences>
```
