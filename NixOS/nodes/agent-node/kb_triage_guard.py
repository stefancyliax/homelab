#!/usr/bin/env python3
"""Deterministic post-triage guard for kb-triage-daily-notes.

Snapshots existing Markdown files in the Knowledgebase `00 Inbox/` directory before
running the triage agent command, then inspects any newly created `.md` files once
the command finishes. If the agent prematurely wrote `enriched: true` (in any YAML
casing or quoting) in a new note's leading YAML frontmatter, the guard rewrites it
to `enriched: false` and logs a warning to stderr so `kb-enrich-my-inbox` (03:00)
never silently skips newly triaged notes.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

_ENRICHED_TRUE_RE = re.compile(
    r"^([ \t]*enriched[ \t]*:[ \t]*)(?:true|\"true\"|'true')([ \t]*(?:#.*)?)$",
    re.IGNORECASE,
)


def snapshot_inbox_markdown(inbox_dir: Path) -> set[Path]:
    """Return relative paths of all Markdown files currently under `inbox_dir`."""
    if not inbox_dir.is_dir():
        return set()
    return {
        path.relative_to(inbox_dir)
        for path in inbox_dir.rglob("*.md")
        if path.is_file()
    }


def reset_enriched_true_in_frontmatter(content: str) -> tuple[str, bool]:
    """Rewrite `enriched: true` -> `enriched: false` in leading YAML frontmatter only.

    Returns `(updated_content, changed)`. Leaves files without valid leading YAML
    frontmatter, files with `enriched: false`, files without an `enriched` key, and
    any occurrences of `enriched: true` in the Markdown body completely untouched.
    """
    bom = "\ufeff" if content.startswith("\ufeff") else ""
    text = content[len(bom) :]

    lines = text.splitlines(keepends=True)
    if not lines:
        return content, False

    first_stripped = lines[0].rstrip("\r\n")
    if first_stripped != "---" and not re.match(r"^---[ \t]+$", first_stripped):
        return content, False

    closing_idx: int | None = None
    for idx in range(1, len(lines)):
        stripped = lines[idx].rstrip("\r\n")
        if re.match(r"^(?:---|\.\.\.)[ \t]*$", stripped):
            closing_idx = idx
            break

    if closing_idx is None:
        return content, False

    changed = False
    for idx in range(1, closing_idx):
        line = lines[idx]
        line_no_eol = line.rstrip("\r\n")
        eol = line[len(line_no_eol) :]
        match = _ENRICHED_TRUE_RE.match(line_no_eol)
        if match:
            lines[idx] = f"{match.group(1)}false{match.group(2)}{eol}"
            changed = True

    if not changed:
        return content, False

    return bom + "".join(lines), True


def enforce_guard(inbox_dir: Path, pre_existing: set[Path]) -> tuple[list[Path], list[Path]]:
    """Inspect newly created `.md` files in `inbox_dir` and reset premature `enriched: true`.

    Returns `(new_files, reset_files)` as sorted lists of relative paths.
    """
    post_existing = snapshot_inbox_markdown(inbox_dir)
    new_files = sorted(post_existing - pre_existing)
    reset_files: list[Path] = []

    for rel_path in new_files:
        full_path = inbox_dir / rel_path
        content = full_path.read_text(encoding="utf-8")
        updated, changed = reset_enriched_true_in_frontmatter(content)
        if changed:
            full_path.write_text(updated, encoding="utf-8")
            reset_files.append(rel_path)
            print(
                f"[kb-triage-guard] WARN: reset premature enriched: true -> false "
                f"in newly created inbox note: {rel_path}",
                file=sys.stderr,
            )

    if new_files:
        print(
            f"[kb-triage-guard] Checked {len(new_files)} newly created inbox note(s); "
            f"reset enriched: true in {len(reset_files)} file(s).",
            file=sys.stderr,
        )

    return new_files, reset_files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Wrap kb-triage-daily-notes and reset premature enriched: true on new 00 Inbox/ notes."
    )
    parser.add_argument(
        "--inbox-dir",
        type=Path,
        required=True,
        help="Path to the vault's `00 Inbox` directory.",
    )
    parser.add_argument(
        "command",
        nargs=argparse.REMAINDER,
        help="Command to execute (pass after `--`).",
    )
    args = parser.parse_args(argv)

    cmd = list(args.command)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        parser.error("missing wrapped command after `--`")

    pre_existing = snapshot_inbox_markdown(args.inbox_dir)

    cmd_rc = 0
    guard_error = False
    try:
        result = subprocess.run(cmd, check=False)
        cmd_rc = result.returncode
    finally:
        try:
            enforce_guard(args.inbox_dir, pre_existing)
        except Exception as exc:  # noqa: BLE001
            guard_error = True
            print(f"[kb-triage-guard] ERROR: post-triage guard failed: {exc}", file=sys.stderr)

    if cmd_rc != 0:
        return cmd_rc
    return 1 if guard_error else 0


if __name__ == "__main__":
    raise SystemExit(main())
