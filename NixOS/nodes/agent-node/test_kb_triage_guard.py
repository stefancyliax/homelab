"""Unit tests for kb_triage_guard.py."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

AGENT_NODE_DIR = Path(__file__).resolve().parent
if str(AGENT_NODE_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_NODE_DIR))

import kb_triage_guard  # noqa: E402


class ResetFrontmatterTests(unittest.TestCase):
    def test_rewrites_standard_enriched_true(self) -> None:
        src = (
            "---\n"
            "type: inbox\n"
            "processed: false\n"
            "enriched: true\n"
            "---\n"
            "# Haglöfs Yra Mimic Proof Parka Men\n"
        )
        updated, changed = kb_triage_guard.reset_enriched_true_in_frontmatter(src)
        self.assertTrue(changed)
        self.assertIn("enriched: false\n", updated)
        self.assertNotIn("enriched: true", updated)

    def test_rewrites_case_quoted_comment_and_crlf_variants(self) -> None:
        for variant, expected in [
            ("enriched: True", "enriched: false"),
            ("enriched: TRUE", "enriched: false"),
            ('enriched: "true"', "enriched: false"),
            ("enriched: 'True'", "enriched: false"),
            ("enriched:   true  # copied", "enriched:   false  # copied"),
        ]:
            src = f"---\r\ntype: inbox\r\n{variant}\r\n---\r\nBody\r\n"
            updated, changed = kb_triage_guard.reset_enriched_true_in_frontmatter(src)
            self.assertTrue(changed, msg=f"Failed to match variant: {variant}")
            self.assertEqual(updated, f"---\r\ntype: inbox\r\n{expected}\r\n---\r\nBody\r\n")

    def test_preserves_utf8_bom_and_dots_closing_delimiter(self) -> None:
        src = "\ufeff---\ntype: inbox\nenriched: true\n...\nBody\n"
        updated, changed = kb_triage_guard.reset_enriched_true_in_frontmatter(src)
        self.assertTrue(changed)
        self.assertEqual(updated, "\ufeff---\ntype: inbox\nenriched: false\n...\nBody\n")

    def test_ignores_enriched_false_and_missing_enriched(self) -> None:
        already_false = "---\ntype: inbox\nenriched: false\n---\nBody\n"
        updated, changed = kb_triage_guard.reset_enriched_true_in_frontmatter(already_false)
        self.assertFalse(changed)
        self.assertEqual(updated, already_false)

        missing = "---\ntype: inbox\nprocessed: false\n---\nBody\n"
        updated, changed = kb_triage_guard.reset_enriched_true_in_frontmatter(missing)
        self.assertFalse(changed)
        self.assertEqual(updated, missing)

    def test_never_touches_body_occurrences_or_non_frontmatter_files(self) -> None:
        body_mention = (
            "---\n"
            "type: inbox\n"
            "enriched: false\n"
            "---\n"
            "# Note\n"
            "Example:\n"
            "```yaml\n"
            "enriched: true\n"
            "```\n"
        )
        updated, changed = kb_triage_guard.reset_enriched_true_in_frontmatter(body_mention)
        self.assertFalse(changed)
        self.assertEqual(updated, body_mention)

        no_fm = "# Plain Note\nenriched: true\n"
        updated, changed = kb_triage_guard.reset_enriched_true_in_frontmatter(no_fm)
        self.assertFalse(changed)
        self.assertEqual(updated, no_fm)


class GuardWrapperTests(unittest.TestCase):
    def test_guards_only_newly_created_notes_and_preserves_preexisting(self) -> None:
        with TemporaryDirectory() as tmp:
            inbox = Path(tmp) / "00 Inbox"
            inbox.mkdir()

            existing = inbox / "trailhq - Trail-Code.md"
            existing_content = "---\ntype: inbox\nenriched: true\n---\n# Already Enriched\n"
            existing.write_text(existing_content, encoding="utf-8")

            # Wrapped command simulates agy creating 3 new notes (2 bad, 1 good)
            helper_code = (
                "from pathlib import Path\n"
                f"inbox = Path({str(inbox)!r})\n"
                "(inbox / 'Haglöfs Yra Mimic Proof Parka Men.md').write_text("
                "'---\\ntype: inbox\\nprocessed: false\\nenriched: true\\n---\\n# Parka\\n', encoding='utf-8')\n"
                "(inbox / 'Clean Stub.md').write_text("
                "'---\\ntype: inbox\\nprocessed: false\\nenriched: false\\n---\\n# Clean\\n', encoding='utf-8')\n"
                "sub = inbox / 'Nested'\n"
                "sub.mkdir()\n"
                "(sub / 'Quoted.md').write_text("
                "'---\\ntype: inbox\\nenriched: \"True\"\\n---\\n# Quoted\\n', encoding='utf-8')\n"
            )

            rc = kb_triage_guard.main(
                ["--inbox-dir", str(inbox), "--", sys.executable, "-c", helper_code]
            )
            self.assertEqual(rc, 0)

            # Pre-existing note MUST remain untouched
            self.assertEqual(existing.read_text(encoding="utf-8"), existing_content)

            # New notes with enriched: true MUST be rewritten to enriched: false
            parka = (inbox / "Haglöfs Yra Mimic Proof Parka Men.md").read_text(encoding="utf-8")
            self.assertIn("enriched: false\n", parka)
            self.assertNotIn("enriched: true", parka)

            quoted = (inbox / "Nested" / "Quoted.md").read_text(encoding="utf-8")
            self.assertIn("enriched: false\n", quoted)

            # Clean stub stays untouched
            clean = (inbox / "Clean Stub.md").read_text(encoding="utf-8")
            self.assertIn("enriched: false\n", clean)

    def test_guard_still_runs_when_wrapped_command_fails_and_preserves_exit_code(self) -> None:
        with TemporaryDirectory() as tmp:
            inbox = Path(tmp) / "00 Inbox"
            inbox.mkdir()

            helper_code = (
                "import sys\n"
                "from pathlib import Path\n"
                f"inbox = Path({str(inbox)!r})\n"
                "(inbox / 'Partial.md').write_text("
                "'---\\ntype: inbox\\nenriched: true\\n---\\n# Partial\\n', encoding='utf-8')\n"
                "sys.exit(42)\n"
            )

            rc = kb_triage_guard.main(
                ["--inbox-dir", str(inbox), "--", sys.executable, "-c", helper_code]
            )
            self.assertEqual(rc, 42)

            partial = (inbox / "Partial.md").read_text(encoding="utf-8")
            self.assertIn("enriched: false\n", partial)
            self.assertNotIn("enriched: true", partial)

    def test_handles_missing_inbox_dir_before_command(self) -> None:
        with TemporaryDirectory() as tmp:
            inbox = Path(tmp) / "00 Inbox"

            helper_code = (
                "from pathlib import Path\n"
                f"inbox = Path({str(inbox)!r})\n"
                "inbox.mkdir(parents=True, exist_ok=True)\n"
                "(inbox / 'First.md').write_text("
                "'---\\ntype: inbox\\nenriched: true\\n---\\n# First\\n', encoding='utf-8')\n"
            )

            rc = kb_triage_guard.main(
                ["--inbox-dir", str(inbox), "--", sys.executable, "-c", helper_code]
            )
            self.assertEqual(rc, 0)
            self.assertIn("enriched: false\n", (inbox / "First.md").read_text(encoding="utf-8"))

    def test_does_not_rewrite_unchanged_new_note_mtime(self) -> None:
        with TemporaryDirectory() as tmp:
            inbox = Path(tmp) / "00 Inbox"
            inbox.mkdir()

            note = inbox / "Unchanged.md"
            note.write_text("---\ntype: inbox\nenriched: false\n---\n# OK\n", encoding="utf-8")
            os.utime(note, (1_700_000_000, 1_700_000_000))

            new_files, reset_files = kb_triage_guard.enforce_guard(inbox, set())
            self.assertEqual(new_files, [Path("Unchanged.md")])
            self.assertEqual(reset_files, [])
            self.assertEqual(int(note.stat().st_mtime), 1_700_000_000)


if __name__ == "__main__":
    unittest.main()
