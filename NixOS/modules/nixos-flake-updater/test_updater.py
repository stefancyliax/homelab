"""Unit tests for NixOS/modules/nixos-flake-updater/updater.py."""

from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import MagicMock, patch

UPDATER_DIR = Path(__file__).resolve().parent
if str(UPDATER_DIR) not in sys.path:
    sys.path.insert(0, str(UPDATER_DIR))


def _ensure_optional_deps() -> None:
    """Stub third-party packages when running outside the NixOS Python environment."""
    if "httpx" not in sys.modules:
        try:
            import httpx  # noqa: F401
        except ModuleNotFoundError:
            httpx_mod = types.ModuleType("httpx")
            httpx_mod.Client = MagicMock  # type: ignore[attr-defined]
            httpx_mod.Timeout = MagicMock  # type: ignore[attr-defined]
            sys.modules["httpx"] = httpx_mod

    if "yaml" not in sys.modules:
        try:
            import yaml  # noqa: F401
        except ModuleNotFoundError:
            yaml_mod = types.ModuleType("yaml")
            yaml_mod.safe_load = lambda *_a, **_kw: {}  # type: ignore[attr-defined]
            sys.modules["yaml"] = yaml_mod

    if "matrix_format" not in sys.modules:
        mf_mod = types.ModuleType("matrix_format")
        mf_mod.markdown_to_matrix_html = lambda text: text  # type: ignore[attr-defined]
        mf_mod.render_inline_markdown_to_matrix_html = lambda text: text  # type: ignore[attr-defined]
        sys.modules["matrix_format"] = mf_mod


_ensure_optional_deps()
import updater  # noqa: E402


def _make_config(tmp_dir: Path) -> updater.Config:
    worktree = tmp_dir / "worktree"
    worktree.mkdir(parents=True, exist_ok=True)
    return updater.Config(
        github_repo="stefancyliax/homelab",
        github_token="tok",
        bot_user="bot-stefancyliax",
        pr_branch="chore/flake-update",
        base_branch="main",
        repo_dir=tmp_dir / "repo",
        state_dir=tmp_dir / "state",
        worktree_dir=worktree,
        agy_bin="/home/kay/.local/bin/agy",
        agy_model="gemini-4-neon-high",
        agy_timeout="15m",
        subprocess_timeout=1020.0,
        agy_canary_timeout="25m",
        canary_subprocess_timeout=1620.0,
        canary_enabled=True,
        canary_branch="testing-canary-node",
        canary_max_fix_attempts=2,
        ci_check_name="check",
        ci_wait_timeout_seconds=900,
        matrix_homeserver="http://10.1.23.12:8008",
        matrix_access_token="mat",
        matrix_room_id="!room:example",
    )


def _make_analysis() -> dict[str, str]:
    return {
        "pr_title": "chore(nixos): weekly flake update (2026-12-28)",
        "risk": "3/10 — Routine patch bumps.",
        "summary_de": "Update erstellt.",
        "pr_body": "**Risk:** 3/10 — Routine patch bumps.\n\n## Summary\n- Patch updates.",
    }


class TestCanaryPipelineCleanup(unittest.TestCase):
    def test_failed_prepare_triggers_emergency_cleanup(self) -> None:
        with TemporaryDirectory() as tmp:
            cfg = _make_config(Path(tmp))
            analysis = _make_analysis()
            with (
                patch.object(
                    updater,
                    "wait_for_ci_check",
                    return_value={"ok": True, "status": "passed", "detail": "CI passed"},
                ),
                patch.object(updater, "delete_remote_branch") as del_branch,
                patch.object(
                    updater,
                    "run_agy_canary_prepare",
                    return_value={"status": "FAILED", "detail": "Baseline health check failed."},
                ),
                patch.object(updater, "run_agy_canary_cleanup") as cleanup_mock,
            ):
                ci_status, canary_status, notes, needs_update = updater.run_canary_pipeline(
                    MagicMock(),
                    cfg,
                    analysis,
                    main_sha="aaaaaaa1111111",
                    pr_head_sha="bbbbbbb2222222",
                    evidence_md="",
                    nix_env={},
                )

            self.assertEqual(ci_status, "passed")
            self.assertEqual(canary_status, "FAILED")
            self.assertTrue(needs_update)
            self.assertTrue(any("Baseline health check failed" in n for n in notes))
            cleanup_mock.assert_called_once_with(cfg, cfg.worktree_dir)
            del_branch.assert_called_once_with(cfg, cfg.canary_branch)
            self.assertIn("[CANARY FAILED]", analysis["pr_title"])
            self.assertTrue(analysis["risk"].startswith("10/10"))

    def test_skipped_prepare_does_not_trigger_emergency_cleanup(self) -> None:
        with TemporaryDirectory() as tmp:
            cfg = _make_config(Path(tmp))
            analysis = _make_analysis()
            with (
                patch.object(
                    updater,
                    "wait_for_ci_check",
                    return_value={"ok": True, "status": "passed", "detail": "CI passed"},
                ),
                patch.object(updater, "delete_remote_branch"),
                patch.object(
                    updater,
                    "run_agy_canary_prepare",
                    return_value={"status": "SKIPPED", "detail": "homelab-canary not linked."},
                ),
                patch.object(updater, "run_agy_canary_cleanup") as cleanup_mock,
            ):
                _, canary_status, _, needs_update = updater.run_canary_pipeline(
                    MagicMock(),
                    cfg,
                    analysis,
                    main_sha="aaaaaaa1111111",
                    pr_head_sha="bbbbbbb2222222",
                    evidence_md="",
                    nix_env={},
                )

            self.assertEqual(canary_status, "SKIPPED")
            self.assertTrue(needs_update)
            cleanup_mock.assert_not_called()
            self.assertNotIn("[CANARY FAILED]", analysis["pr_title"])
            self.assertTrue(analysis["risk"].startswith("3/10"))

    def test_prepare_exception_triggers_emergency_cleanup(self) -> None:
        with TemporaryDirectory() as tmp:
            cfg = _make_config(Path(tmp))
            analysis = _make_analysis()
            with (
                patch.object(
                    updater,
                    "wait_for_ci_check",
                    return_value={"ok": True, "status": "passed", "detail": "CI passed"},
                ),
                patch.object(updater, "delete_remote_branch"),
                patch.object(
                    updater,
                    "run_agy_canary_prepare",
                    side_effect=RuntimeError("agy timed out"),
                ),
                patch.object(updater, "run_agy_canary_cleanup") as cleanup_mock,
            ):
                _, canary_status, _, _ = updater.run_canary_pipeline(
                    MagicMock(),
                    cfg,
                    analysis,
                    main_sha="aaaaaaa1111111",
                    pr_head_sha="bbbbbbb2222222",
                    evidence_md="",
                    nix_env={},
                )

            self.assertEqual(canary_status, "FAILED")
            cleanup_mock.assert_called_once_with(cfg, cfg.worktree_dir)

    def test_passed_verify_with_cleanup_skips_emergency_cleanup(self) -> None:
        with TemporaryDirectory() as tmp:
            cfg = _make_config(Path(tmp))
            analysis = _make_analysis()
            with (
                patch.object(
                    updater,
                    "wait_for_ci_check",
                    return_value={"ok": True, "status": "passed", "detail": "CI passed"},
                ),
                patch.object(updater, "delete_remote_branch") as del_branch,
                patch.object(updater, "run_cmd"),
                patch.object(
                    updater,
                    "run_agy_canary_prepare",
                    return_value={"status": "READY", "detail": "Baseline ready."},
                ),
                patch.object(
                    updater,
                    "run_agy_canary_verify",
                    return_value={
                        "status": "PASSED",
                        "reboot_tested": "yes",
                        "cleaned_up": "yes",
                        "report": "- All checks passed.",
                        "diagnosis": "None.",
                    },
                ),
                patch.object(updater, "run_agy_canary_cleanup") as cleanup_mock,
            ):
                _, canary_status, _, needs_update = updater.run_canary_pipeline(
                    MagicMock(),
                    cfg,
                    analysis,
                    main_sha="aaaaaaa1111111",
                    pr_head_sha="bbbbbbb2222222",
                    evidence_md="",
                    nix_env={},
                )

            self.assertEqual(canary_status, "PASSED")
            self.assertTrue(needs_update)
            cleanup_mock.assert_not_called()
            self.assertEqual(del_branch.call_count, 2)

    def test_verify_prompt_uses_verifyCanaryHealth_needToReboot(self) -> None:
        with TemporaryDirectory() as tmp:
            cfg = _make_config(Path(tmp))
            captured_prompts: list[str] = []

            def fake_invoke(_cfg: Any, _wt: Path, prompt: str, **_kw: Any) -> str:
                captured_prompts.append(prompt)
                return (
                    "<<<CANARY_STATUS>>>PASSED<<<END_CANARY_STATUS>>>"
                    "<<<CANARY_REBOOT_TESTED>>>yes<<<END_CANARY_REBOOT_TESTED>>>"
                    "<<<CANARY_CLEANED_UP>>>yes<<<END_CANARY_CLEANED_UP>>>"
                    "<<<CANARY_REPORT>>>ok<<<END_CANARY_REPORT>>>"
                    "<<<CANARY_DIAGNOSIS>>>None.<<<END_CANARY_DIAGNOSIS>>>"
                )

            with patch.object(updater, "invoke_agy_prompt", side_effect=fake_invoke):
                updater.run_agy_canary_verify(cfg, cfg.worktree_dir, "bbbbbbb2222222", 0)

            self.assertEqual(len(captured_prompts), 1)
            self.assertIn("/run/booted-system", captured_prompts[0])
            self.assertIn("do NOT rely on `comin.needToReboot`", captured_prompts[0])


if __name__ == "__main__":
    unittest.main()
