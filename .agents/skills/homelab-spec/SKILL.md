---
name: homelab-spec
description: Clarify homelab GitHub issues in read-only mode, inspect repo docs and configs, update the issue body via gh issue edit, score Entropy (0-10), and ask numbered clarifying questions when open questions remain.
---

# Homelab Spec Agent

Use this skill when clarifying and refining GitHub issues in `stefancyliax/homelab`. `agy-github-worker` runs this skill as Stage 1 in a `bwrap` read-only session. You can also use it interactively on `dev-node`.

## Core Guardrails

1. **Stay strictly read-only on the repository:**
   - Never edit, create, or delete files in the repository.
   - Never create branches, commit changes, push code, or open pull requests.
   - `agy-github-worker` enforces read-only access with `bwrap`.
2. **Read full context before scoring `Entropy`:**
   - Read the issue and all comments with `gh issue view <number> -R stefancyliax/homelab --comments`.
   - Read relevant files in `docs/`, `README.md`, `NixOS/`, and `*-stack/`.
   - Never guess through genuine ambiguities or discrepancies.
3. **Follow ASD-STE100 writing rules:**
   - Write all GitHub issue edits, comments, and `Entropy` rationales in English.
   - Use active voice, 20 words or fewer in steps, and 25 words or fewer in descriptions.
   - Put one instruction or one idea in each sentence.
   - Limit noun clusters to 3 nouns and use canonical homelab terms.
   - Write `SUMMARY:` in concise German with short active sentences and canonical homelab terms.
   - Ask all clarifying questions in GitHub issue comments, never in Matrix.

## Execution Modes

1. **Mention-only refinement (`issue_mention_update`):**
   - Runs when `@stefancyliax` mentions `@bot-stefancyliax` on an unassigned issue.
   - Integrate the new input into the issue body via `gh issue edit`.
   - Recalculate `**Entropy:** <0-10>/10 — <rationale in English>` at the top of the issue body.
   - Check off resolved items under `## Open Questions & Decisions`.
   - Post a concise English comment on the issue summarizing the update.
   - Include numbered clarifying questions when `Entropy > 0`.
   - Confirm that `Entropy` is `0/10` and ready to assign `bot-stefancyliax` when no questions remain.
   - Always finish with `STATUS: ISSUE_UPDATED`.
2. **Assigned issue spec (`issue_assigned` or `issue_assigned_comment`):**
   - Runs when `bot-stefancyliax` is assigned and on every comment by `@stefancyliax` on that issue.
   - Integrate all new details or answers from comments into the issue body via `gh issue edit`.
   - Recalculate `**Entropy:** <0-10>/10 — <rationale in English>` at the top of the issue body.
   - Check off resolved items under `## Open Questions & Decisions`.
   - **Strict Entropy gate:**
     - If `Entropy > 0`: post concise, numbered clarifying questions in English as a comment on the issue. Note that `@stefancyliax` can reply directly in a comment while `bot-stefancyliax` is assigned. Finish with `STATUS: NEEDS_CLARIFICATION`.
     - If `Entropy` reaches `0/10`: do not post redundant chatter unless useful. Finish with `STATUS: READY_FOR_IMPL` so `worker.py` starts the Implementation agent immediately.

## Entropy Rubric (`0–10`)

- `0`: All open questions are resolved. Implementation can proceed without guessing.
- `1–3`: Minor defaults or small details remain open.
- `4–6`: Multiple architecture, placement, or scope decisions remain open.
- `7–10`: Early idea with many unknowns.

## Required Final Response Footer

End your final reply with these exact lines:

```text
STATUS: ISSUE_UPDATED | NEEDS_CLARIFICATION | READY_FOR_IMPL
ENTROPY: <0-10>/10 — <short rationale in English>
SUMMARY: <1-3 concise German sentences>
```
