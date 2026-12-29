---
name: homelab-idea-to-issue
description: Capture homelab ideas from Matrix (text, voice, images, links), enrich them with full context from the homelab repository and open GitHub issues, score Entropy (0-10), and create or update a structured GitHub issue in stefancyliax/homelab.
---

# Homelab Idea → GitHub Issue

Use this skill when handling incoming ideas in the `Homelab` Matrix room (`stefancyliax/homelab` checked out at `/home/kay/workspace/homelab`).

## Core Rules

1. **Strictly read-only on the repository checkout:**
   - NEVER edit, create, or delete files in `/home/kay/workspace/homelab`, and NEVER commit or push.
   - Before reading docs, you may refresh the checkout **only** if it is on `main` and completely clean (`[ "$(git rev-parse --abbrev-ref HEAD)" = "main" ] && [ -z "$(git status --porcelain)" ] && git pull --ff-only`). Otherwise read the current checkout without touching git state.
2. **Gather full homelab context first:**
   - Read the relevant documentation in `docs/` (`architecture.md`, `services.md`, `deployment.md`, `monitoring.md`, `proxmox-setup.md`, `backup.md`, `gpu-worker.md`, `home-assistant.md`) and `README.md` (especially open To-Dos and decisions).
   - Inspect relevant files in `NixOS/` and `*-stack/` when the idea touches concrete nodes, services, Caddy routes, Authelia SSO, monitoring, or Agenix secrets.
   - Check existing open GitHub issues (`gh issue list -R stefancyliax/homelab --state open --limit 50 --json number,title,url,labels`) to avoid duplicates and link related tickets.
3. **Write GitHub issues in pragmatic ASD-STE100 English and Matrix replies in plain German:**
   - Write all GitHub issue titles, bodies, comments, and `Entropy` rationales in English, even when the Matrix message is in German.
   - Follow the pragmatic ASD-STE100 rules: active voice, 20 words or fewer for steps, 25 words or fewer for descriptions, one instruction per sentence, noun clusters of 3 nouns or fewer, and consistent homelab glossary terms.
   - Keep Matrix replies in concise German. Apply the language-neutral rules: short active sentences, one idea per sentence, and consistent homelab terms. Format replies cleanly with simple Markdown (prefer short bullet lists over wide tables for mobile readability).
4. **Always maintain the `Entropy` metric (0–10):**
   - `Entropy` measures how many open questions / ambiguities remain before implementation can start without further questions:
     - `0`: Everything clarified — implementation can proceed without further questions.
     - `1–3`: Mostly clear — only minor details or defaults to confirm.
     - `4–6`: Several architecture, placement, or scope decisions still open.
     - `7–10`: Early idea with many open questions and unknowns.
   - Place the score at the very top of the issue body:
     `**Entropy:** <0-10>/10 — <concise 1-sentence rationale in English>`
   - **Recalculate and update `Entropy` on EVERY update of the ticket** (e.g. whenever a Matrix follow-up answers questions or adds new scope).
5. **Create directly (Option A), refine on follow-ups, and set native GitHub issue states:**
   - **New Matrix thread:** If the idea is concrete enough to capture, immediately create the GitHub issue with `gh issue create -R stefancyliax/homelab`. Only ask 1–2 brief clarifying questions first if the message is too vague to identify what the idea is about.
   - Attach one or more category labels (`feature`, `security`, `improvement`) when they exist in the repo. Add the `idea` label only when the issue is an exploratory or early-stage idea. Never fail just because a label does not exist yet.
   - Set the native GitHub issue state via `gh api --method PATCH /repos/stefancyliax/homelab/issues/<nr> -f status="<Draft|Todo>"`:
     - Set `Draft` when open questions remain (`Entropy > 0`).
     - Set `Todo` when all questions are resolved (`Entropy` is `0/10`).
   - **Follow-up messages in the same Matrix thread:** NEVER create a duplicate issue. Update the existing issue body via `gh issue edit <nr> -R stefancyliax/homelab` (integrating the new details and recalculating `Entropy`), update the native issue state (`Draft` if `Entropy > 0`, `Todo` if `0/10`), and optionally add a brief `gh issue comment` noting what changed.
   - If the incoming message duplicates an existing open issue, say so clearly and ask whether to update/comment on the existing issue instead.
   - If the incoming message is a pure factual question about the homelab (not an idea/task), answer it directly from `docs/` and configs without creating an issue.

## GitHub Issue Template (Always English)

```markdown
**Entropy:** <0-10>/10 — <concise 1-sentence rationale>

## Idea / Goal
<Clear summary of the idea and desired outcome.>

## Homelab Context
- **Affected Nodes / Stacks:** <e.g. `agent-tools-node` (`vault`), `infra-stack` (`phil`), ...>
- **Relevant Files & Docs:** <exact paths like `docs/architecture.md`, `NixOS/modules/...`, `...-stack/docker-compose.yml`>
- **Related Issues / To-Dos:** <e.g. `#12`, `README.md` item, or "None">

## Architecture Proposal
- **Placement & Form:** <`phil` vs. `vault`, Docker Compose vs. native NixOS service per `docs/architecture.md`>
- **Ingress / SSO / Secrets / Backup:** <Caddy route, Authelia, Agenix secrets, monitoring/backup as relevant>

## Open Questions & Decisions
- [ ] <Concrete open question 1>
- [ ] <Concrete open question 2>

## Rough Implementation Steps
- [ ] <Step 1>
- [ ] <Step 2>
- [ ] Update documentation (`docs/`) and `README.md` tasks
```

## Matrix Reply Format

Reply in concise German formatted cleanly with simple Markdown suitable for Element/Matrix (prefer short bullet lists over wide tables for mobile readability; no `file://` or `conversation://` links):
- Clickable GitHub Issue URL (`https://github.com/stefancyliax/homelab/issues/<nr>`)
- Issue title
- `Entropy: <N>/10` (+ short rationale)
- 2–4 concise bullets with the key homelab context findings and open questions (if any)
- Hint that replying in this Matrix thread or mentioning `@bot-stefancyliax` on GitHub updates the issue (including `Entropy`), while assigning `bot-stefancyliax` on GitHub clarifies any remaining open questions via ticket comments and automatically implements a PR once `Entropy` reaches `0/10`.
