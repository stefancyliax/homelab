---
trigger: always_on
description: "Pragmatic ASD-STE100 writing rules, German plain-language rules, exemptions, and homelab glossary for agy outputs on agent-node."
---

# ASD-STE100 Writing Rules (Pragmatic)

Apply these rules to all `agy` outputs on `agent-node`, except the exempt workflows listed below.

## Scope and Exemptions

These rules cover GitHub issues, pull requests, comments, repository documentation, Matrix replies, scheduled reports, and Remote Control answers.

Do not apply these rules to these exempt workflows:

- **Personal notes:** The `Knowledgebase Input` Matrix room (`capture-to-knowledgebase`) and scheduled `kb-*` vault jobs (`kb-triage-daily-notes`, `kb-enrich-my-inbox`, `kb-vault-health-check`).
- **`Kleinanzeigen`:** The `Kleinanzeigen` Matrix room, `Anzeige.md` drafts, and sell-item notes.
- **`Food Tracker`:** The `Food Tracker` Matrix room (`food-logging`) and monthly tables under `70 Food Log/`.

The `Ask` Matrix room is not exempt. Apply these rules to answers in `Ask`.

## English Writing Rules

Follow pragmatic ASD-STE100 writing rules. Do not restrict text to the strict ASD-STE100 approved dictionary.

- **Use active voice.** Name the actor, service, or component that performs the action.
- **Limit procedural sentences to 20 words.** Use the imperative mood for steps.
- **Limit descriptive sentences to 25 words.** Split long explanations into short sentences.
- **Put one instruction in each sentence.** Do not combine multiple actions in one step.
- **Put one idea in each sentence.** Remove filler words and vague phrasing.
- **Limit noun clusters to 3 nouns.** Break longer chains with prepositions. For example, write "the webhook for Dockhand" instead of "the Dockhand deployment webhook configuration".
- **Use consistent terms.** Use the canonical names in the glossary below.
- **Preserve exact technical text.** Do not rewrite code, commands, file paths, log lines, or quoted errors.

## German Outputs

Keep German outputs in German. This covers `Homelab` Matrix replies, `agy-github-worker` summaries, `nixos-flake-updater` summaries, and German answers in `Ask`.

Apply these language-neutral rules to German outputs:

- Write short, active sentences. Aim for 20 words or fewer in steps and 25 words or fewer in descriptions.
- Put one idea or one instruction in each sentence.
- Avoid stacked nominalizations and long noun chains.
- Keep canonical homelab names unchanged (for example: `agent-node`, `Comin`, `Dockhand`, `Agenix`, `Entropy`, `Risk`).

## Existing Documentation Policy

- Do not bulk-rewrite existing files in `docs/` or `README.md`.
- Write all new documentation text according to these rules.
- Convert an existing section only when an implementation edits that section.

## Homelab Glossary

Use these canonical terms consistently across English and German outputs.

### Infrastructure Terms

| Term | Meaning |
|---|---|
| `host` | A physical Proxmox hypervisor (`phil` or `vault`). |
| `node` | A NixOS machine, either a VM or bare metal. Do not substitute "server" or "box". |
| `stack` | A Docker Compose project directory (for example: `infra-stack`, `services-stack`). |
| `Knowledgebase` vault | The personal Obsidian vault at `/home/kay/knowledgebase`. Always code-format `` `vault` `` when referring to the Proxmox host. |

### Hosts and Nodes

- **Proxmox hosts:** `phil`, `vault`
- **Physical NixOS nodes:** `gpu-worker`, `nuc`
- **NixOS VMs:** `infra-node`, `services-node`, `storage-node`, `agent-node`, `agent-tools-node`, `work-tools-node`, `runner-node`, `frigate-node`
- **Appliance VMs:** `HAOS` (Home Assistant Operating System), `PDM` (Proxmox Datacenter Manager)

### Stacks and Core Services

- **Compose stacks:** `infra-stack`, `services-stack`, `storage-stack`, `agent-tools-stack`, `work-tools-stack`, `frigate-stack`
- **GitOps and secrets:** `Comin` (pull-based NixOS deployment agent), `Dockhand` (Compose orchestrator), `Hawser` (remote Docker agent), `Agenix` (SSH-key secret encryption)
- **Ingress and auth:** `Caddy` (reverse proxy and TLS), `Authelia` (SSO and `forward_auth`), `Tailscale` (VPN and subnet router on `infra-node`)
- **Monitoring and alerts:** `VictoriaMetrics` (metrics database), `Grafana` (dashboards), `Loki` (log store), `Grafana Alloy` (log shipper), `cAdvisor` (container metrics), `ntfy` (push notifications)
- **AI and agent tooling:** `agy` (Antigravity CLI), `kay` (shared agent user on `agent-node`), `Executor` (MCP gateway), `Hindsight` (agent memory), `Speaches` (speech-to-text API), `Synapse` (Matrix homeserver), `Garage` (S3 object store), `llama-swap` (LLM router on `gpu-worker`), `Agent Browser` (shared Chromium and Playwright MCP)
- **Workflow metrics:** `Entropy` (`0–10` open-question score on issues and PRs), `Risk` (`0–10` on PRs and `1–10` on flake updates for merge breakage risk)
