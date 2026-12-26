---
trigger: always_on
description: "Guidelines on how the project documentation should be structured, updated, and extended."
---

# Guide for AI agent

- Always read the full documentation in `docs/` for context.

## Implementations

- Always update documentation when doing an implementation.
- Delete a task from `README.md` when it is complete. Git keeps the history.
- If the reason for a decision is important, add one row to "Decisions" in `docs/architecture.md`.
- In case of any discrepancies, ask the user for resolution.

## Writing Style (ASD-STE100)

- Write new English documentation, issues, pull requests, and comments using pragmatic ASD-STE100 rules: active voice, 20 words or fewer for procedural sentences, 25 words or fewer for descriptive sentences, one instruction per sentence, noun clusters of 3 nouns or fewer, and consistent homelab terms.
- Use `NixOS/nodes/agent-node/agy-rules/asd-ste100.md` as the canonical writing rule and homelab glossary.
- Do not bulk-rewrite existing documentation. Convert an existing section only when an implementation edits it.

## Short Documents

- Describe the present state. Do not write history, completed migrations or removed services.
- Write each fact in one document only. Link to it from other documents.
- Do not repeat values that are easy to find in the configuration files.
- Use a table cell for one or two sentences. Put longer text in a section.
