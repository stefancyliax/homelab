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
3. **Always maintain the `Entropy` metric (0–10):**
   - `Entropy` measures how many open questions / ambiguities remain before implementation can start without further questions:
     - `0`: Vollständig geklärt — Umsetzung kann ohne Rückfragen starten.
     - `1–3`: Weitgehend klar — nur kleinere Details oder Defaults offen.
     - `4–6`: Mehrere Architektur-, Platzierungs- oder Scope-Entscheidungen offen.
     - `7–10`: Frühe Idee mit vielen offenen Fragen und Unbekannten.
   - Place the score at the very top of the issue body:
     `**Entropy:** <0-10>/10 — <kurze 1-Satz-Begründung>`
   - **Recalculate and update `Entropy` on EVERY update of the ticket** (e.g. whenever a Matrix follow-up answers questions or adds new scope).
4. **Create directly (Option A), refine on follow-ups:**
   - **New Matrix thread:** If the idea is concrete enough to capture, immediately create the GitHub issue with `gh issue create -R stefancyliax/homelab`. Only ask 1–2 brief clarifying questions first if the message is too vague to identify what the idea is about.
   - If the `idea` label exists in the repo, attach it; never fail just because a label does not exist yet.
   - **Follow-up messages in the same Matrix thread:** NEVER create a duplicate issue. Update the existing issue body via `gh issue edit <nr> -R stefancyliax/homelab` (integrating the new details and recalculating `Entropy`), and optionally add a brief `gh issue comment` noting what changed.
   - If the incoming message duplicates an existing open issue, say so clearly and ask whether to update/comment on the existing issue instead.
   - If the incoming message is a pure factual question about the homelab (not an idea/task), answer it directly from `docs/` and configs without creating an issue.

## GitHub Issue Template (German)

```markdown
**Entropy:** <0-10>/10 — <kurze 1-Satz-Begründung>

## Idee / Ziel
<Klare Zusammenfassung der Idee und des gewünschten Nutzens.>

## Homelab-Kontext
- **Betroffene Nodes / Stacks:** <z. B. `agent-tools-node` (`vault`), `infra-stack` (`phil`), ...>
- **Relevante Dateien & Doku:** <exakte Pfade wie `docs/architecture.md`, `NixOS/modules/...`, `...-stack/docker-compose.yml`>
- **Verwandte Issues / To-Dos:** <z. B. `#12`, `README.md`-Eintrag oder "Keine">

## Architektur-Vorschlag
- **Platzierung & Form:** <`phil` vs. `vault`, Docker Compose vs. nativer NixOS-Service gemäß `docs/architecture.md`>
- **Ingress / SSO / Secrets / Backup:** <Caddy-Route, Authelia, Agenix-Secrets, Monitoring/Backup soweit relevant>

## Offene Fragen & Entscheidungen
- [ ] <Konkrete offene Frage 1>
- [ ] <Konkrete offene Frage 2>

## Grobe Umsetzungsschritte
- [ ] <Schritt 1>
- [ ] <Schritt 2>
- [ ] Dokumentation (`docs/`) und `README.md`-Tasks aktualisieren
```

## Matrix Reply Format

Reply in concise, clean German plain text suitable for Element/Matrix (no `file://` or `conversation://` links):
- Clickable GitHub Issue URL (`https://github.com/stefancyliax/homelab/issues/<nr>`)
- Issue title
- `Entropy: <N>/10` (+ short rationale)
- 2–4 concise bullets with the key homelab context findings and open questions (if any)
- Hint that replying in this Matrix thread updates the issue (and assigning `bot-stefancyliax` or mentioning `@bot-stefancyliax` on GitHub triggers automated PR implementation).
