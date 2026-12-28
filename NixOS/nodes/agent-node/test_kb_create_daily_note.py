"""Unit tests for kb_create_daily_note.py."""

from __future__ import annotations

import contextlib
import io
import os
import sys
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

AGENT_NODE_DIR = Path(__file__).resolve().parent
if str(AGENT_NODE_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_NODE_DIR))

import kb_create_daily_note  # noqa: E402


class RenderDailyNoteTests(unittest.TestCase):
    def test_renders_exact_minimal_header(self) -> None:
        expected = (
            "---\n"
            "type: daily\n"
            "date: 2026-12-28\n"
            "tags:\n"
            "  - daily-note\n"
            "---\n"
            "# [[2026-12-27|<< prev]] | 2026-12-28 | [[2026-12-29|next >>]]\n"
            "\n"
        )
        self.assertEqual(
            kb_create_daily_note.render_daily_note(date(2026, 12, 28)), expected
        )

    def test_handles_year_month_and_leap_year_boundaries(self) -> None:
        cases = [
            (date(2026, 1, 1), "2025-12-31", "2026-01-01", "2026-01-02"),
            (date(2026, 12, 31), "2026-12-30", "2026-12-31", "2027-01-01"),
            (date(2024, 2, 29), "2024-02-28", "2024-02-29", "2024-03-01"),
            (date(2024, 3, 1), "2024-02-29", "2024-03-01", "2024-03-02"),
            (date(2026, 3, 1), "2026-02-28", "2026-03-01", "2026-03-02"),
        ]
        for target, prev_str, date_str, next_str in cases:
            rendered = kb_create_daily_note.render_daily_note(target)
            self.assertIn(f"date: {date_str}\n", rendered)
            self.assertIn(
                f"# [[{prev_str}|<< prev]] | {date_str} | [[{next_str}|next >>]]\n\n",
                rendered,
            )


class CreateDailyNoteTests(unittest.TestCase):
    def _make_vault(self, root: Path) -> Path:
        vault = root / "knowledgebase"
        (vault / "50 Daily Notes").mkdir(parents=True)
        (vault / "AGENTS.md").write_text("# AGENTS\n", encoding="utf-8")
        return vault

    def test_creates_new_daily_note_exclusively_without_temp_files(self) -> None:
        with TemporaryDirectory() as tmp:
            vault = self._make_vault(Path(tmp))
            stdout = io.StringIO()
            stderr = io.StringIO()

            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                rc = kb_create_daily_note.main(
                    ["--vault", str(vault), "--date", "2026-12-28"]
                )

            self.assertEqual(rc, 0)
            self.assertEqual(stderr.getvalue(), "")
            self.assertIn("2026-12-28.md", stdout.getvalue())

            daily_dir = vault / "50 Daily Notes"
            self.assertEqual([p.name for p in daily_dir.iterdir()], ["2026-12-28.md"])
            content = (daily_dir / "2026-12-28.md").read_text(encoding="utf-8")
            self.assertEqual(
                content, kb_create_daily_note.render_daily_note(date(2026, 12, 28))
            )

    def test_skips_silently_when_daily_note_already_exists(self) -> None:
        with TemporaryDirectory() as tmp:
            vault = self._make_vault(Path(tmp))
            note = vault / "50 Daily Notes" / "2026-12-28.md"
            existing = "---\ntype: daily\ndate: 2026-12-28\n---\nExisting content\n"
            note.write_text(existing, encoding="utf-8")
            os.utime(note, (1_700_000_000, 1_700_000_000))

            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                rc = kb_create_daily_note.main(
                    ["--vault", str(vault), "--date", "2026-12-28"]
                )

            self.assertEqual(rc, 0)
            self.assertEqual(stdout.getvalue(), "")
            self.assertEqual(stderr.getvalue(), "")
            self.assertEqual(note.read_text(encoding="utf-8"), existing)
            self.assertEqual(int(note.stat().st_mtime), 1_700_000_000)

    def test_does_not_follow_dangling_symlink(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = self._make_vault(root)
            outside = root / "outside.md"
            note = vault / "50 Daily Notes" / "2026-12-28.md"
            note.symlink_to(outside)

            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                rc = kb_create_daily_note.main(
                    ["--vault", str(vault), "--date", "2026-12-28"]
                )

            self.assertEqual(rc, 0)
            self.assertFalse(outside.exists())
            self.assertEqual(stdout.getvalue(), "")
            self.assertEqual(stderr.getvalue(), "")

    def test_fails_when_agents_md_is_missing(self) -> None:
        with TemporaryDirectory() as tmp:
            vault = Path(tmp) / "knowledgebase"
            (vault / "50 Daily Notes").mkdir(parents=True)

            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                rc = kb_create_daily_note.main(
                    ["--vault", str(vault), "--date", "2026-12-28"]
                )

            self.assertEqual(rc, 1)
            self.assertIn("AGENTS.md", stderr.getvalue())
            self.assertEqual(list((vault / "50 Daily Notes").iterdir()), [])

    def test_fails_when_daily_notes_dir_is_missing(self) -> None:
        with TemporaryDirectory() as tmp:
            vault = Path(tmp) / "knowledgebase"
            vault.mkdir()
            (vault / "AGENTS.md").write_text("# AGENTS\n", encoding="utf-8")

            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                rc = kb_create_daily_note.main(
                    ["--vault", str(vault), "--date", "2026-12-28"]
                )

            self.assertEqual(rc, 1)
            self.assertIn("50 Daily Notes", stderr.getvalue())
            self.assertFalse((vault / "50 Daily Notes").exists())

    def test_defaults_to_local_today(self) -> None:
        with TemporaryDirectory() as tmp:
            vault = self._make_vault(Path(tmp))

            class FixedDate(date):
                @classmethod
                def today(cls) -> date:
                    return cls(2026, 12, 28)

            with mock.patch.object(kb_create_daily_note, "date", FixedDate):
                rc = kb_create_daily_note.main(["--vault", str(vault)])

            self.assertEqual(rc, 0)
            self.assertTrue((vault / "50 Daily Notes" / "2026-12-28.md").is_file())

    def test_rejects_invalid_date_argument(self) -> None:
        with TemporaryDirectory() as tmp:
            vault = self._make_vault(Path(tmp))
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                with self.assertRaises(SystemExit) as ctx:
                    kb_create_daily_note.main(
                        ["--vault", str(vault), "--date", "28-12-2026"]
                    )
            self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
