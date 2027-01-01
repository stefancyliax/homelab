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
from unittest.mock import AsyncMock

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


def _make_config(tmp_path: Path) -> worker.Config:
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
        agy_model="gemini-4-neon-high",
        agy_timeout="20m",
        subprocess_timeout=1320.0,
        agy_project=None,
        matrix_homeserver="http://10.1.23.12:8008",
        matrix_access_token="syt_test",
        matrix_room_id="!room:matrix.home.stefancyliax.de",
        bwrap_bin="/usr/bin/bwrap",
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

    def test_get_issue_status_name(self) -> None:
        self.assertEqual(
            worker.get_issue_status_name({"status": {"id": 2, "name": "Backlog"}}),
            "Backlog",
        )
        self.assertEqual(worker.get_issue_status_name({"status": "Todo"}), "Todo")
        self.assertIsNone(worker.get_issue_status_name({"status": None}))
        self.assertIsNone(worker.get_issue_status_name(None))

    def test_build_agy_command_readonly_uses_bwrap(self) -> None:
        with TemporaryDirectory() as tmp:
            cfg = _make_config(Path(tmp))
            gw = worker.GitHubWorker(cfg)

            rw_cmd = gw.build_agy_command(cfg.repo_dir, "hello", None)
            self.assertEqual(rw_cmd[0], cfg.agy_bin)
            self.assertNotIn("/usr/bin/bwrap", rw_cmd)

            ro_cmd = gw.build_agy_command(
                cfg.repo_dir, "hello", "conv-1", read_only_dirs=(cfg.repo_dir,)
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
            self.assertIn("--conversation", ro_cmd)
            self.assertIn("conv-1", ro_cmd)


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
            }
            gw.gh_get = AsyncMock(side_effect=lambda path, **_kw: responses.get(path))  # type: ignore[method-assign]

            asyncio.run(gw.poll_once())
            self.assertEqual(self._drain_queue(gw), [])

    def test_assigned_issue_triggers_on_assign_and_on_every_stefan_comment(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = worker.GitHubWorker(_make_config(Path(tmp)))
            issue_obj = {
                "number": 12,
                "state": "open",
                "title": "Deploy service X",
                "html_url": "https://github.com/stefancyliax/homelab/issues/12",
                "user": {"login": "stefancyliax"},
                "labels": [],
                "assignees": [{"login": "bot-stefancyliax"}],
            }

            # Poll 1: initial assignment + pre-existing comment in the same poll window
            # should enqueue only `issue_assigned` (avoiding duplicate runs).
            responses: dict[str, Any] = {
                "/repos/stefancyliax/homelab/issues": [issue_obj],
                "/repos/stefancyliax/homelab/issues/12/events": [
                    {
                        "id": 9001,
                        "event": "assigned",
                        "assigner": {"login": "stefancyliax"},
                        "assignee": {"login": "bot-stefancyliax"},
                    }
                ],
                "/repos/stefancyliax/homelab/issues/comments": [
                    {
                        "id": 500,
                        "body": "Initial context before assign",
                        "user": {"login": "stefancyliax"},
                        "issue_url": "https://api.github.com/repos/stefancyliax/homelab/issues/12",
                        "html_url": "https://github.com/stefancyliax/homelab/issues/12#issuecomment-500",
                        "created_at": "2026-12-25T10:00:00Z",
                        "updated_at": "2026-12-25T10:00:00Z",
                    }
                ],
                "/repos/stefancyliax/homelab/pulls/comments": [],
            }
            gw.gh_get = AsyncMock(side_effect=lambda path, **_kw: responses.get(path))  # type: ignore[method-assign]

            asyncio.run(gw.poll_once())
            triggers = self._drain_queue(gw)
            self.assertEqual(len(triggers), 1)
            self.assertEqual(triggers[0].kind, "issue_assigned")
            self.assertTrue(triggers[0].is_assigned)

            # Simulate assignment trigger finished
            gw.state.mark_processed(triggers[0].trigger_id)
            gw.enqueued_ids.clear()

            # Poll 2: bot asks a question (ignored) + stefancyliax answers WITHOUT @mention (triggers!)
            responses["/repos/stefancyliax/homelab/issues/12"] = issue_obj
            responses["/repos/stefancyliax/homelab/issues/comments"] = [
                {
                    "id": 501,
                    "body": "1. Should this run on phil or vault?",
                    "user": {"login": "bot-stefancyliax"},
                    "issue_url": "https://api.github.com/repos/stefancyliax/homelab/issues/12",
                    "html_url": "https://github.com/stefancyliax/homelab/issues/12#issuecomment-501",
                    "created_at": "2026-12-25T10:01:00Z",
                    "updated_at": "2026-12-25T10:01:00Z",
                },
                {
                    "id": 502,
                    "body": "Put it on vault please.",
                    "user": {"login": "stefancyliax"},
                    "issue_url": "https://api.github.com/repos/stefancyliax/homelab/issues/12",
                    "html_url": "https://github.com/stefancyliax/homelab/issues/12#issuecomment-502",
                    "created_at": "2026-12-25T10:02:00Z",
                    "updated_at": "2026-12-25T10:02:00Z",
                },
            ]

            asyncio.run(gw.poll_once())
            triggers = self._drain_queue(gw)
            self.assertEqual(len(triggers), 1)
            self.assertEqual(triggers[0].kind, "issue_assigned_comment")
            self.assertEqual(triggers[0].comment_id, 502)
            self.assertTrue(triggers[0].is_assigned)

    def test_unassigned_issue_mention_triggers_update_only_and_non_mention_ignored(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = worker.GitHubWorker(_make_config(Path(tmp)))
            unassigned_issue = {
                "number": 20,
                "state": "open",
                "title": "Idea",
                "html_url": "https://github.com/stefancyliax/homelab/issues/20",
                "user": {"login": "stefancyliax"},
                "labels": [],
                "assignees": [],
            }
            responses: dict[str, Any] = {
                "/repos/stefancyliax/homelab/issues": [unassigned_issue],
                "/repos/stefancyliax/homelab/issues/20": unassigned_issue,
                "/repos/stefancyliax/homelab/issues/comments": [
                    {
                        "id": 600,
                        "body": "Just a note to myself",
                        "user": {"login": "stefancyliax"},
                        "issue_url": "https://api.github.com/repos/stefancyliax/homelab/issues/20",
                        "html_url": "https://github.com/stefancyliax/homelab/issues/20#issuecomment-600",
                        "created_at": "2026-12-25T10:00:00Z",
                        "updated_at": "2026-12-25T10:00:00Z",
                    },
                    {
                        "id": 601,
                        "body": "@bot-stefancyliax also consider Authelia SSO",
                        "user": {"login": "stefancyliax"},
                        "issue_url": "https://api.github.com/repos/stefancyliax/homelab/issues/20",
                        "html_url": "https://github.com/stefancyliax/homelab/issues/20#issuecomment-601",
                        "created_at": "2026-12-25T10:01:00Z",
                        "updated_at": "2026-12-25T10:01:00Z",
                    },
                ],
                "/repos/stefancyliax/homelab/pulls/comments": [],
            }
            gw.gh_get = AsyncMock(side_effect=lambda path, **_kw: responses.get(path))  # type: ignore[method-assign]

            asyncio.run(gw.poll_once())
            triggers = self._drain_queue(gw)
            self.assertEqual(len(triggers), 1)
            self.assertEqual(triggers[0].kind, "issue_mention_update")
            self.assertEqual(triggers[0].comment_id, 601)
            self.assertFalse(triggers[0].is_assigned)

            # Even if the issue is later assigned (without a new assigned event processed here),
            # comment 600 (seen while unassigned without mention) must not fire retroactively.
            gw.state.mark_processed("issue_comment:601")
            gw.enqueued_ids.clear()
            assigned_issue = dict(unassigned_issue, assignees=[{"login": "bot-stefancyliax"}])
            responses["/repos/stefancyliax/homelab/issues"] = []
            responses["/repos/stefancyliax/homelab/issues/20"] = assigned_issue
            asyncio.run(gw.poll_once())
            self.assertEqual(self._drain_queue(gw), [])

            # Editing comment 600 to add @bot-stefancyliax while unassigned SHOULD trigger!
            responses["/repos/stefancyliax/homelab/issues/20"] = unassigned_issue
            responses["/repos/stefancyliax/homelab/issues/comments"] = [
                {
                    "id": 600,
                    "body": "@bot-stefancyliax please include this note",
                    "user": {"login": "stefancyliax"},
                    "issue_url": "https://api.github.com/repos/stefancyliax/homelab/issues/20",
                    "html_url": "https://github.com/stefancyliax/homelab/issues/20#issuecomment-600",
                    "created_at": "2026-12-25T10:00:00Z",
                    "updated_at": "2026-12-25T10:05:00Z",
                }
            ]
            asyncio.run(gw.poll_once())
            triggers = self._drain_queue(gw)
            self.assertEqual(len(triggers), 1)
            self.assertEqual(triggers[0].kind, "issue_mention_update")
            self.assertEqual(triggers[0].comment_id, 600)


class ProcessTriggerTests(unittest.TestCase):
    def _setup_worker(self, tmp: str) -> worker.GitHubWorker:
        gw = worker.GitHubWorker(_make_config(Path(tmp)))
        gw.add_reaction = AsyncMock()  # type: ignore[method-assign]
        gw.set_issue_status = AsyncMock()  # type: ignore[method-assign]
        gw.set_pr_assignees = AsyncMock()  # type: ignore[method-assign]
        gw.convert_pr_to_draft = AsyncMock()  # type: ignore[method-assign]
        gw.post_issue_comment = AsyncMock()  # type: ignore[method-assign]
        gw.send_matrix_message = AsyncMock()  # type: ignore[method-assign]
        gw.refresh_repo_readonly_safe = AsyncMock()  # type: ignore[method-assign]
        return gw

    def test_mention_only_update_sets_todo_when_entropy_zero_and_draft_when_open(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = self._setup_worker(tmp)
            gw.ensure_worktree = AsyncMock()  # type: ignore[method-assign]
            gw.run_agy = AsyncMock(  # type: ignore[method-assign]
                return_value=worker.AgyResult(
                    response=(
                        "Updated issue #20.\n"
                        "STATUS: ISSUE_UPDATED\n"
                        "PR_URL: NONE\n"
                        "ENTROPY: 0/10 — All open questions clarified\n"
                        "RISK: N/A\n"
                        "SUMMARY: Issue #20 aktualisiert."
                    ),
                    conversation_id="conv-refine-1",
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
            gw.refresh_repo_readonly_safe.assert_awaited_once()
            _, kwargs = gw.run_agy.call_args
            self.assertEqual(kwargs["read_only_dirs"], (gw.config.repo_dir,))
            gw.send_matrix_message.assert_not_awaited()
            gw.add_reaction.assert_any_await(trig, "+1")
            gw.set_issue_status.assert_awaited_once_with(20, worker.STATUS_TODO)
            self.assertEqual(gw.state.items["issue:20"]["refine_conversation_id"], "conv-refine-1")
            self.assertNotIn("conversation_id", gw.state.items["issue:20"])

            # Mention-only update with Entropy > 0 sets Draft
            gw.set_issue_status.reset_mock()
            gw.run_agy = AsyncMock(  # type: ignore[method-assign]
                return_value=worker.AgyResult(
                    response=(
                        "Updated issue #20.\n"
                        "STATUS: ISSUE_UPDATED\n"
                        "PR_URL: NONE\n"
                        "ENTROPY: 3/10 — Backup policy still open\n"
                        "RISK: N/A\n"
                        "SUMMARY: Issue #20 aktualisiert."
                    ),
                    conversation_id="conv-refine-1",
                    status="SUCCESS",
                    raw_stdout="",
                )
            )
            trig2 = worker.Trigger(
                trigger_id="issue_comment:602",
                kind="issue_mention_update",
                number=20,
                is_pr=False,
                title="Idea",
                html_url="https://github.com/stefancyliax/homelab/issues/20",
                is_assigned=False,
                current_status="Todo",
                comment_id=602,
                comment_body="@bot-stefancyliax also consider backups",
            )
            asyncio.run(gw.process_trigger(trig2))
            gw.set_issue_status.assert_awaited_once_with(20, worker.STATUS_DRAFT)

    def test_assigned_issue_clarification_moves_in_progress_to_draft_without_matrix(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = self._setup_worker(tmp)
            wt = Path(tmp) / "wt"
            wt.mkdir()
            gw.ensure_worktree = AsyncMock(return_value=(wt, "agy/issue-12-test"))  # type: ignore[method-assign]
            gw.find_open_pr_for_branch = AsyncMock(return_value=None)  # type: ignore[method-assign]
            gw.gh_get = AsyncMock(return_value={"body": "**Entropy:** 3/10 — Open questions"})  # type: ignore[method-assign]
            gw.run_agy = AsyncMock(  # type: ignore[method-assign]
                return_value=worker.AgyResult(
                    response=(
                        "Posted clarifying questions.\n"
                        "STATUS: NEEDS_CLARIFICATION\n"
                        "PR_URL: NONE\n"
                        "ENTROPY: 3/10 — Host placement open\n"
                        "RISK: N/A\n"
                        "SUMMARY: Rückfragen offen."
                    ),
                    conversation_id="conv-work-1",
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

            gw.send_matrix_message.assert_not_awaited()
            self.assertEqual(
                [c.args for c in gw.set_issue_status.await_args_list],
                [(12, worker.STATUS_IN_PROGRESS), (12, worker.STATUS_DRAFT)],
            )
            self.assertNotIn(12, gw.processing_issues)
            self.assertEqual(gw.state.items["issue:12"]["conversation_id"], "conv-work-1")

    def test_assigned_issue_entropy_zero_moves_in_progress_to_in_review_and_notifies_matrix(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = self._setup_worker(tmp)
            wt = Path(tmp) / "wt"
            wt.mkdir()
            gw.ensure_worktree = AsyncMock(return_value=(wt, "agy/issue-12-test"))  # type: ignore[method-assign]
            gw.find_open_pr_for_branch = AsyncMock(  # type: ignore[method-assign]
                return_value={
                    "number": 55,
                    "title": "feat: deploy service X",
                    "html_url": "https://github.com/stefancyliax/homelab/pull/55",
                    "body": "**Entropy:** 0/10\n**Risk:** 3/10 — Isolated service",
                }
            )
            gw.run_agy = AsyncMock(  # type: ignore[method-assign]
                return_value=worker.AgyResult(
                    response=(
                        "Implemented.\n"
                        "STATUS: PR_OPENED\n"
                        "PR_URL: https://github.com/stefancyliax/homelab/pull/55\n"
                        "ENTROPY: 0/10 — Implemented\n"
                        "RISK: 3/10 — Isolated service\n"
                        "SUMMARY: PR #55 wurde erstellt."
                    ),
                    conversation_id="conv-work-1",
                    status="SUCCESS",
                    raw_stdout="",
                )
            )

            trig = worker.Trigger(
                trigger_id="issue_comment:502",
                kind="issue_assigned_comment",
                number=12,
                is_pr=False,
                title="Deploy service X",
                html_url="https://github.com/stefancyliax/homelab/issues/12",
                is_assigned=True,
                current_status="Draft",
                comment_id=502,
                comment_body="Put it on vault please.",
            )
            asyncio.run(gw.process_trigger(trig))

            self.assertEqual(
                [c.args for c in gw.set_issue_status.await_args_list],
                [(12, worker.STATUS_IN_PROGRESS), (12, worker.STATUS_IN_REVIEW)],
            )
            gw.add_reaction.assert_any_await(trig, "rocket")
            gw.post_issue_comment.assert_awaited_once()
            gw.send_matrix_message.assert_awaited_once()

    def test_assigned_issue_failure_restores_previous_status_and_alerts_matrix(self) -> None:
        with TemporaryDirectory() as tmp:
            gw = self._setup_worker(tmp)
            gw.ensure_worktree = AsyncMock(side_effect=RuntimeError("git fetch failed"))  # type: ignore[method-assign]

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
            gw.find_open_pr_for_branch = AsyncMock(  # type: ignore[method-assign]
                return_value={
                    "number": 55,
                    "title": "feat: deploy service X",
                    "html_url": "https://github.com/stefancyliax/homelab/pull/55",
                    "body": "**Entropy:** 0/10\n**Risk:** 3/10 — Isolated service",
                }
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
            )
            asyncio.run(gw.process_trigger(trig))

            gw.send_matrix_message.assert_not_awaited()
            for call in gw.add_reaction.await_args_list:
                self.assertNotEqual(call.args[1], "rocket")

            # Follow-up answer applies changes and notifies Matrix
            gw.run_agy = AsyncMock(  # type: ignore[method-assign]
                return_value=worker.AgyResult(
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
                )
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
            gw.find_open_pr_for_branch = AsyncMock(  # type: ignore[method-assign]
                return_value={
                    "number": 58,
                    "node_id": "PR_kwDO_test58",
                    "draft": False,
                    "title": "feat(nixos): enable SSH access",
                    "html_url": "https://github.com/stefancyliax/homelab/pull/58",
                    "body": "**Entropy:** 0/10\n**Risk:** 9/10 — Modifies common.nix",
                }
            )
            gw.run_agy = AsyncMock(  # type: ignore[method-assign]
                return_value=worker.AgyResult(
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
                )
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
            gw.find_open_pr_for_branch = AsyncMock(  # type: ignore[method-assign]
                return_value={
                    "number": 59,
                    "node_id": "PR_kwDO_test59",
                    "draft": True,
                    "title": "feat: add secret",
                    "html_url": "https://github.com/stefancyliax/homelab/pull/59",
                    "body": "**Entropy:** 0/10\n**Risk:** 4/10 — New secret",
                }
            )
            gw.run_agy = AsyncMock(  # type: ignore[method-assign]
                return_value=worker.AgyResult(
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
                )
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


if __name__ == "__main__":
    unittest.main()
