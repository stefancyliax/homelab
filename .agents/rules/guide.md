---
trigger: always_on
description: "Guidelines on how the project documentation should be structured, updated, and extended."
---

# Guide for AI agent

- Always read the full documentation in docs/ for context.

## Implementations

- Always update documentation when doing an implementation.
- Delete a task from `README.md` when it is complete. Git keeps the history.
- If the reason for a decision is important, add one row to "Decisions" in `docs/architecture.md`.
- In case of any discrepancies, ask the user for resolution.

## Documentation style

Write `README.md` and `docs/` in Simplified Technical English (ASD-STE100):

- Use a maximum of 20 words in a procedure sentence and 25 words in a description sentence.
- Put one instruction in each step. Start the step with the verb.
- Use the active voice and simple tenses. Do not use contractions.
- Use one term for each thing.
- Put a caution before the step that it applies to.

Keep the documents short:

- Describe the present state. Do not write history, completed migrations or removed services.
- Write each fact in one document only. Link to it from other documents.
- Do not repeat values that are easy to find in the configuration files.
- Use a table cell for one or two sentences. Put longer text in a section.
