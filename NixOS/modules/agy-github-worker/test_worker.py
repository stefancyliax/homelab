"""Unit tests for NixOS/modules/agy-github-worker/worker.py."""

from __future__ import annotations

import asyncio
import html
import sys
import types
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

WORKER_DIR = Path(__file__).resolve().parent
if str(WORKER_DIR) not in sys.path:
    sys.path.insert(0, str(WORKER_DIR))


def _ensure_optional_deps() -> None:
    """Stub third-party packages when running outside the NixOS Python environment."""
    if "httpx" not in sys.modules:
        try:
            import httpx  # noqa: F401
        except ModuleNotFoundError:
            httpx_mod = types.ModuleType("httpx")

            class _Timeout:
                def __init__(self, *args: Any, **kwargs: Any) -> None:
                    pass

            class _AsyncClient:
                def __init__(self, *args: Any, **kwargs: Any) -> None:
                    pass

                async def aclose(self) -> None:
                    pass

            httpx_mod.Timeout = _Timeout  # type: ignore[attr-defined]
            httpx_mod.AsyncClient = _AsyncClient  # type: ignore[attr-defined]
            sys.modules["httpx"] = httpx_mod

    if "yaml" not in sys.modules:
        try:
            import yaml  # noqa: F401
        except ModuleNotFoundError:
            yaml_mod = types.ModuleType("yaml")
            yaml_mod.safe_load = lambda *_a, **_kw: {}  # type: ignore[attr-defined]
            sys.modules["yaml"] = yaml_mod

    if "matrix_format" not in sys.modules:
        try:
            import matrix_format  # noqa: F401
        except ModuleNotFoundError:
            mf_mod = types.ModuleType("matrix_format")
            mf_mod.render_inline_markdown_to_matrix_html = lambda text: html.escape(str(text))  # type: ignore[attr-defined]
            sys.modules["matrix_format"] = mf_mod


_ensure_optional_deps()

import worker  # noqa: E402


def _make_config(
    tmp_path: Path,
    *,
    max_fix_loops: int = 3,
    gh_app_id: str | None = None,
    gh_app_key: Path | None = None,
) -> worker.Config:
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir(exist_ok=True)
    state_dir = tmp_path / "state"
    return worker.Config(
        github_repo="stefancyliax/homelab",
        github_token="ghp_test",
        bot_user="bot-stefancyliax",
        allowed_actor="stefancyliax",
        repo_dir=repo_dir,
        state_dir=state_dir,
        worktrees_dir=state_dir / "worktrees",
        poll_interval=60.0,
        agy_bin="/run/current-system/sw/bin/agy",
        agy_spec_model="gemini-4-neon-high",
        agy_impl_model="gemini-4-neon-high",
        agy_review_model="claude-opus-5-5-high",
        agy_review_fallback_model="gemini-4-neon-xhigh",
        max_fix_loops=max_fix_loops,
        agy_timeout="20m",
        subprocess_timeout=1320.0,
        agy_project=None,
        matrix_homeserver="http://10.1.23.12:8008",
        matrix_access_token="syt_test",
        matrix_room_id="!room:matrix.home.stefancyliax.de",
        bwrap_bin="/usr/bin/bwrap",
        gh_app_id=gh_app_id,
        gh_app_private_key_file=gh_app_key,
    )


def _review_response(
    verdict: str = "APPROVE",
    risk: str = "3/10 — Isolated agent-node module change",
    summary: str = "All checks passed and conventions match.",
    summary_de: str = "Review bestanden ohne Blocker.",
    body: str = "### Summary\nLooks good.",
) -> str:
    return (
        f"<<<VERDICT>>>\n{verdict}\n<<<END_VERDICT>>>\n\n"
        f"<<<RISK>>>\n{risk}\n<<<END_RISK>>>\n\n"
        f"<<<CHECK_SUMMARY>>>\n{summary}\n<<<END_CHECK_SUMMARY>>>\n\n"
        f"<<<SUMMARY_DE>>>\n{summary_de}\n<<<END_SUMMARY_DE>>>\n\n"
        f"<<<REVIEW_BODY>>>\n{body}\n<<<END_REVIEW_BODY>>>"
    )


class HelperTests(unittest.TestCase):
    def test_is_entropy_zero(self) -> None:
        self.assertTrue(worker.is_entropy_zero("0/10"))
        self.assertTrue(worker.is_entropy_zero("0/10 — All questions clarified"))
        self.assertTrue(worker.is_entropy_zero(" 0 / 10 "))
        self.assertTrue(worker.is_entropy_zero("0"))
        self.assertFalse(worker.is_entropy_zero("1/10 — One question open"))
        self.assertFalse(worker.is_entropy_zero("10/10"))
        self.assertFalse(worker.is_entropy_zero(None))
        self.assertFalse(worker.is_entropy_zero(""))

    def test_is_quota_or_capacity_error(self) -> None:
        self.assertTrue(worker.is_quota_or_capacity_error("HTTP 429 Too Many Requests"))
        self.assertTrue(worker.is_quota_or_capacity_error("Error: RESOURCE_EXHAUSTED"))
        self.assertTrue(worker.is_quota_or_capacity_error("Claude quota exceeded"))
        self.assertTrue(worker.is_quota_or_capacity_error("Hit rate limit on upstream"))
        self.assertTrue(worker.is_quota_or_capacity_error("Insufficient capacity available"))
        self.assertTrue(worker.is_quota_or_capacity_error("Server overloaded, try later"))
        self.assertFalse(worker.is_quota_or_capacity_error("SyntaxError: invalid syntax"))
        self.assertFalse(worker.is_quota_or_capacity_error("git push failed (128)"))

    def test_parse_review_output(self) -> None:
        out = worker.parse_review_output(
            _review_response(verdict="REQUEST_CHANGES", risk="6/10 — Missing docs"),
            model_used="claude-opus-5-5-high",
        )
        self.assertEqual(out.verdict, "REQUEST_CHANGES")
        self.assertEqual(out.risk, "6/10 — Missing docs")
        self.assertEqual(out.model_used, "claude-opus-5-5-high")
        self.assertFalse(out.used_fallback)

    def test_get_issue_status_name(self) -> None:
        self.assertEqual(
            worker.get_issue_status_name({"status": {"id": 2, "name": "Backlog"}}),
            "Backlog",
        )
        self.assertEqual(worker.get_issue_status_name({"status": "Todo"}), "Todo")
        self.assertIsNone(worker.get_issue_status_name({"status": None}))
        self.assertIsNone(worker.get_issue_status_name(None))

    def test_build_agy_command_per_role_model_and_bwrap(self) -> None:
        with TemporaryDirectory() as tmp:
            cfg = _make_config(Path(tmp))
            gw = worker.GitHubWorker(cfg)

            rw_cmd = gw.build_agy_command(cfg.repo_dir, "hello", None, model=cfg.agy_impl_model)
            self.assertEqual(rw_cmd[0], cfg.agy_bin)
            self.assertIn("gemini-4-neon-high", rw_cmd)
            self.assertNotIn("/usr/bin/bwrap", rw_cmd)

            ro_cmd = gw.build_agy_command(
                cfg.repo_dir,
                "audit",
                None,
                model=cfg.agy_review_model,
                read_only_dirs=(cfg.repo_dir,),
            )
            self.assertEqual(
                ro_cmd[:9],
                [
                    "/usr/bin/bwrap",
                    "--dev-bind",
                    "/",
                    "/",
                    "--ro-bind",
                    str(cfg.repo_dir),
                    str(cfg.repo_dir),
                    "--chdir",
                    str(cfg.repo_dir),
                ],
            )
            self.assertIn("claude-opus-5-5-high", ro_cmd)
            self.assertNotIn("--conversation", ro_cmd)


class GitHubAppAuthTests(unittest.TestCase):
    def test_jwt_and_installation_token_exchange_and_caching(self) -> None:
        with TemporaryDirectory() as tmp:
            key_path = Path(tmp) / "reviewer.pem"
            key_path.write_text("-----BEGIN RSA PRIVATE KEY-----\nFAKE\n-----END RSA PRIVATE KEY-----\n")

            auth = worker.GitHubAppAuth(app_id="12345", private_key_file=key_path)
            self.assertTrue(auth.is_configured())

            fake_jwt = types.SimpleNamespace(
                encode=MagicMock(return_value="signed.jwt.token")
            )
            mock_http = MagicMock()

            inst_resp = MagicMock()
            inst_resp.raise_for_status = MagicMock()
            inst_resp.json = MagicMock(return_value={"id": 987654})

            tok_resp = MagicMock()
            tok_resp.raise_for_status = MagicMock()
            tok_resp.json = MagicMock(
                return_value={
                    "token": "ghs_installation_token_1",
                    "expires_at": "2027-01-01T08:00:00Z",
                }
            )
            mock_http.get = AsyncMock(return_value=inst_resp)
            mock_http.post = AsyncMock(return_value=tok_resp)

            # 2027-01-01T07:00:00Z -> epoch 1798786800
            t0 = 1798786800.0
            with patch.object(worker, "jwt", fake_jwt):
                token1 = asyncio.run(
                    auth.get_installation_token(mock_http, "stefancyliax/homelab", now=t0)
                )
                self.assertEqual(token1, "ghs_installation_token_1")
                self.assertEqual(auth.installation_id, "987654")
                fake_jwt.encode.assert_called_once()
                payload_arg = fake_jwt.encode.call_args.args[0]
                self.assertEqual(payload_arg["iss"], "12345")
                self.assertEqual(payload_arg["iat"], int(t0) - 60)
                self.assertEqual(payload_arg["exp"], int(t0) + 540)
                self.assertEqual(fake_jwt.encode.call_args.kwargs["algorithm"], "RS256")
                mock_http.get.assert_awaited_once()
                mock_http.post.assert_awaited_once_with(
                    "/app/installations/987654/access_tokens",
                    headers={
                        "Authorization": "Bearer signed.jwt.token",
                        "Accept": "application/vnd.github+json",
                        "X-GitHub-Api-Version": "2022-11-28",
                    },
                )

                # Within cache window (30 minutes later): returns cached token without new API calls
                token2 = asyncio.run(
                    auth.get_installation_token(mock_http, "stefancyliax/homelab", now=t0 + 1800)
                )
                self.assertEqual(token2, "ghs_installation_token_1")
                self.assertEqual(mock_http.post.await_count, 1)

                # Inside 2-minute expiry margin: refreshes token reusing cached installation_id
                tok_resp.json.return_value = {
                    "token": "ghs_installation_token_2",
                    "expires_at": "2027-01-01T09:00:00Z",
                }
                token3 = asyncio.run(
                    auth.get_installation_token(mock_http, "stefancyliax/homelab", now=t0 + 3550)
                )
                self.assertEqual(token3, "ghs_installation_token_2")
                self.assertEqual(mock_http.get.await_count, 1)  # did not re-lookup installation
                self.assertEqual(mock_http.post.await_count, 2)

    def test_unconfigured_app_degrades_gracefully(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = worker.GitHubWorker(_make_config(Path(tmp), gh_app_id=None, gh_app_key=None))
            self.assertFalse(gw.app_auth.is_configured())

            mock_resp = MagicMock()
            mock_resp.raise_for_status = MagicMock()
            mock_resp.json = MagicMock(return_value={"id": 1})
            gw.gh_http.post = AsyncMock(return_value=mock_resp)  # type: ignore[method-assign]

            asyncio.run(gw.submit_pr_review(55, "abc123", "APPROVE", "Looks great"))
            posted_json = gw.gh_http.post.call_args.kwargs["json"]
            self.assertEqual(posted_json["event"], "COMMENT")
            self.assertIn("not provisioned yet", posted_json["body"])

            # Check Run is skipped cleanly when App is not configured
            res = asyncio.run(
                gw.create_check_run(
                    "abc123",
                    conclusion="success",
                    title="APPROVE",
                    summary="ok",
                    text="details",
                )
            )
            self.assertIsNone(res)


class ReviewFallbackTests(unittest.TestCase):
    def test_quota_error_retries_once_with_fallback_and_notes_in_review_and_check(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = worker.GitHubWorker(_make_config(Path(tmp)))
            wt = Path(tmp) / "wt"
            wt.mkdir()
            pr_obj = {
                "number": 77,
                "title": "feat: test",
                "html_url": "https://github.com/stefancyliax/homelab/pull/77",
                "user": {"login": "bot-stefancyliax"},
                "head": {"sha": "deadbeef1234", "ref": "agy/issue-77"},
                "base": {"ref": "main"},
            }
            check_report = worker.DeterministicCheckReport(changed_files=["README.md"], results=[])

            gw.run_agy = AsyncMock(  # type: ignore[method-assign]
                side_effect=[
                    RuntimeError("agy exited with 1: HTTP 429 RESOURCE_EXHAUSTED"),
                    worker.AgyResult(
                        response=_review_response(verdict="APPROVE", risk="2/10 — Docs only"),
                        conversation_id=None,
                        status="SUCCESS",
                        raw_stdout="",
                    ),
                ]
            )

            outcome = asyncio.run(
                gw.run_review_stage(
                    workdir=wt,
                    pr_obj=pr_obj,
                    check_report=check_report,
                    linked_issue=77,
                )
            )
            self.assertEqual(gw.run_agy.await_count, 2)
            self.assertEqual(gw.run_agy.await_args_list[0].kwargs["model"], "claude-opus-5-5-high")
            self.assertEqual(gw.run_agy.await_args_list[1].kwargs["model"], "gemini-4-neon-xhigh")
            self.assertEqual(gw.run_agy.await_args_list[0].kwargs["read_only_dirs"], (wt,))
            self.assertEqual(gw.run_agy.await_args_list[1].kwargs["read_only_dirs"], (wt,))
            self.assertTrue(outcome.used_fallback)
            self.assertEqual(outcome.model_used, "gemini-4-neon-xhigh")

            pr_body, conclusion, title, summary, _ = gw._format_review_artifacts(outcome, check_report)
            self.assertEqual(conclusion, "success")
            self.assertIn("gemini-4-neon-xhigh", pr_body)
            self.assertIn("automatic fallback from `claude-opus-5-5-high`", pr_body)
            self.assertIn("gemini-4-neon-xhigh", summary)
            self.assertIn("Model fallback", summary)
            self.assertIn("APPROVE", title)

    def test_non_quota_error_does_not_fallback(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = worker.GitHubWorker(_make_config(Path(tmp)))
            wt = Path(tmp) / "wt"
            wt.mkdir()
            pr_obj = {
                "number": 78,
                "title": "feat: test",
                "html_url": "https://github.com/stefancyliax/homelab/pull/78",
                "user": {"login": "bot-stefancyliax"},
                "head": {"sha": "abc123", "ref": "agy/issue-78"},
                "base": {"ref": "main"},
            }
            check_report = worker.DeterministicCheckReport(changed_files=[], results=[])
            gw.run_agy = AsyncMock(side_effect=RuntimeError("bwrap failed"))  # type: ignore[method-assign]

            with self.assertRaises(RuntimeError):
                asyncio.run(
                    gw.run_review_stage(
                        workdir=wt,
                        pr_obj=pr_obj,
                        check_report=check_report,
                        linked_issue=78,
                    )
                )
            self.assertEqual(gw.run_agy.await_count, 1)


class DeterministicChecksTests(unittest.TestCase):
    def test_runs_nixos_py_compile_bash_n_and_tests(self) -> None:
        with TemporaryDirectory() as tmp:
            wt = Path(tmp) / "wt"
            (wt / "NixOS" / "modules" / "demo").mkdir(parents=True)
            (wt / "NixOS" / "check-nodes.sh").write_text("#!/usr/bin/env bash\nexit 0\n")
            (wt / "NixOS" / "modules" / "demo" / "app.py").write_text("x = 1\n")
            (wt / "NixOS" / "modules" / "demo" / "test_app.py").write_text("import unittest\n")
            (wt / "scripts").mkdir(parents=True)
            (wt / "scripts" / "run.sh").write_text("#!/usr/bin/env bash\necho ok\n")

            gw = worker.GitHubWorker(_make_config(Path(tmp)))
            gw.get_changed_files = AsyncMock(  # type: ignore[method-assign]
                return_value=[
                    "NixOS/modules/demo/app.py",
                    "scripts/run.sh",
                ]
            )
            commands_run: list[list[str]] = []

            async def _fake_subproc(cmd: list[str], *, cwd: Path, timeout: float = 0.0) -> tuple[int, str, str]:
                commands_run.append(cmd)
                return 0, "ok", ""

            gw.run_subprocess = AsyncMock(side_effect=_fake_subproc)  # type: ignore[method-assign]

            report = asyncio.run(gw.run_deterministic_checks(wt))
            self.assertTrue(report.passed)
            names = [step.name for step in report.results]
            self.assertIn("NixOS/check-nodes.sh", names)
            self.assertIn("python3 -m py_compile", names)
            self.assertIn("bash -n scripts/run.sh", names)
            self.assertTrue("pytest" in names or "unittest" in names)

    def test_workflow_guard_blocks_github_workflows_edit(self) -> None:
        with TemporaryDirectory() as tmp:
            wt = Path(tmp) / "wt"
            wt.mkdir()
            gw = worker.GitHubWorker(_make_config(Path(tmp)))
            gw.get_changed_files = AsyncMock(  # type: ignore[method-assign]
                return_value=[".github/workflows/nixos-check.yml"]
            )
            report = asyncio.run(gw.run_deterministic_checks(wt, enforce_workflow_guard=True))
            self.assertFalse(report.passed)
            self.assertEqual(report.results[0].name, "workflow-guard")


class PollOnceTests(unittest.TestCase):
    def _drain_queue(self, gw: worker.GitHubWorker) -> list[worker.Trigger]:
        items: list[worker.Trigger] = []
        while not gw.queue.empty():
            items.append(gw.queue.get_nowait())
        return items

    def test_agy_label_alone_does_not_trigger(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = worker.GitHubWorker(_make_config(Path(tmp)))
            responses: dict[str, Any] = {
                "/repos/stefancyliax/homelab/issues": [
                    {
                        "number": 10,
                        "title": "Labeled issue",
                        "html_url": "https://github.com/stefancyliax/homelab/issues/10",
                        "user": {"login": "stefancyliax"},
                        "labels": [{"name": "agy"}],
                        "assignees": [],
                    }
                ],
                "/repos/stefancyliax/homelab/issues/comments": [],
                "/repos/stefancyliax/homelab/pulls/comments": [],
                "/repos/stefancyliax/homelab/pulls": [],
            }
            gw.gh_get = AsyncMock(side_effect=lambda path, **_kw: responses.get(path))  # type: ignore[method-assign]

            asyncio.run(gw.poll_once())
            self.assertEqual(self._drain_queue(gw), [])

    def test_bot_pr_comments_trigger_without_mention_while_manual_pr_requires_mention(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = worker.GitHubWorker(_make_config(Path(tmp)))
            bot_pr = {
                "number": 60,
                "state": "open",
                "title": "feat: bot PR",
                "html_url": "https://github.com/stefancyliax/homelab/pull/60",
                "user": {"login": "stefancyliax"},
                "assignees": [{"login": "bot-stefancyliax"}],
                "pull_request": {"url": "https://api.github.com/repos/stefancyliax/homelab/pulls/60"},
                "head": {"sha": "sha_bot_1", "ref": "agy/issue-60"},
            }
            manual_pr = {
                "number": 61,
                "state": "open",
                "title": "feat: manual PR",
                "html_url": "https://github.com/stefancyliax/homelab/pull/61",
                "user": {"login": "bot-stefancyliax"},
                "assignees": [{"login": "stefancyliax"}],
                "pull_request": {"url": "https://api.github.com/repos/stefancyliax/homelab/pulls/61"},
                "head": {"sha": "sha_manual_1", "ref": "stefan/manual"},
            }
            # Pre-mark both SHAs as already reviewed so we isolate comment trigger assertions
            gw.state.items["pr:60"] = {"pr_number": 60, "last_reviewed_sha": "sha_bot_1"}
            gw.state.items["pr:61"] = {"pr_number": 61, "last_reviewed_sha": "sha_manual_1"}

            responses: dict[str, Any] = {
                "/repos/stefancyliax/homelab/issues": [],
                "/repos/stefancyliax/homelab/issues/60": bot_pr,
                "/repos/stefancyliax/homelab/issues/61": manual_pr,
                "/repos/stefancyliax/homelab/pulls/60": bot_pr,
                "/repos/stefancyliax/homelab/pulls/61": manual_pr,
                "/repos/stefancyliax/homelab/pulls": [bot_pr, manual_pr],
                "/repos/stefancyliax/homelab/issues/comments": [
                    {
                        "id": 701,
                        "body": "Please rename this variable.",
                        "user": {"login": "stefancyliax"},
                        "issue_url": "https://api.github.com/repos/stefancyliax/homelab/issues/60",
                        "html_url": "https://github.com/stefancyliax/homelab/pull/60#issuecomment-701",
                        "created_at": "2027-01-01T10:00:00Z",
                        "updated_at": "2027-01-01T10:00:00Z",
                    },
                    {
                        "id": 702,
                        "body": "Note to myself without mention",
                        "user": {"login": "stefancyliax"},
                        "issue_url": "https://api.github.com/repos/stefancyliax/homelab/issues/61",
                        "html_url": "https://github.com/stefancyliax/homelab/pull/61#issuecomment-702",
                        "created_at": "2027-01-01T10:01:00Z",
                        "updated_at": "2027-01-01T10:01:00Z",
                    },
                ],
                "/repos/stefancyliax/homelab/pulls/comments": [
                    {
                        "id": 801,
                        "body": "Use port 8085 here.",
                        "user": {"login": "stefancyliax"},
                        "pull_request_url": "https://api.github.com/repos/stefancyliax/homelab/pulls/60",
                        "html_url": "https://github.com/stefancyliax/homelab/pull/60#discussion_r801",
                        "path": "NixOS/modules/demo.nix",
                        "line": 42,
                        "created_at": "2027-01-01T10:02:00Z",
                        "updated_at": "2027-01-01T10:02:00Z",
                    },
                    {
                        "id": 802,
                        "body": "Inline self-note without mention",
                        "user": {"login": "stefancyliax"},
                        "pull_request_url": "https://api.github.com/repos/stefancyliax/homelab/pulls/61",
                        "html_url": "https://github.com/stefancyliax/homelab/pull/61#discussion_r802",
                        "path": "README.md",
                        "line": 10,
                        "created_at": "2027-01-01T10:03:00Z",
                        "updated_at": "2027-01-01T10:03:00Z",
                    },
                ],
            }
            gw.gh_get = AsyncMock(side_effect=lambda path, **_kw: responses.get(path))  # type: ignore[method-assign]

            asyncio.run(gw.poll_once())
            triggers = self._drain_queue(gw)
            self.assertEqual(
                [(t.kind, t.number, t.comment_id, t.is_bot_pr) for t in triggers],
                [
                    ("pr_comment", 60, 701, True),
                    ("pr_review_comment", 60, 801, True),
                ],
            )

            # Adding @bot-stefancyliax on manual PR comment 702 and inline 802 SHOULD trigger
            gw.enqueued_ids.clear()
            responses["/repos/stefancyliax/homelab/issues/comments"] = [
                {
                    "id": 702,
                    "body": "@bot-stefancyliax please apply this fix",
                    "user": {"login": "stefancyliax"},
                    "issue_url": "https://api.github.com/repos/stefancyliax/homelab/issues/61",
                    "html_url": "https://github.com/stefancyliax/homelab/pull/61#issuecomment-702",
                    "created_at": "2027-01-01T10:01:00Z",
                    "updated_at": "2027-01-01T10:05:00Z",
                }
            ]
            responses["/repos/stefancyliax/homelab/pulls/comments"] = [
                {
                    "id": 802,
                    "body": "@bot-stefancyliax fix typo here",
                    "user": {"login": "stefancyliax"},
                    "pull_request_url": "https://api.github.com/repos/stefancyliax/homelab/pulls/61",
                    "html_url": "https://github.com/stefancyliax/homelab/pull/61#discussion_r802",
                    "path": "README.md",
                    "line": 10,
                    "created_at": "2027-01-01T10:03:00Z",
                    "updated_at": "2027-01-01T10:06:00Z",
                }
            ]
            asyncio.run(gw.poll_once())
            triggers2 = self._drain_queue(gw)
            self.assertEqual(
                [(t.kind, t.number, t.comment_id, t.is_bot_pr) for t in triggers2],
                [
                    ("pr_comment", 61, 702, False),
                    ("pr_review_comment", 61, 802, False),
                ],
            )

    def test_head_sha_polling_triggers_review_once_per_commit(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = worker.GitHubWorker(_make_config(Path(tmp)))
            pr_v1 = {
                "number": 70,
                "state": "open",
                "title": "docs: update guide",
                "html_url": "https://github.com/stefancyliax/homelab/pull/70",
                "user": {"login": "stefancyliax"},
                "head": {"sha": "commit_sha_1", "ref": "docs/update"},
            }
            responses: dict[str, Any] = {
                "/repos/stefancyliax/homelab/issues": [],
                "/repos/stefancyliax/homelab/issues/comments": [],
                "/repos/stefancyliax/homelab/pulls/comments": [],
                "/repos/stefancyliax/homelab/pulls": [pr_v1],
            }
            gw.gh_get = AsyncMock(side_effect=lambda path, **_kw: responses.get(path))  # type: ignore[method-assign]

            # Poll 1: new SHA triggers pr_commit_review
            asyncio.run(gw.poll_once())
            triggers = self._drain_queue(gw)
            self.assertEqual(len(triggers), 1)
            self.assertEqual(triggers[0].kind, "pr_commit_review")
            self.assertEqual(triggers[0].head_sha, "commit_sha_1")
            self.assertFalse(triggers[0].is_bot_pr)

            # Mark commit_sha_1 reviewed; Poll 2 with same SHA must NOT re-trigger
            gw.state.mark_processed(triggers[0].trigger_id)
            gw.state.items["pr:70"] = {"pr_number": 70, "last_reviewed_sha": "commit_sha_1"}
            gw.enqueued_ids.clear()
            asyncio.run(gw.poll_once())
            self.assertEqual(self._drain_queue(gw), [])

            # Push commit_sha_2; Poll 3 MUST trigger new pr_commit_review
            responses["/repos/stefancyliax/homelab/pulls"] = [
                dict(pr_v1, head={"sha": "commit_sha_2", "ref": "docs/update"})
            ]
            asyncio.run(gw.poll_once())
            triggers3 = self._drain_queue(gw)
            self.assertEqual(len(triggers3), 1)
            self.assertEqual(triggers3[0].head_sha, "commit_sha_2")

    def test_assigning_bot_to_open_pr_enqueues_pr_assigned_immediately(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = worker.GitHubWorker(_make_config(Path(tmp)))
            manual_pr = {
                "number": 31,
                "state": "open",
                "title": "docs: rewrite documentation",
                "html_url": "https://github.com/stefancyliax/homelab/pull/31",
                "user": {"login": "stefancyliax"},
                "assignees": [{"login": "bot-stefancyliax"}],
                "pull_request": {"url": "https://api.github.com/repos/stefancyliax/homelab/pulls/31"},
                "head": {"sha": "sha_pr31", "ref": "claude/stoic-panini"},
            }
            responses: dict[str, Any] = {
                "/repos/stefancyliax/homelab/issues": [manual_pr],
                "/repos/stefancyliax/homelab/issues/31/events": [
                    {
                        "id": 9931,
                        "event": "assigned",
                        "assigner": {"login": "stefancyliax"},
                        "assignee": {"login": "bot-stefancyliax"},
                    }
                ],
                "/repos/stefancyliax/homelab/issues/comments": [],
                "/repos/stefancyliax/homelab/pulls/comments": [],
                "/repos/stefancyliax/homelab/pulls": [manual_pr],
            }
            gw.gh_get = AsyncMock(side_effect=lambda path, **_kw: responses.get(path))  # type: ignore[method-assign]

            asyncio.run(gw.poll_once())
            triggers = self._drain_queue(gw)
            self.assertEqual(len(triggers), 1)
            self.assertEqual(triggers[0].kind, "pr_assigned")
            self.assertEqual(triggers[0].number, 31)
            self.assertTrue(triggers[0].is_pr)
            self.assertTrue(triggers[0].is_bot_pr)
            self.assertEqual(triggers[0].trigger_id, "event:9931")


class ProcessTriggerTests(unittest.TestCase):
    def _setup_worker(self, tmp: str, *, max_fix_loops: int = 3) -> worker.GitHubWorker:
        gw = worker.GitHubWorker(_make_config(Path(tmp), max_fix_loops=max_fix_loops))
        gw.add_reaction = AsyncMock()  # type: ignore[method-assign]
        gw.set_issue_status = AsyncMock()  # type: ignore[method-assign]
        gw.set_pr_assignees = AsyncMock()  # type: ignore[method-assign]
        gw.convert_pr_to_draft = AsyncMock()  # type: ignore[method-assign]
        gw.post_issue_comment = AsyncMock()  # type: ignore[method-assign]
        gw.send_matrix_message = AsyncMock()  # type: ignore[method-assign]
        gw.refresh_repo_readonly_safe = AsyncMock()  # type: ignore[method-assign]
        gw.submit_pr_review = AsyncMock()  # type: ignore[method-assign]
        gw.create_check_run = AsyncMock()  # type: ignore[method-assign]
        return gw

    def test_assigned_issue_spec_gate_stops_before_worktree_when_entropy_positive(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = self._setup_worker(tmp)
            gw.ensure_worktree = AsyncMock()  # type: ignore[method-assign]
            gw.gh_get = AsyncMock(return_value={"body": "**Entropy:** 4/10 — Open decisions"})  # type: ignore[method-assign]
            gw.run_agy = AsyncMock(  # type: ignore[method-assign]
                return_value=worker.AgyResult(
                    response=(
                        "Posted clarifying questions.\n"
                        "STATUS: NEEDS_CLARIFICATION\n"
                        "ENTROPY: 4/10 — Open decisions\n"
                        "SUMMARY: Rückfragen offen."
                    ),
                    conversation_id="conv-spec-1",
                    status="SUCCESS",
                    raw_stdout="",
                )
            )

            trig = worker.Trigger(
                trigger_id="event:9001",
                kind="issue_assigned",
                number=12,
                is_pr=False,
                title="Deploy service X",
                html_url="https://github.com/stefancyliax/homelab/issues/12",
                is_assigned=True,
                current_status="Todo",
            )
            asyncio.run(gw.process_trigger(trig))

            gw.ensure_worktree.assert_not_awaited()
            gw.send_matrix_message.assert_not_awaited()
            self.assertEqual(gw.run_agy.await_args.kwargs["model"], "gemini-4-neon-high")
            self.assertEqual(gw.run_agy.await_args.kwargs["read_only_dirs"], (gw.config.repo_dir,))
            self.assertEqual(
                [c.args for c in gw.set_issue_status.await_args_list],
                [(12, worker.STATUS_IN_PROGRESS), (12, worker.STATUS_DRAFT)],
            )

    def test_staged_pipeline_spec_impl_checks_review_and_fix_loop_recovery(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = self._setup_worker(tmp, max_fix_loops=3)
            wt = Path(tmp) / "wt"
            wt.mkdir()
            gw.ensure_worktree = AsyncMock(return_value=(wt, "agy/issue-12-test"))  # type: ignore[method-assign]
            gw.gh_get = AsyncMock(return_value={"body": "**Entropy:** 0/10 — Ready"})  # type: ignore[method-assign]
            gw.find_open_pr_for_branch = AsyncMock(  # type: ignore[method-assign]
                side_effect=[
                    {
                        "number": 55,
                        "title": "feat: deploy service X",
                        "html_url": "https://github.com/stefancyliax/homelab/pull/55",
                        "user": {"login": "bot-stefancyliax"},
                        "head": {"sha": "sha_attempt_1", "ref": "agy/issue-12-test"},
                        "base": {"ref": "main"},
                    },
                    {
                        "number": 55,
                        "title": "feat: deploy service X",
                        "html_url": "https://github.com/stefancyliax/homelab/pull/55",
                        "user": {"login": "bot-stefancyliax"},
                        "head": {"sha": "sha_attempt_2", "ref": "agy/issue-12-test"},
                        "base": {"ref": "main"},
                    },
                ]
            )
            gw.run_deterministic_checks = AsyncMock(  # type: ignore[method-assign]
                return_value=worker.DeterministicCheckReport(
                    changed_files=["NixOS/modules/demo.nix"],
                    results=[
                        worker.CheckStepResult(
                            name="NixOS/check-nodes.sh",
                            command="bash ./NixOS/check-nodes.sh",
                            passed=True,
                            returncode=0,
                            output="All nodes evaluate.",
                        )
                    ],
                )
            )
            gw.run_agy = AsyncMock(  # type: ignore[method-assign]
                side_effect=[
                    # 1. Spec agent -> READY_FOR_IMPL
                    worker.AgyResult(
                        response="STATUS: READY_FOR_IMPL\nENTROPY: 0/10 — Ready\nSUMMARY: Bereit.",
                        conversation_id="conv-spec-1",
                        status="SUCCESS",
                        raw_stdout="",
                    ),
                    # 2. Implementation agent -> opens PR
                    worker.AgyResult(
                        response=(
                            "STATUS: PR_OPENED\n"
                            "PR_URL: https://github.com/stefancyliax/homelab/pull/55\n"
                            "ENTROPY: 0/10 — Done\n"
                            "RISK: 4/10 — New module\n"
                            "SUMMARY: PR erstellt."
                        ),
                        conversation_id="conv-impl-1",
                        status="SUCCESS",
                        raw_stdout="",
                    ),
                    # 3. Review & Risk agent -> REQUEST_CHANGES
                    worker.AgyResult(
                        response=_review_response(
                            verdict="REQUEST_CHANGES",
                            risk="5/10 — Missing docs update",
                            body="### Blocking Findings\n1. Update `docs/architecture.md`.",
                        ),
                        conversation_id=None,
                        status="SUCCESS",
                        raw_stdout="",
                    ),
                    # 4. Implementation fix loop 1
                    worker.AgyResult(
                        response=(
                            "STATUS: PR_UPDATED\n"
                            "PR_URL: https://github.com/stefancyliax/homelab/pull/55\n"
                            "ENTROPY: 0/10 — Fixed\n"
                            "RISK: 4/10 — Updated docs\n"
                            "SUMMARY: Doku ergänzt."
                        ),
                        conversation_id="conv-impl-1",
                        status="SUCCESS",
                        raw_stdout="",
                    ),
                    # 5. Review & Risk agent -> APPROVE
                    worker.AgyResult(
                        response=_review_response(
                            verdict="APPROVE",
                            risk="4/10 — Clean isolated module",
                            summary_de="PR #55 wurde geprüft und freigegeben.",
                        ),
                        conversation_id=None,
                        status="SUCCESS",
                        raw_stdout="",
                    ),
                ]
            )

            trig = worker.Trigger(
                trigger_id="event:9010",
                kind="issue_assigned",
                number=12,
                is_pr=False,
                title="Deploy service X",
                html_url="https://github.com/stefancyliax/homelab/issues/12",
                is_assigned=True,
                current_status="Todo",
            )
            asyncio.run(gw.process_trigger(trig))

            self.assertEqual(gw.run_agy.await_count, 5)
            # Check per-stage models and bwrap usage
            self.assertEqual(gw.run_agy.await_args_list[0].kwargs["model"], "gemini-4-neon-high")
            self.assertEqual(gw.run_agy.await_args_list[0].kwargs["read_only_dirs"], (gw.config.repo_dir,))
            self.assertEqual(gw.run_agy.await_args_list[1].kwargs["model"], "gemini-4-neon-high")
            self.assertEqual(gw.run_agy.await_args_list[1].kwargs["read_only_dirs"], ())
            self.assertEqual(gw.run_agy.await_args_list[2].kwargs["model"], "claude-opus-5-5-high")
            self.assertEqual(gw.run_agy.await_args_list[2].kwargs["read_only_dirs"], (wt,))
            self.assertEqual(gw.run_agy.await_args_list[3].kwargs["model"], "gemini-4-neon-high")
            self.assertEqual(gw.run_agy.await_args_list[4].kwargs["model"], "claude-opus-5-5-high")
            self.assertEqual(gw.run_agy.await_args_list[4].kwargs["read_only_dirs"], (wt,))

            self.assertEqual(gw.submit_pr_review.await_count, 2)
            self.assertEqual(gw.submit_pr_review.await_args_list[0].args[2], "REQUEST_CHANGES")
            self.assertEqual(gw.submit_pr_review.await_args_list[1].args[2], "APPROVE")
            self.assertEqual(gw.create_check_run.await_count, 2)
            self.assertEqual(gw.create_check_run.await_args_list[0].kwargs["conclusion"], "failure")
            self.assertEqual(gw.create_check_run.await_args_list[1].kwargs["conclusion"], "success")
            self.assertEqual(gw.state.items["issue:12"]["last_reviewed_sha"], "sha_attempt_2")
            self.assertEqual(gw.state.items["issue:12"]["fix_loops_used"], 1)
            gw.send_matrix_message.assert_awaited_once()
            gw.set_pr_assignees.assert_awaited_once_with(55, ["bot-stefancyliax"])
            self.assertEqual(
                [c.args for c in gw.set_issue_status.await_args_list],
                [(12, worker.STATUS_IN_PROGRESS), (12, worker.STATUS_IN_REVIEW)],
            )

    def test_fix_loop_cap_escalates_after_max_fix_loops(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = self._setup_worker(tmp, max_fix_loops=2)
            wt = Path(tmp) / "wt"
            wt.mkdir()
            gw.ensure_worktree = AsyncMock(return_value=(wt, "agy/issue-99"))  # type: ignore[method-assign]
            pr_obj = {
                "number": 99,
                "state": "open",
                "title": "feat: stub",
                "html_url": "https://github.com/stefancyliax/homelab/pull/99",
                "user": {"login": "stefancyliax"},
                "assignees": [{"login": "bot-stefancyliax"}],
                "head": {"sha": "sha_stuck", "ref": "agy/issue-99"},
                "base": {"ref": "main"},
            }
            gw.gh_get = AsyncMock(return_value=pr_obj)  # type: ignore[method-assign]
            gw.run_deterministic_checks = AsyncMock(  # type: ignore[method-assign]
                return_value=worker.DeterministicCheckReport(changed_files=[], results=[])
            )
            # 1 review + 1 fix + 1 review + 1 fix + 1 final review (total 3 reviews, 2 fixes) -> escalate
            gw.run_agy = AsyncMock(  # type: ignore[method-assign]
                side_effect=[
                    worker.AgyResult(_review_response(verdict="REQUEST_CHANGES"), None, "SUCCESS", ""),
                    worker.AgyResult("STATUS: PR_UPDATED", "conv-impl", "SUCCESS", ""),
                    worker.AgyResult(_review_response(verdict="REQUEST_CHANGES"), None, "SUCCESS", ""),
                    worker.AgyResult("STATUS: PR_UPDATED", "conv-impl", "SUCCESS", ""),
                    worker.AgyResult(_review_response(verdict="REQUEST_CHANGES"), None, "SUCCESS", ""),
                ]
            )

            trig = worker.Trigger(
                trigger_id="pr_commit:99:sha_stuck",
                kind="pr_commit_review",
                number=99,
                is_pr=True,
                title="feat: stub",
                html_url="https://github.com/stefancyliax/homelab/pull/99",
                is_bot_pr=True,
                head_sha="sha_stuck",
                head_ref="agy/issue-99",
            )
            asyncio.run(gw.process_trigger(trig))

            self.assertEqual(gw.run_agy.await_count, 5)
            self.assertEqual(gw.submit_pr_review.await_count, 3)
            gw.set_pr_assignees.assert_awaited_once_with(99, ["stefancyliax"])
            gw.post_issue_comment.assert_awaited_once()
            escalation_body = gw.post_issue_comment.await_args.args[1]
            self.assertIn("@stefancyliax", escalation_body)
            self.assertIn("2/2", escalation_body)
            gw.send_matrix_message.assert_awaited_once()

    def test_manual_pr_commit_review_does_not_auto_fix_on_request_changes(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = self._setup_worker(tmp, max_fix_loops=3)
            wt = Path(tmp) / "wt"
            wt.mkdir()
            gw.ensure_worktree = AsyncMock(return_value=(wt, "stefan/manual"))  # type: ignore[method-assign]
            pr_obj = {
                "number": 105,
                "state": "open",
                "title": "docs: manual edit",
                "html_url": "https://github.com/stefancyliax/homelab/pull/105",
                "user": {"login": "stefancyliax"},
                "head": {"sha": "sha_manual_9", "ref": "stefan/manual"},
                "base": {"ref": "main"},
            }
            gw.gh_get = AsyncMock(return_value=pr_obj)  # type: ignore[method-assign]
            gw.run_deterministic_checks = AsyncMock(  # type: ignore[method-assign]
                return_value=worker.DeterministicCheckReport(changed_files=["README.md"], results=[])
            )
            gw.run_agy = AsyncMock(  # type: ignore[method-assign]
                return_value=worker.AgyResult(
                    _review_response(verdict="REQUEST_CHANGES", risk="2/10 — Style issue"),
                    None,
                    "SUCCESS",
                    "",
                )
            )

            trig = worker.Trigger(
                trigger_id="pr_commit:105:sha_manual_9",
                kind="pr_commit_review",
                number=105,
                is_pr=True,
                title="docs: manual edit",
                html_url="https://github.com/stefancyliax/homelab/pull/105",
                is_bot_pr=False,
                head_sha="sha_manual_9",
                head_ref="stefan/manual",
            )
            asyncio.run(gw.process_trigger(trig))

            # Only one Review & Risk call; no Implementation fix loops on manual PR
            self.assertEqual(gw.run_agy.await_count, 1)
            self.assertEqual(gw.run_agy.await_args.kwargs["model"], "claude-opus-5-5-high")
            gw.submit_pr_review.assert_awaited_once()
            gw.create_check_run.assert_awaited_once()
            gw.post_issue_comment.assert_not_awaited()
            gw.send_matrix_message.assert_not_awaited()
            self.assertEqual(gw.state.items["pr:105"]["last_reviewed_sha"], "sha_manual_9")

    def test_mention_only_spec_sets_todo_or_draft_without_worktree(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = self._setup_worker(tmp)
            gw.ensure_worktree = AsyncMock()  # type: ignore[method-assign]
            gw.run_agy = AsyncMock(  # type: ignore[method-assign]
                return_value=worker.AgyResult(
                    response="STATUS: ISSUE_UPDATED\nENTROPY: 0/10 — Ready\nSUMMARY: Issue aktualisiert.",
                    conversation_id="conv-spec-20",
                    status="SUCCESS",
                    raw_stdout="",
                )
            )
            trig = worker.Trigger(
                trigger_id="issue_comment:601",
                kind="issue_mention_update",
                number=20,
                is_pr=False,
                title="Idea",
                html_url="https://github.com/stefancyliax/homelab/issues/20",
                is_assigned=False,
                current_status="Backlog",
                comment_id=601,
                comment_body="@bot-stefancyliax use vault",
            )
            asyncio.run(gw.process_trigger(trig))

            gw.ensure_worktree.assert_not_awaited()
            gw.send_matrix_message.assert_not_awaited()
            gw.set_issue_status.assert_awaited_once_with(20, worker.STATUS_TODO)
            self.assertEqual(gw.state.items["issue:20"]["spec_conversation_id"], "conv-spec-20")

    def test_deterministic_check_failure_feeds_back_and_escalates_at_cap(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = self._setup_worker(tmp, max_fix_loops=1)
            wt = Path(tmp) / "wt"
            wt.mkdir()
            gw.ensure_worktree = AsyncMock(return_value=(wt, "agy/issue-44"))  # type: ignore[method-assign]
            gw.find_open_pr_for_branch = AsyncMock(  # type: ignore[method-assign]
                return_value={
                    "number": 44,
                    "title": "fix: broken check",
                    "html_url": "https://github.com/stefancyliax/homelab/pull/44",
                    "user": {"login": "bot-stefancyliax"},
                    "head": {"sha": "sha_bad", "ref": "agy/issue-44"},
                    "base": {"ref": "main"},
                }
            )
            gw.gh_get = AsyncMock(  # type: ignore[method-assign]
                return_value={
                    "number": 44,
                    "title": "fix: broken check",
                    "html_url": "https://github.com/stefancyliax/homelab/pull/44",
                    "user": {"login": "bot-stefancyliax"},
                    "head": {"sha": "sha_bad", "ref": "agy/issue-44"},
                    "base": {"ref": "main"},
                }
            )
            gw.run_deterministic_checks = AsyncMock(  # type: ignore[method-assign]
                return_value=worker.DeterministicCheckReport(
                    changed_files=["NixOS/modules/broken.nix"],
                    results=[
                        worker.CheckStepResult(
                            name="NixOS/check-nodes.sh",
                            command="bash ./NixOS/check-nodes.sh",
                            passed=False,
                            returncode=1,
                            output="error: undefined variable foo",
                        )
                    ],
                )
            )
            gw.run_agy = AsyncMock(  # type: ignore[method-assign]
                return_value=worker.AgyResult("STATUS: PR_UPDATED", "conv-impl-44", "SUCCESS", "")
            )

            trig = worker.Trigger(
                trigger_id="pr_comment:440",
                kind="pr_comment",
                number=44,
                is_pr=True,
                title="fix: broken check",
                html_url="https://github.com/stefancyliax/homelab/pull/44",
                is_bot_pr=True,
                comment_id=440,
                comment_body="Please update the option.",
            )
            asyncio.run(gw.process_trigger(trig))

            # 1 initial impl + 1 check_fix loop -> escalate without calling Review & Risk
            self.assertEqual(gw.run_agy.await_count, 2)
            gw.submit_pr_review.assert_not_awaited()
            gw.create_check_run.assert_awaited_once()
            self.assertEqual(gw.create_check_run.await_args.kwargs["conclusion"], "failure")
            gw.post_issue_comment.assert_awaited_once()
            self.assertIn("@stefancyliax", gw.post_issue_comment.await_args.args[1])
            gw.send_matrix_message.assert_awaited_once()

    def test_assigned_issue_failure_restores_previous_status(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = self._setup_worker(tmp)
            gw.refresh_repo_readonly_safe = AsyncMock(side_effect=RuntimeError("git fetch failed"))  # type: ignore[method-assign]
            trig = worker.Trigger(
                trigger_id="event:9002",
                kind="issue_assigned",
                number=14,
                is_pr=False,
                title="Broken run",
                html_url="https://github.com/stefancyliax/homelab/issues/14",
                is_assigned=True,
                current_status="Todo",
            )
            asyncio.run(gw.process_trigger(trig))
            self.assertEqual(
                [c.args for c in gw.set_issue_status.await_args_list],
                [(14, worker.STATUS_IN_PROGRESS), (14, "Todo")],
            )
            self.assertNotIn(14, gw.processing_issues)
            gw.add_reaction.assert_any_await(trig, "confused")
            gw.send_matrix_message.assert_awaited_once()

    def test_pr_clarification_does_not_notify_matrix_while_pr_update_does(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = self._setup_worker(tmp)
            wt = Path(tmp) / "wt"
            wt.mkdir()
            gw.ensure_worktree = AsyncMock(return_value=(wt, "agy/issue-12-test"))  # type: ignore[method-assign]
            pr_obj = {
                "number": 55,
                "title": "feat: deploy service X",
                "html_url": "https://github.com/stefancyliax/homelab/pull/55",
                "body": "**Entropy:** 0/10\n**Risk:** 3/10 — Isolated service",
                "head": {"sha": "sha55_update"},
                "base": {"ref": "main"},
                "user": {"login": "bot-stefancyliax"},
            }
            gw.gh_get = AsyncMock(return_value=pr_obj)  # type: ignore[method-assign]
            gw.find_open_pr_for_branch = AsyncMock(return_value=pr_obj)  # type: ignore[method-assign]
            gw.run_deterministic_checks = AsyncMock(  # type: ignore[method-assign]
                return_value=worker.DeterministicCheckReport(changed_files=[], results=[])
            )
            gw.run_agy = AsyncMock(  # type: ignore[method-assign]
                return_value=worker.AgyResult(
                    response=(
                        "Asked clarifying question on PR.\n"
                        "STATUS: NEEDS_CLARIFICATION\n"
                        "PR_URL: https://github.com/stefancyliax/homelab/pull/55\n"
                        "ENTROPY: 2/10 — Port choice unclear\n"
                        "RISK: N/A\n"
                        "SUMMARY: Rückfrage im PR gestellt."
                    ),
                    conversation_id="conv-pr-1",
                    status="SUCCESS",
                    raw_stdout="",
                )
            )

            trig = worker.Trigger(
                trigger_id="pr_comment:700",
                kind="pr_comment",
                number=55,
                is_pr=True,
                title="feat: deploy service X",
                html_url="https://github.com/stefancyliax/homelab/pull/55",
                comment_id=700,
                comment_body="@bot-stefancyliax change the port",
                is_bot_pr=True,
            )
            asyncio.run(gw.process_trigger(trig))

            gw.send_matrix_message.assert_not_awaited()
            for call in gw.add_reaction.await_args_list:
                self.assertNotEqual(call.args[1], "rocket")

            # Follow-up answer applies changes, runs review, and notifies Matrix
            gw.run_agy = AsyncMock(  # type: ignore[method-assign]
                side_effect=[
                    worker.AgyResult(
                        response=(
                            "Updated port.\n"
                            "STATUS: PR_UPDATED\n"
                            "PR_URL: https://github.com/stefancyliax/homelab/pull/55\n"
                            "ENTROPY: 0/10 — Updated\n"
                            "RISK: 3/10 — Isolated service\n"
                            "SUMMARY: Port in PR #55 aktualisiert."
                        ),
                        conversation_id="conv-pr-1",
                        status="SUCCESS",
                        raw_stdout="",
                    ),
                    worker.AgyResult(
                        response=_review_response(
                            verdict="APPROVE",
                            risk="3/10 — Isolated service",
                            summary_de="Port in PR #55 aktualisiert.",
                        ),
                        conversation_id=None,
                        status="SUCCESS",
                        raw_stdout="",
                    ),
                ]
            )
            trig2 = worker.Trigger(
                trigger_id="pr_comment:701",
                kind="pr_comment",
                number=55,
                is_pr=True,
                title="feat: deploy service X",
                html_url="https://github.com/stefancyliax/homelab/pull/55",
                comment_id=701,
                comment_body="@bot-stefancyliax use 8085",
                is_bot_pr=True,
            )
            asyncio.run(gw.process_trigger(trig2))
            gw.add_reaction.assert_any_await(trig2, "rocket")
            gw.send_matrix_message.assert_awaited_once()

    def test_pr_needs_user_action_assigns_actor_converts_non_draft_and_notifies_matrix(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = self._setup_worker(tmp)
            wt = Path(tmp) / "wt"
            wt.mkdir()
            gw.ensure_worktree = AsyncMock(return_value=(wt, "agy/issue-55-ssh"))  # type: ignore[method-assign]
            gw.gh_get = AsyncMock(return_value={"body": "**Entropy:** 0/10 — Ready"})  # type: ignore[method-assign]
            gw.find_open_pr_for_branch = AsyncMock(  # type: ignore[method-assign]
                return_value={
                    "number": 58,
                    "node_id": "PR_kwDO_test58",
                    "draft": False,
                    "title": "feat(nixos): enable SSH access",
                    "html_url": "https://github.com/stefancyliax/homelab/pull/58",
                    "body": "**Entropy:** 0/10\n**Risk:** 9/10 — Modifies common.nix",
                    "head": {"sha": "sha58_ssh"},
                    "base": {"ref": "main"},
                    "user": {"login": "bot-stefancyliax"},
                }
            )
            gw.run_deterministic_checks = AsyncMock(  # type: ignore[method-assign]
                return_value=worker.DeterministicCheckReport(changed_files=[], results=[])
            )
            gw.run_agy = AsyncMock(  # type: ignore[method-assign]
                side_effect=[
                    worker.AgyResult(
                        response="STATUS: READY_FOR_IMPL\nENTROPY: 0/10 — Ready\nSUMMARY: Bereit.",
                        conversation_id="conv-spec-55",
                        status="SUCCESS",
                        raw_stdout="",
                    ),
                    worker.AgyResult(
                        response=(
                            "Opened Draft PR awaiting SSH keys.\n"
                            "STATUS: PR_NEEDS_USER_ACTION\n"
                            "PR_URL: https://github.com/stefancyliax/homelab/pull/58\n"
                            "ENTROPY: 0/10 — Implemented, awaiting SSH keys\n"
                            "RISK: 9/10 — Modifies common.nix\n"
                            "SUMMARY: PR #58 braucht noch die SSH-Keys."
                        ),
                        conversation_id="conv-work-55",
                        status="SUCCESS",
                        raw_stdout="",
                    ),
                    worker.AgyResult(
                        response=_review_response(
                            verdict="APPROVE",
                            risk="9/10 — Modifies common.nix",
                            summary_de="Review bestanden.",
                        ),
                        conversation_id=None,
                        status="SUCCESS",
                        raw_stdout="",
                    ),
                ]
            )

            trig = worker.Trigger(
                trigger_id="event:9055",
                kind="issue_assigned",
                number=55,
                is_pr=False,
                title="Enable SSH access",
                html_url="https://github.com/stefancyliax/homelab/issues/55",
                is_assigned=True,
                current_status="Todo",
            )
            asyncio.run(gw.process_trigger(trig))

            self.assertEqual(
                [c.args for c in gw.set_issue_status.await_args_list],
                [(55, worker.STATUS_IN_PROGRESS), (55, worker.STATUS_IN_REVIEW)],
            )
            gw.set_pr_assignees.assert_awaited_once_with(58, ["stefancyliax"])
            gw.convert_pr_to_draft.assert_awaited_once_with("PR_kwDO_test58")
            gw.add_reaction.assert_any_await(trig, "+1")
            gw.post_issue_comment.assert_awaited_once()
            self.assertIn("Draft PR opened", gw.post_issue_comment.await_args.args[1])
            gw.send_matrix_message.assert_awaited_once()
            self.assertIn("PR braucht deine Zuarbeit", gw.send_matrix_message.await_args.args[0])

    def test_pr_needs_user_action_keeps_existing_draft_without_graphql_convert(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = self._setup_worker(tmp)
            wt = Path(tmp) / "wt"
            wt.mkdir()
            gw.ensure_worktree = AsyncMock(return_value=(wt, "agy/issue-56-secret"))  # type: ignore[method-assign]
            gw.gh_get = AsyncMock(return_value={"body": "**Entropy:** 0/10 — Ready"})  # type: ignore[method-assign]
            gw.find_open_pr_for_branch = AsyncMock(  # type: ignore[method-assign]
                return_value={
                    "number": 59,
                    "node_id": "PR_kwDO_test59",
                    "draft": True,
                    "title": "feat: add secret",
                    "html_url": "https://github.com/stefancyliax/homelab/pull/59",
                    "body": "**Entropy:** 0/10\n**Risk:** 4/10 — New secret",
                    "head": {"sha": "sha59_secret"},
                    "base": {"ref": "main"},
                    "user": {"login": "bot-stefancyliax"},
                }
            )
            gw.run_deterministic_checks = AsyncMock(  # type: ignore[method-assign]
                return_value=worker.DeterministicCheckReport(changed_files=[], results=[])
            )
            gw.run_agy = AsyncMock(  # type: ignore[method-assign]
                side_effect=[
                    worker.AgyResult(
                        response="STATUS: READY_FOR_IMPL\nENTROPY: 0/10 — Ready\nSUMMARY: Bereit.",
                        conversation_id="conv-spec-56",
                        status="SUCCESS",
                        raw_stdout="",
                    ),
                    worker.AgyResult(
                        response=(
                            "Draft PR opened.\n"
                            "STATUS: PR_NEEDS_USER_ACTION\n"
                            "PR_URL: https://github.com/stefancyliax/homelab/pull/59\n"
                            "ENTROPY: 0/10 — Implemented, awaiting Agenix secret\n"
                            "RISK: 4/10 — New secret\n"
                            "SUMMARY: PR #59 wartet auf das Agenix-Secret."
                        ),
                        conversation_id="conv-work-56",
                        status="SUCCESS",
                        raw_stdout="",
                    ),
                    worker.AgyResult(
                        response=_review_response(
                            verdict="APPROVE",
                            risk="4/10 — New secret",
                            summary_de="Review bestanden.",
                        ),
                        conversation_id=None,
                        status="SUCCESS",
                        raw_stdout="",
                    ),
                ]
            )

            trig = worker.Trigger(
                trigger_id="event:9056",
                kind="issue_assigned",
                number=56,
                is_pr=False,
                title="Add secret",
                html_url="https://github.com/stefancyliax/homelab/issues/56",
                is_assigned=True,
                current_status="Todo",
            )
            asyncio.run(gw.process_trigger(trig))

            gw.set_pr_assignees.assert_awaited_once_with(59, ["stefancyliax"])
            gw.convert_pr_to_draft.assert_not_awaited()
            gw.add_reaction.assert_any_await(trig, "+1")
            gw.send_matrix_message.assert_awaited_once()


class ManualStepsLabelTests(unittest.TestCase):
    def test_pr_requires_manual_steps_parsing_cases(self) -> None:
        # Positive cases: substantive manual steps, reboot notices, CRLF, subheadings
        positive_bodies = [
            "## Summary\n- Added SSO.\n\n## Manual Steps\n1. Run `authelia crypto hash`.\n",
            "## Summary\r\n- Flake bump.\r\n\r\n## Operational Notes / Manual Steps\r\n- **Plan rolling reboots:** Reboot all nodes after `Comin` deploys kernel `6.18.71`.\r\n",
            "## Operational Notes / Manual Steps\n- Kernel bump: nodes will have a pending reboot after Comin deploys.\n",
            "## Manual Steps:\n### Pre-merge\nNone.\n### Post-merge\n- Run `sudo systemctl restart foo`.\n",
            "## Manual Steps\n```bash\nsudo tailscale up --advertise-routes=10.1.23.0/24\n```\n",
            "## Manual Steps\n- No manual steps before merge; reboot `infra-node` after deploy.\n",
            "### Manual Steps\n- [ ] Encrypt `secrets/demo.age` with `Agenix`.\n",
        ]
        for body in positive_bodies:
            with self.subTest(body=body):
                self.assertTrue(worker.pr_requires_manual_steps(body))

        # Negative cases: missing heading, empty section, placeholders, template hints, fenced examples
        negative_bodies = [
            "",
            None,
            "## Summary\n- Verified kernel reboot on `canary-node`.\n\n## Verification\n- All tests pass.\n",
            "## Manual Steps\n",
            "## Manual Steps\n\n## Verification\n- Passed.\n",
            "## Operational Notes / Manual Steps\n- None required.\n",
            "## Operational Notes / Manual Steps\nNone.\n",
            "## Manual Steps\n- N/A\n",
            "## Manual Steps\n- **None required.**\n",
            "## Manual Steps\n*(Include only when needed. Separate pre-merge PR branch additions from post-merge host steps.)*\n",
            "## Operational Notes / Manual Steps\n- <Reboots expected, `gpu-worker` uncached CUDA compile notice, or \"None required.\">\n",
            "## Manual Steps\n<!-- No manual steps required -->\n",
            "## Manual Steps\n### Pre-merge\nNone.\n### Post-merge\nNo manual steps required.\n",
            "## Operational Notes / Manual Steps\n- No reboots or manual steps required.\n",
            "## Summary\nExample template:\n```markdown\n## Manual Steps\n1. Do something manually.\n```\n",
        ]
        for body in negative_bodies:
            with self.subTest(body=body):
                self.assertFalse(worker.pr_requires_manual_steps(body))

    def test_ensure_manual_steps_label_creates_yellow_label_once_when_missing(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = worker.GitHubWorker(_make_config(Path(tmp)))

            not_found = MagicMock(status_code=404, text="Not Found")
            created = MagicMock(status_code=201, text="{}")
            gw.gh_http.get = AsyncMock(return_value=not_found)  # type: ignore[method-assign]
            gw.gh_http.post = AsyncMock(return_value=created)  # type: ignore[method-assign]

            self.assertTrue(asyncio.run(gw.ensure_manual_steps_label()))
            gw.gh_http.get.assert_awaited_once_with(
                "/repos/stefancyliax/homelab/labels/needs-manual-steps"
            )
            gw.gh_http.post.assert_awaited_once_with(
                "/repos/stefancyliax/homelab/labels",
                json={
                    "name": "needs-manual-steps",
                    "color": "fbca04",
                    "description": worker.MANUAL_STEPS_LABEL_DESCRIPTION,
                },
            )

            # Second call is cached in memory and makes zero API calls
            self.assertTrue(asyncio.run(gw.ensure_manual_steps_label()))
            self.assertEqual(gw.gh_http.get.await_count, 1)
            self.assertEqual(gw.gh_http.post.await_count, 1)

    def test_ensure_manual_steps_label_skips_create_when_already_present(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = worker.GitHubWorker(_make_config(Path(tmp)))

            ok_resp = MagicMock(status_code=200, text="{}")
            gw.gh_http.get = AsyncMock(return_value=ok_resp)  # type: ignore[method-assign]
            gw.gh_http.post = AsyncMock()  # type: ignore[method-assign]

            self.assertTrue(asyncio.run(gw.ensure_manual_steps_label()))
            gw.gh_http.get.assert_awaited_once_with(
                "/repos/stefancyliax/homelab/labels/needs-manual-steps"
            )
            gw.gh_http.post.assert_not_awaited()

    def test_ensure_manual_steps_label_handles_race_422_and_retries_on_500(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = worker.GitHubWorker(_make_config(Path(tmp)))

            gw.gh_http.get = AsyncMock(return_value=MagicMock(status_code=500, text="server error"))  # type: ignore[method-assign]
            gw.gh_http.post = AsyncMock()  # type: ignore[method-assign]
            self.assertFalse(asyncio.run(gw.ensure_manual_steps_label()))
            self.assertFalse(gw._manual_steps_label_ensured)

            gw.gh_http.get = AsyncMock(return_value=MagicMock(status_code=404, text="Not Found"))  # type: ignore[method-assign]
            gw.gh_http.post = AsyncMock(  # type: ignore[method-assign]
                return_value=MagicMock(status_code=422, text='{"errors":[{"code":"already_exists"}]}')
            )
            self.assertTrue(asyncio.run(gw.ensure_manual_steps_label()))
            self.assertTrue(gw._manual_steps_label_ensured)

    def test_sync_pr_manual_steps_label_add_remove_and_idempotency(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = worker.GitHubWorker(_make_config(Path(tmp)))

            get_label_resp = MagicMock(status_code=200, text="{}")
            add_resp = MagicMock(status_code=200, text="[]")
            del_resp = MagicMock(status_code=204, text="")
            gw.gh_http.get = AsyncMock(return_value=get_label_resp)  # type: ignore[method-assign]
            gw.gh_http.post = AsyncMock(return_value=add_resp)  # type: ignore[method-assign]
            gw.gh_http.delete = AsyncMock(return_value=del_resp)  # type: ignore[method-assign]

            # 1. Adds label when substantive manual steps exist and label is missing
            pr_needs = {
                "number": 61,
                "body": "## Summary\n- SSO\n\n## Manual Steps\n1. Add secret in HAOS.\n",
                "labels": [],
            }
            self.assertTrue(asyncio.run(gw.sync_pr_manual_steps_label(pr_needs)))
            gw.gh_http.post.assert_awaited_once_with(
                "/repos/stefancyliax/homelab/issues/61/labels",
                json={"labels": ["needs-manual-steps"]},
            )
            gw.gh_http.delete.assert_not_awaited()

            # 2. Idempotent: skips write when label already matches (present)
            pr_already_labeled = {
                "number": 61,
                "body": "## Summary\n- SSO\n\n## Manual Steps\n1. Add secret in HAOS.\n",
                "labels": [{"name": "needs-manual-steps"}],
            }
            self.assertFalse(asyncio.run(gw.sync_pr_manual_steps_label(pr_already_labeled)))
            self.assertEqual(gw.gh_http.post.await_count, 1)
            self.assertEqual(gw.gh_http.delete.await_count, 0)

            # 3. Removes label when a later PR edit clears manual steps
            pr_cleared = {
                "number": 61,
                "body": "## Summary\n- SSO\n\n## Manual Steps\n- None required.\n",
                "labels": [{"name": "needs-manual-steps"}],
            }
            self.assertTrue(asyncio.run(gw.sync_pr_manual_steps_label(pr_cleared)))
            gw.gh_http.delete.assert_awaited_once_with(
                "/repos/stefancyliax/homelab/issues/61/labels/needs-manual-steps"
            )

            # 4. Idempotent: skips write when label already matches (absent)
            pr_clean = {
                "number": 62,
                "body": "## Summary\n- Clean PR\n",
                "labels": [],
            }
            self.assertFalse(asyncio.run(gw.sync_pr_manual_steps_label(pr_clean)))
            self.assertEqual(gw.gh_http.post.await_count, 1)
            self.assertEqual(gw.gh_http.delete.await_count, 1)

    def test_poll_once_syncs_label_across_bot_flake_and_human_prs(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = worker.GitHubWorker(_make_config(Path(tmp)))
            gw._manual_steps_label_ensured = True
            gw.gh_http.post = AsyncMock(return_value=MagicMock(status_code=200, text="[]"))  # type: ignore[method-assign]
            gw.gh_http.delete = AsyncMock(return_value=MagicMock(status_code=204, text=""))  # type: ignore[method-assign]

            bot_pr = {
                "number": 61,
                "state": "open",
                "title": "feat: HAOS SSO",
                "html_url": "https://github.com/stefancyliax/homelab/pull/61",
                "user": {"login": "bot-stefancyliax"},
                "body": "## Summary\n- SSO\n\n## Manual Steps\n1. Install hass-oidc-auth.\n",
                "labels": [],
                "head": {"sha": "sha61", "ref": "agy/issue-50"},
            }
            flake_pr = {
                "number": 65,
                "state": "open",
                "title": "chore(nixos): weekly flake update",
                "html_url": "https://github.com/stefancyliax/homelab/pull/65",
                "user": {"login": "bot-stefancyliax"},
                "body": "## Operational Notes / Manual Steps\n- Reboot nodes after kernel bump.\n",
                "labels": [],
                "head": {"sha": "sha65", "ref": "chore/flake-update"},
            }
            human_pr_cleared = {
                "number": 66,
                "state": "open",
                "title": "docs: cleanup",
                "html_url": "https://github.com/stefancyliax/homelab/pull/66",
                "user": {"login": "stefancyliax"},
                "body": "## Summary\n- Docs only.\n",
                "labels": [{"name": "needs-manual-steps"}],
                "head": {"sha": "sha66", "ref": "stefan/docs"},
            }
            external_pr = {
                "number": 67,
                "state": "open",
                "title": "external",
                "html_url": "https://github.com/stefancyliax/homelab/pull/67",
                "user": {"login": "external-user"},
                "body": "## Manual Steps\n1. Run something.\n",
                "labels": [],
                "head": {"sha": "sha67", "ref": "ext/pr"},
            }
            for pr_num, sha in ((61, "sha61"), (65, "sha65"), (66, "sha66")):
                gw.state.items[f"pr:{pr_num}"] = {"pr_number": pr_num, "last_reviewed_sha": sha}

            responses: dict[str, Any] = {
                "/repos/stefancyliax/homelab/issues": [],
                "/repos/stefancyliax/homelab/issues/comments": [],
                "/repos/stefancyliax/homelab/pulls/comments": [],
                "/repos/stefancyliax/homelab/pulls": [bot_pr, flake_pr, human_pr_cleared, external_pr],
            }
            gw.gh_get = AsyncMock(side_effect=lambda path, **_kw: responses.get(path))  # type: ignore[method-assign]

            asyncio.run(gw.poll_once())

            posted_paths = [c.args[0] for c in gw.gh_http.post.await_args_list]
            self.assertEqual(
                posted_paths,
                [
                    "/repos/stefancyliax/homelab/issues/61/labels",
                    "/repos/stefancyliax/homelab/issues/65/labels",
                ],
            )
            gw.gh_http.delete.assert_awaited_once_with(
                "/repos/stefancyliax/homelab/issues/66/labels/needs-manual-steps"
            )

if __name__ == "__main__":
    unittest.main()
