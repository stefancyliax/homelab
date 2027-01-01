"""Unit tests for NixOS/modules/nixos-flake-updater/updater.py."""

from __future__ import annotations

import json
import subprocess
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
        agy_bin="/run/current-system/sw/bin/agy",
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
            self.assertIn("Canary-Vorbereitung", analysis["summary_de"])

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

    def test_prepare_prompt_rolls_back_stale_snapshot_before_delete(self) -> None:
        with TemporaryDirectory() as tmp:
            cfg = _make_config(Path(tmp))
            captured_prompts: list[str] = []

            def fake_invoke(_cfg: Any, _wt: Path, prompt: str, **_kw: Any) -> str:
                captured_prompts.append(prompt)
                return (
                    "<<<CANARY_PREPARE_STATUS>>>READY<<<END_CANARY_PREPARE_STATUS>>>"
                    "<<<CANARY_PREPARE_DETAIL>>>Ready.<<<END_CANARY_PREPARE_DETAIL>>>"
                )

            with patch.object(updater, "invoke_agy_prompt", side_effect=fake_invoke):
                updater.run_agy_canary_prepare(cfg, cfg.worktree_dir, "aaaaaaa1111111")

            self.assertEqual(len(captured_prompts), 1)
            prompt = captured_prompts[0]
            rb_idx = prompt.find('rollbackSnapshot({ snapname: "pre-canary" })')
            del_idx = prompt.find('deleteSnapshot({ snapname: "pre-canary" })')
            self.assertGreater(rb_idx, 0)
            self.assertGreater(del_idx, rb_idx)

    def test_autofix_prompt_requires_loki_logs_and_allows_single_package_holdback(self) -> None:
        with TemporaryDirectory() as tmp:
            cfg = _make_config(Path(tmp))
            captured_prompts: list[str] = []

            def fake_invoke(_cfg: Any, _wt: Path, prompt: str, **_kw: Any) -> str:
                captured_prompts.append(prompt)
                return (
                    "<<<FIX_APPLIED>>>no<<<END_FIX_APPLIED>>>"
                    "<<<FIX_SUMMARY>>>None.<<<END_FIX_SUMMARY>>>"
                )

            with patch.object(updater, "invoke_agy_prompt", side_effect=fake_invoke):
                updater.run_agy_canary_autofix(cfg, cfg.worktree_dir, 1, "diag", "rep", "ev")

            self.assertEqual(len(captured_prompts), 1)
            prompt = captured_prompts[0]
            self.assertIn("homelab-logs", prompt)
            self.assertIn('host: "canary-node"', prompt)
            self.assertIn("Holding back one broken package", prompt)
            self.assertIn("existing", prompt)


def _sample_lock(extra_inputs: dict[str, dict[str, Any]] | None = None, nixpkgs_rev: str = "newrev1111111111") -> str:
    nodes: dict[str, Any] = {
        "root": {
            "inputs": {
                "nixpkgs": "nixpkgs",
                "comin": "comin",
            }
        },
        "nixpkgs": {
            "locked": {
                "type": "github",
                "owner": "NixOS",
                "repo": "nixpkgs",
                "rev": nixpkgs_rev,
                "lastModified": 1700000000,
            },
            "original": {"type": "github", "owner": "NixOS", "repo": "nixpkgs", "ref": "nixos-26.05"},
        },
        "comin": {
            "locked": {
                "type": "github",
                "owner": "nlewo",
                "repo": "comin",
                "rev": "cominrev22222222",
                "lastModified": 1700000000,
            },
            "original": {"type": "github", "owner": "nlewo", "repo": "comin"},
        },
    }
    if extra_inputs:
        for name, node in extra_inputs.items():
            nodes["root"]["inputs"][name] = name
            nodes[name] = node
    return json.dumps({"nodes": nodes, "root": "root", "version": 7}, indent=2) + "\n"


def _init_git_worktree(repo_dir: Path, lock_text: str) -> None:
    nixos_dir = repo_dir / "NixOS"
    nixos_dir.mkdir(parents=True, exist_ok=True)
    (nixos_dir / "flake.nix").write_text("{ inputs.nixpkgs.url = \"github:NixOS/nixpkgs/nixos-26.05\"; }\n", encoding="utf-8")
    (nixos_dir / "flake.lock").write_text(lock_text, encoding="utf-8")
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "test"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "add", "--all"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=repo_dir, check=True, capture_output=True)


class TestValidateAndCommitAutofix(unittest.TestCase):
    def test_check_flake_lock_allows_new_input_and_rejects_modified_or_removed_input(self) -> None:
        base = _sample_lock()
        with_new = _sample_lock(
            extra_inputs={
                "nixpkgs-garage-pin": {
                    "locked": {
                        "type": "github",
                        "owner": "NixOS",
                        "repo": "nixpkgs",
                        "rev": "oldpin9999999999",
                        "lastModified": 1690000000,
                    },
                    "original": {"type": "github", "owner": "NixOS", "repo": "nixpkgs"},
                }
            }
        )
        self.assertEqual(updater.check_flake_lock_existing_inputs_unchanged(base, with_new), [])

        reverted_nixpkgs = _sample_lock(nixpkgs_rev="oldrev0000000000")
        violations = updater.check_flake_lock_existing_inputs_unchanged(base, reverted_nixpkgs)
        self.assertEqual(len(violations), 1)
        self.assertIn("nixpkgs", violations[0])

        removed_comin_data = json.loads(base)
        del removed_comin_data["nodes"]["root"]["inputs"]["comin"]
        removed_violations = updater.check_flake_lock_existing_inputs_unchanged(
            base, json.dumps(removed_comin_data)
        )
        self.assertEqual(len(removed_violations), 1)
        self.assertIn("comin", removed_violations[0])

    def test_validate_autofix_allows_new_flake_input_locked_during_check_nodes(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _make_config(root)
            base_lock = _sample_lock()
            _init_git_worktree(cfg.worktree_dir, base_lock)

            # Simulate agy adding a new pinned input in flake.nix for one broken package.
            (cfg.worktree_dir / "NixOS" / "flake.nix").write_text(
                "{ inputs.nixpkgs.url = \"github:NixOS/nixpkgs/nixos-26.05\"; inputs.nixpkgs-pin.url = \"github:NixOS/nixpkgs/oldpin9999999999\"; }\n",
                encoding="utf-8",
            )

            # Simulate check-nodes.sh updating flake.lock with the new input while keeping existing inputs unchanged.
            new_lock = _sample_lock(
                extra_inputs={
                    "nixpkgs-pin": {
                        "locked": {
                            "type": "github",
                            "owner": "NixOS",
                            "repo": "nixpkgs",
                            "rev": "oldpin9999999999",
                            "lastModified": 1690000000,
                        },
                        "original": {"type": "github", "owner": "NixOS", "repo": "nixpkgs"},
                    }
                }
            )

            def fake_check_nodes(wt: Path, **_kw: Any) -> tuple[bool, str, list[str]]:
                (wt / "NixOS" / "flake.lock").write_text(new_lock, encoding="utf-8")
                return True, "All nodes evaluate.", []

            real_run_cmd = updater.run_cmd

            def fake_run_cmd(args: list[str], **kwargs: Any) -> Any:
                if args[:2] == ["git", "push"]:
                    return subprocess.CompletedProcess(args, 0, "", "")
                return real_run_cmd(args, **kwargs)

            with (
                patch.object(updater, "run_check_nodes", side_effect=fake_check_nodes),
                patch.object(updater, "run_cmd", side_effect=fake_run_cmd),
            ):
                ok, detail, changed = updater.validate_and_commit_autofix(cfg, cfg.worktree_dir, 1, {})

            self.assertTrue(ok, detail)
            self.assertIn("NixOS/flake.nix", changed)
            self.assertIn("NixOS/flake.lock", changed)

    def test_validate_autofix_rejects_existing_input_change_caused_during_check_nodes(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _make_config(root)
            base_lock = _sample_lock()
            _init_git_worktree(cfg.worktree_dir, base_lock)

            # Simulate agy editing flake.nix to point main nixpkgs back to an older rev.
            (cfg.worktree_dir / "NixOS" / "flake.nix").write_text(
                "{ inputs.nixpkgs.url = \"github:NixOS/nixpkgs/oldrev0000000000\"; }\n",
                encoding="utf-8",
            )

            reverted_lock = _sample_lock(nixpkgs_rev="oldrev0000000000")

            def fake_check_nodes(wt: Path, **_kw: Any) -> tuple[bool, str, list[str]]:
                # Nix updates flake.lock during evaluation AFTER pre-check.
                (wt / "NixOS" / "flake.lock").write_text(reverted_lock, encoding="utf-8")
                return True, "All nodes evaluate.", []

            with patch.object(updater, "run_check_nodes", side_effect=fake_check_nodes):
                ok, detail, _ = updater.validate_and_commit_autofix(cfg, cfg.worktree_dir, 1, {})

            self.assertFalse(ok)
            self.assertIn("nixpkgs", detail)
            # Confirm worktree was reset to HEAD.
            self.assertEqual((cfg.worktree_dir / "NixOS" / "flake.lock").read_text(encoding="utf-8"), base_lock)

    def test_autofix_paths_block_canary_health_updater_and_docs_only(self) -> None:
        for forbidden in (
            ["NixOS/nodes/canary-node/canary_health.py"],
            ["NixOS/nodes/canary-node/test_canary_health.py"],
            ["NixOS/modules/nixos-flake-updater.nix"],
            ["NixOS/modules/nixos-flake-updater/updater.py"],
            [".github/workflows/nixos-check.yml"],
        ):
            err = updater._check_autofix_paths(forbidden)
            self.assertIsNotNone(err, f"Expected rejection for {forbidden}")
            self.assertIn("forbidden", err or "")

        docs_only_err = updater._check_autofix_paths(["docs/deployment.md", "README.md"])
        self.assertIsNotNone(docs_only_err)
        self.assertIn("NixOS/", docs_only_err or "")

        self.assertIsNone(updater._check_autofix_paths(["NixOS/modules/garage.nix", "docs/deployment.md"]))

    def test_attempt_2_can_remove_pin_added_in_attempt_1_using_baseline_lock(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _make_config(root)
            base_lock = _sample_lock()
            _init_git_worktree(cfg.worktree_dir, base_lock)

            pin_lock = _sample_lock(
                extra_inputs={
                    "nixpkgs-pin": {
                        "locked": {
                            "type": "github",
                            "owner": "NixOS",
                            "repo": "nixpkgs",
                            "rev": "oldpin9999999999",
                            "lastModified": 1690000000,
                        },
                        "original": {"type": "github", "owner": "NixOS", "repo": "nixpkgs"},
                    }
                }
            )
            # Attempt 1 adds nixpkgs-pin and commits it to HEAD.
            (cfg.worktree_dir / "NixOS" / "flake.nix").write_text("{ # pin1\n}\n", encoding="utf-8")
            real_run_cmd = updater.run_cmd

            def fake_run_cmd(args: list[str], **kwargs: Any) -> Any:
                if args[:2] == ["git", "push"]:
                    return subprocess.CompletedProcess(args, 0, "", "")
                return real_run_cmd(args, **kwargs)

            with (
                patch.object(
                    updater,
                    "run_check_nodes",
                    side_effect=lambda wt, **_kw: (
                        (wt / "NixOS" / "flake.lock").write_text(pin_lock, encoding="utf-8"),
                        (True, "ok", []),
                    )[1],
                ),
                patch.object(updater, "run_cmd", side_effect=fake_run_cmd),
            ):
                ok1, detail1, _ = updater.validate_and_commit_autofix(
                    cfg, cfg.worktree_dir, 1, {}, baseline_lock_text=base_lock
                )
            self.assertTrue(ok1, detail1)

            # Attempt 2 removes nixpkgs-pin (restoring base_lock) and edits a module instead.
            (cfg.worktree_dir / "NixOS" / "flake.nix").write_text("{ # no pin\n}\n", encoding="utf-8")
            with (
                patch.object(
                    updater,
                    "run_check_nodes",
                    side_effect=lambda wt, **_kw: (
                        (wt / "NixOS" / "flake.lock").write_text(base_lock, encoding="utf-8"),
                        (True, "ok", []),
                    )[1],
                ),
                patch.object(updater, "run_cmd", side_effect=fake_run_cmd),
            ):
                ok2, detail2, _ = updater.validate_and_commit_autofix(
                    cfg, cfg.worktree_dir, 2, {}, baseline_lock_text=base_lock
                )
            self.assertTrue(ok2, detail2)


class TestCanaryAutofixFlowAndPrompts(unittest.TestCase):
    def test_dirty_verify_cleans_up_before_autofix_and_retries_after_validation_rejection(self) -> None:
        with TemporaryDirectory() as tmp:
            cfg = _make_config(Path(tmp))
            analysis = _make_analysis()
            events: list[str] = []
            autofix_prev_errors: list[str] = []

            def fake_cleanup(_cfg: Any, _wt: Path) -> bool:
                events.append("cleanup")
                return True

            def fake_autofix(_cfg: Any, _wt: Path, attempt: int, *_a: Any, previous_error: str = "") -> dict[str, str]:
                events.append(f"autofix:{attempt}")
                autofix_prev_errors.append(previous_error)
                return {"applied": "yes", "summary": f"Attempt {attempt} fix."}

            validate_results = [
                (False, "Auto-fix failed check-nodes.sh (syntax error); reverted.", ["NixOS/flake.nix"]),
                (True, "Committed and pushed fix (NixOS/modules/garage.nix).", ["NixOS/modules/garage.nix"]),
            ]

            verify_results = [
                {
                    "status": "FAILED",
                    "reboot_tested": "no",
                    "cleaned_up": "no",
                    "report": "- garage failed",
                    "diagnosis": "garage option renamed",
                },
                {
                    "status": "PASSED",
                    "reboot_tested": "yes",
                    "cleaned_up": "yes",
                    "report": "- all passed",
                    "diagnosis": "None.",
                },
            ]

            def fake_run_cmd(args: list[str], **_kw: Any) -> Any:
                if args[:2] == ["git", "rev-parse"]:
                    return subprocess.CompletedProcess(args, 0, "ccccccc3333333\n", "")
                return subprocess.CompletedProcess(args, 0, "", "")

            with (
                patch.object(
                    updater,
                    "wait_for_ci_check",
                    return_value={"ok": True, "status": "passed", "detail": "CI passed"},
                ),
                patch.object(updater, "delete_remote_branch"),
                patch.object(updater, "run_cmd", side_effect=fake_run_cmd),
                patch.object(
                    updater,
                    "run_agy_canary_prepare",
                    return_value={"status": "READY", "detail": "Baseline ready."},
                ),
                patch.object(updater, "run_agy_canary_verify", side_effect=verify_results),
                patch.object(updater, "run_agy_canary_cleanup", side_effect=fake_cleanup),
                patch.object(updater, "run_agy_canary_autofix", side_effect=fake_autofix),
                patch.object(updater, "validate_and_commit_autofix", side_effect=validate_results),
            ):
                _, canary_status, notes, needs_update = updater.run_canary_pipeline(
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
            # Cleanup ran BEFORE autofix attempt 1 because verify reported cleaned_up="no".
            self.assertEqual(events, ["cleanup", "autofix:1", "autofix:2"])
            self.assertEqual(autofix_prev_errors[0], "")
            self.assertIn("syntax error", autofix_prev_errors[1])
            # Risk header was bumped/annotated because an automated fix was applied.
            self.assertTrue(analysis["risk"].startswith("5/10"))
            self.assertIn("automated fix", analysis["pr_body"])
            self.assertTrue(any("Fix 1 rejected" in n for n in notes))

    def test_prompts_have_clean_skip_status_and_broader_loki_severity(self) -> None:
        with TemporaryDirectory() as tmp:
            cfg = _make_config(Path(tmp))
            captured: list[str] = []

            def fake_invoke(_cfg: Any, _wt: Path, prompt: str, **_kw: Any) -> str:
                captured.append(prompt)
                return (
                    "<<<CANARY_PREPARE_STATUS>>>SKIPPED<<<END_CANARY_PREPARE_STATUS>>>"
                    "<<<CANARY_PREPARE_DETAIL>>>Not linked.<<<END_CANARY_PREPARE_DETAIL>>>"
                    "<<<CANARY_STATUS>>>PASSED<<<END_CANARY_STATUS>>>"
                    "<<<CANARY_REBOOT_TESTED>>>no<<<END_CANARY_REBOOT_TESTED>>>"
                    "<<<CANARY_CLEANED_UP>>>yes<<<END_CANARY_CLEANED_UP>>>"
                    "<<<CANARY_REPORT>>>ok<<<END_CANARY_REPORT>>>"
                    "<<<CANARY_DIAGNOSIS>>>None.<<<END_CANARY_DIAGNOSIS>>>"
                )

            with patch.object(updater, "invoke_agy_prompt", side_effect=fake_invoke):
                updater.run_agy_canary_prepare(cfg, cfg.worktree_dir, "aaaaaaa1111111")
                updater.run_agy_canary_verify(cfg, cfg.worktree_dir, "bbbbbbb2222222", 0)

            self.assertNotIn("READY -> SKIPPED", captured[0])
            self.assertIn("`SKIPPED`", captured[0])
            self.assertIn('severity: "error_or_warning"', captured[1])
            self.assertIn("pending: true", captured[1])


if __name__ == "__main__":
    unittest.main()
