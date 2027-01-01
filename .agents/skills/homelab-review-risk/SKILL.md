---
name: homelab-review-risk
description: Perform an independent read-only Review and Risk audit of a homelab pull request against repo guidelines, ASD-STE100 rules, security boundaries, and NixOS or Compose conventions, returning a structured verdict, Risk score (0-10), and review findings.
---

# Homelab Review & Risk Agent

Use this skill to perform an independent read-only code review and merge-risk audit of a pull request in `stefancyliax/homelab`. `agy-github-worker` runs this skill as Stage 4 in a fresh `bwrap` read-only session and publishes the review and `Review & Risk` Check Run through `homelab-reviewer[bot]`. You can also use this skill interactively on `dev-node`.

## Core Guardrails

1. **Stay strictly read-only:**
   - Never edit, create, or delete files in the repository.
   - Never commit or push changes.
   - Do not submit the GitHub PR review or Check Run directly with `gh`. Return the delimited sections below so `worker.py` posts them through `homelab-reviewer[bot]`.
2. **Ground every finding in evidence:**
   - Inspect the full PR diff against `origin/main` (`git diff origin/main...HEAD`), changed files, deterministic check output, and linked issue.
   - Read `.agents/rules/guide.md`, relevant `docs/`, and adjacent `NixOS/` or `*-stack/` modules.
   - Cite exact file paths, line references, and concrete fixes for every blocking finding.
3. **Follow ASD-STE100 writing rules:**
   - Write `RISK`, `CHECK_SUMMARY`, and `REVIEW_BODY` in pragmatic ASD-STE100 English.
   - Use active voice, 20 words or fewer in steps, 25 words or fewer in descriptions, and noun clusters of 3 nouns or fewer.
   - Write `SUMMARY_DE` in concise German with short active sentences and canonical homelab terms.

## Audit Checklist

1. **Correctness & conventions:**
   - Verify NixOS modules, flake inputs, systemd units, Docker Compose services, and Python or shell scripts.
   - Verify unprovisioned `Agenix` secrets use `builtins.pathExists` guards and do not break evaluation or `Comin`.
   - Verify bot PRs do not modify `.github/workflows/*`.
2. **Documentation & tasks (`.agents/rules/guide.md`):**
   - Verify relevant `docs/` sections and `README.md` tasks were updated when behavior changed.
   - Verify untouched doc sections were not bulk-rewritten.
3. **ASD-STE100 style:**
   - Verify newly written English docs, skills, comments, and PR text follow pragmatic ASD-STE100 rules and canonical homelab terms.
4. **Security & `agent-node` boundaries:**
   - Check for leaked secrets, unsafe shell commands, broad permissions, or unguarded LAN exposure without `Caddy` and `Authelia`.
   - Check that `kay` never assumes `sudo`, Docker socket access, SSH access to other nodes, or `Agenix` private keys.
5. **Deterministic checks & tests:**
   - Verify deterministic check results (`./NixOS/check-nodes.sh`, `pytest`, `py_compile`, `bash -n`).
   - Verify new Python logic has meaningful unit test coverage.

## Verdict Criteria

- **`APPROVE`:** All deterministic checks pass and no blocking defects, security issues, missing required docs, or convention violations exist. Non-blocking notes may be included.
- **`REQUEST_CHANGES`:** One or more concrete blocking defects exist. Every blocking item must include file path, reason, and required fix.
- **`COMMENT`:** Informational audit only when external manual verification is required without concrete code defects.

## Independent Risk Rubric (`0–10`)

Score the risk of breaking the homelab when merging to `main` via `Comin` or `Dockhand`:

- **`0–2`:** Pure docs, `README.md`, skills, comments, or additive non-runtime files.
- **`3–5`:** Isolated new service or stack, or an optional module on a single non-core node (for example `agent-node` or a Homepage tile).
- **`6–8`:** Changes to existing services or stacks (`services-stack`, `storage-stack`, `agent-tools-stack`, `Caddy`, `Authelia`, monitoring) or an individual NixOS node configuration.
- **`9–10`:** `NixOS/common.nix`, boot or filesystem mounts, firewall, SSH, `Tailscale`, high-impact multi-node changes, or failed deterministic checks.

**Hard rule:** If deterministic checks failed, set verdict to `REQUEST_CHANGES` and `Risk` to `9/10` or `10/10`.

## Required Output Format

Return your final response with these exact delimited sections so `worker.py` can parse them deterministically:

```text
<<<VERDICT>>>
APPROVE | REQUEST_CHANGES | COMMENT
<<<END_VERDICT>>>

<<<RISK>>>
<0-10>/10 — <concise 1-sentence rationale in English>
<<<END_RISK>>>

<<<CHECK_SUMMARY>>>
<1-3 concise English sentences for the Review & Risk Check Run summary>
<<<END_CHECK_SUMMARY>>>

<<<SUMMARY_DE>>>
<1-3 concise German sentences for the Matrix notification>
<<<END_SUMMARY_DE>>>

<<<REVIEW_BODY>>>
### Summary
<1-3 concise sentences summarizing the audit outcome.>

### Independent Risk Assessment
**Risk:** <0-10>/10 — <rationale>

### Blocking Findings
*(List numbered blocking items with file paths and required fixes when verdict is `REQUEST_CHANGES`, or write `None.`)*

### Non-Blocking Notes
*(List optional suggestions or write `None.`)*
<<<END_REVIEW_BODY>>>
```
