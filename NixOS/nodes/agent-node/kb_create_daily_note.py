#!/usr/bin/env python3
"""Create today's daily note in the Knowledgebase vault.

Runs daily at 00:01 Europe/Berlin via kb-create-daily-note.service on agent-node.
Writes the minimal header from AGENTS.md Section 3G using exclusive creation
(O_CREAT | O_EXCL) in a single write so existing notes stay untouched and
obsidian-sync never sees temporary files.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date, timedelta
from pathlib import Path

DEFAULT_VAULT = Path("/home/kay/knowledgebase")
DAILY_NOTES_SUBDIR = "50 Daily Notes"


def render_daily_note(target_date: date) -> str:
    """Render the minimal daily note header from AGENTS.md Section 3G."""
    prev_str = (target_date - timedelta(days=1)).isoformat()
    date_str = target_date.isoformat()
    next_str = (target_date + timedelta(days=1)).isoformat()
    return (
        "---\n"
        "type: daily\n"
        f"date: {date_str}\n"
        "tags:\n"
        "  - daily-note\n"
        "---\n"
        f"# [[{prev_str}|<< prev]] | {date_str} | [[{next_str}|next >>]]\n"
        "\n"
    )


def validate_vault(vault: Path) -> Path:
    """Verify that AGENTS.md and `50 Daily Notes/` exist inside the vault."""
    agents_md = vault / "AGENTS.md"
    if not agents_md.is_file():
        raise FileNotFoundError(
            f"Vault check failed: {agents_md} is missing; aborting daily note creation."
        )

    daily_notes_dir = vault / DAILY_NOTES_SUBDIR
    if not daily_notes_dir.is_dir():
        raise FileNotFoundError(
            f"Vault check failed: {daily_notes_dir} is missing; aborting daily note creation."
        )

    return daily_notes_dir


def create_daily_note(vault: Path, target_date: date) -> tuple[Path, bool]:
    """Create `50 Daily Notes/YYYY-MM-DD.md` exclusively if it does not exist.

    Returns `(note_path, created)`. Returns `(note_path, False)` without modifying
    the file when the target path already exists.
    """
    daily_notes_dir = validate_vault(vault)
    note_path = daily_notes_dir / f"{target_date.isoformat()}.md"
    payload = render_daily_note(target_date).encode("utf-8")

    try:
        fd = os.open(note_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError:
        return note_path, False

    try:
        view = memoryview(payload)
        total_written = 0
        while total_written < len(view):
            written = os.write(fd, view[total_written:])
            if written <= 0:
                raise OSError(f"Short write while creating {note_path}")
            total_written += written
    except BaseException:
        os.close(fd)
        try:
            note_path.unlink()
        except OSError:
            pass
        raise
    else:
        os.close(fd)

    return note_path, True


def _parse_iso_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"Invalid date {value!r}; expected YYYY-MM-DD."
        ) from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Create today's minimal daily note in the Knowledgebase vault."
    )
    parser.add_argument(
        "--vault",
        type=Path,
        default=DEFAULT_VAULT,
        help="Path to the Knowledgebase vault root.",
    )
    parser.add_argument(
        "--date",
        type=_parse_iso_date,
        default=None,
        help="Target date in YYYY-MM-DD format (defaults to local today).",
    )
    args = parser.parse_args(argv)

    target_date = args.date if args.date is not None else date.today()

    try:
        note_path, created = create_daily_note(args.vault, target_date)
    except (FileNotFoundError, OSError) as exc:
        print(f"[kb-create-daily-note] ERROR: {exc}", file=sys.stderr)
        return 1

    if created:
        print(f"[kb-create-daily-note] Created daily note: {note_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
