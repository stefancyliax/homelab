#!/usr/bin/env python3
"""GitHub issue-to-PR worker for Antigravity (agy) on agent-node.

Polls `stefancyliax/homelab` (ETag-cached, no public ingress) for triggers strictly
from `stefancyliax`:
- Issues assigned to `bot-stefancyliax`: both the assignment event and every
  subsequent comment by `stefancyliax` on the assigned issue trigger an issue +
  Entropy update; open questions are asked in a GitHub comment (never Matrix),
  and implementation + PR creation start once Entropy reaches 0/10 (Ready-for-Review
  when complete, or Draft assigned to `stefancyliax` with a missing-items comment
  when pre-merge repo additions are required).
- Mentions of `@bot-stefancyliax` on unassigned issues: run strictly read-only
  on `/home/kay/workspace/homelab` (via `bwrap`, no worktree or PR) to update
  the issue body and Entropy value only.
- PR conversation comments and inline review comments mentioning
  `@bot-stefancyliax`: address review feedback in the PR worktree (open
  questions are posted in a PR comment, never Matrix).

Posts Matrix notifications to the Homelab room via `@agy` only when a PR is
opened/updated or on worker errors, tracks workflow progress with native GitHub
issue states (`Draft` -> `Backlog` -> `Todo` -> `In progress` -> `In review` ->
`Done` automatically on merge) instead of `agy:*` labels, and cleans up
worktrees once PRs or issues are closed.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import html
import json
import logging
import os
import re
import shutil
import signal
import sys
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

import httpx
import yaml

_SHARED_LIB = Path(__file__).resolve().parent.parent / "lib"
if _SHARED_LIB.is_dir() and str(_SHARED_LIB) not in sys.path:
    sys.path.insert(0, str(_SHARED_LIB))

from matrix_format import render_inline_markdown_to_matrix_html  # noqa: E402

LOG = logging.getLogger("agy-github-worker")

MAX_PROCESSED_TRIGGERS = 2000
MAX_TRACKED_ITEMS = 500
HOUSEKEEPING_INTERVAL_SECONDS = 3600
STATUS_DRAFT = "Draft"
STATUS_BACKLOG = "Backlog"
STATUS_TODO = "Todo"
STATUS_IN_PROGRESS = "In progress"
STATUS_IN_REVIEW = "In review"


def parse_duration_seconds(value: str, default: float = 1200.0) -> float:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smh]?)\s*", value)
    if not match:
        return default
    amount = float(match.group(1))
    unit = match.group(2)
    multiplier = {"": 1.0, "s": 1.0, "m": 60.0, "h": 3600.0}[unit]
    return amount * multiplier


def load_github_token(hosts_file: Path, bot_user: str) -> str:
    env_token = os.environ.get("GH_TOKEN", "").strip() or os.environ.get("GITHUB_TOKEN", "").strip()
    if env_token:
        return env_token
    if not hosts_file.exists():
        raise RuntimeError(f"GitHub hosts file not found: {hosts_file}")
    data = yaml.safe_load(hosts_file.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise RuntimeError(f"Invalid YAML in {hosts_file}")
    gh = data.get("github.com")
    if not isinstance(gh, dict):
        raise RuntimeError(f"Missing 'github.com' entry in {hosts_file}")
    users = gh.get("users")
    if isinstance(users, dict):
        user_entry = users.get(bot_user)
        if isinstance(user_entry, dict) and isinstance(user_entry.get("oauth_token"), str):
            tok = user_entry["oauth_token"].strip()
            if tok:
                return tok
        for entry in users.values():
            if isinstance(entry, dict) and isinstance(entry.get("oauth_token"), str):
                tok = entry["oauth_token"].strip()
                if tok:
                    return tok
    if isinstance(gh.get("oauth_token"), str) and gh["oauth_token"].strip():
        return gh["oauth_token"].strip()
    raise RuntimeError(f"No oauth_token found in {hosts_file}")


def slugify(text: str, max_len: int = 36) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", text.lower()).strip("-")
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    return (cleaned[:max_len].rstrip("-")) or "task"


def strip_quoted_and_code(body: str) -> str:
    """Remove fenced code blocks and markdown quote lines before checking @mentions."""
    in_fence = False
    kept: list[str] = []
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or stripped.startswith(">"):
            continue
        kept.append(line)
    return "\n".join(kept)


def mentions_bot(body: str, bot_user: str) -> bool:
    if not body:
        return False
    cleaned = strip_quoted_and_code(body)
    pattern = re.compile(rf"(?<![\w-])@{re.escape(bot_user)}(?![\w-])", re.IGNORECASE)
    return bool(pattern.search(cleaned))


def extract_number_from_api_url(url: str) -> int | None:
    match = re.search(r"/(?:issues|pulls)/(\d+)$", url.rstrip("/"))
    if match:
        return int(match.group(1))
    return None


@dataclasses.dataclass(frozen=True)
class Config:
    github_repo: str
    github_token: str
    bot_user: str
    allowed_actor: str
    repo_dir: Path
    state_dir: Path
    worktrees_dir: Path
    poll_interval: float
    agy_bin: str
    agy_model: str
    agy_timeout: str
    subprocess_timeout: float
    agy_project: str | None
    matrix_homeserver: str
    matrix_access_token: str
    matrix_room_id: str
    bwrap_bin: str | None = None

    @property
    def repo_owner(self) -> str:
        return self.github_repo.split("/", 1)[0]

    @property
    def allowed_authors(self) -> frozenset[str]:
        return frozenset({self.allowed_actor.lower(), self.bot_user.lower()})

    @classmethod
    def from_env(cls) -> Config:
        repo = os.environ.get("GITHUB_REPO", "stefancyliax/homelab").strip()
        if "/" not in repo:
            raise RuntimeError(f"Invalid GITHUB_REPO: {repo!r}")
        bot_user = os.environ.get("GITHUB_BOT_USER", "bot-stefancyliax").strip()
        allowed_actor = os.environ.get("GITHUB_ALLOWED_ACTOR", "stefancyliax").strip()
        hosts_file = Path(os.environ.get("GH_HOSTS_FILE", "/home/kay/.config/gh/hosts.yml"))
        gh_token = load_github_token(hosts_file, bot_user)

        matrix_token = os.environ.get("MATRIX_ACCESS_TOKEN", "").strip()
        if not matrix_token:
            raise RuntimeError("MATRIX_ACCESS_TOKEN is required")
        matrix_room_id = os.environ.get("MATRIX_ROOM_ID", "").strip()
        if not matrix_room_id.startswith("!"):
            raise RuntimeError(f"Invalid MATRIX_ROOM_ID: {matrix_room_id!r}")

        state_dir = Path(os.environ.get("STATE_DIR", "/home/kay/.local/state/agy-github-worker"))
        timeout_str = os.environ.get("AGY_TIMEOUT", "20m").strip() or "20m"
        project_raw = os.environ.get("AGY_PROJECT", "").strip()

        return cls(
            github_repo=repo,
            github_token=gh_token,
            bot_user=bot_user,
            allowed_actor=allowed_actor,
            repo_dir=Path(os.environ.get("REPO_DIR", "/home/kay/workspace/homelab")),
            state_dir=state_dir,
            worktrees_dir=state_dir / "worktrees",
            poll_interval=max(15.0, float(os.environ.get("POLL_INTERVAL", "60"))),
            agy_bin=os.environ.get("AGY_BIN", "/run/current-system/sw/bin/agy"),
            agy_model=os.environ.get("AGY_MODEL", "gemini-4-neon-high"),
            agy_timeout=timeout_str,
            subprocess_timeout=parse_duration_seconds(timeout_str, default=1200.0) + 120.0,
            agy_project=project_raw or None,
            matrix_homeserver=os.environ.get("MATRIX_HOMESERVER", "http://10.1.23.12:8008").rstrip("/"),
            matrix_access_token=matrix_token,
            matrix_room_id=matrix_room_id,
            bwrap_bin=os.environ.get("BWRAP_BIN", "").strip() or None,
        )


@dataclasses.dataclass
class AgyResult:
    response: str
    conversation_id: str | None
    status: str | None
    raw_stdout: str


def parse_agy_output(stdout: str) -> AgyResult:
    text = stdout.strip()
    if not text:
        return AgyResult(response="", conversation_id=None, status=None, raw_stdout=stdout)

    data: dict[str, Any] | None = None
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            data = parsed
    except json.JSONDecodeError:
        for line in reversed(text.splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    data = parsed
                    break
            except json.JSONDecodeError:
                continue

    if data is None:
        return AgyResult(response=text, conversation_id=None, status=None, raw_stdout=stdout)

    conv_id = data.get("conversation_id") or data.get("conversationId") or data.get("session_id")
    if conv_id is not None:
        conv_id = str(conv_id).strip() or None

    response = data.get("response")
    if response is None:
        response = data.get("result")
    if response is None:
        response = data.get("text")
    if response is None:
        response = ""
    elif not isinstance(response, str):
        response = json.dumps(response, ensure_ascii=False)

    status = data.get("status")
    status = str(status) if status is not None else None
    return AgyResult(
        response=response.strip(),
        conversation_id=conv_id,
        status=status,
        raw_stdout=stdout,
    )


def parse_footer_fields(text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for key in ("STATUS", "PR_URL", "ENTROPY", "RISK", "SUMMARY"):
        match = re.search(rf"(?im)^\s*{key}\s*:\s*(.+?)\s*$", text)
        if match:
            fields[key.lower()] = match.group(1).strip()
    return fields


def extract_metric_from_body(body: str, metric: str) -> str | None:
    if not body:
        return None
    match = re.search(rf"(?im)^\s*\*\*{re.escape(metric)}:\*\*\s*(.+?)\s*$", body)
    if match:
        return match.group(1).strip()
    match = re.search(rf"(?im)^\s*{re.escape(metric)}:\s*(.+?)\s*$", body)
    if match:
        return match.group(1).strip()
    return None


def is_entropy_zero(entropy: str | None) -> bool:
    if not entropy:
        return False
    return bool(re.match(r"^\s*0(?:\s*/\s*10)?(?:\b|$)", entropy))


def get_issue_status_name(issue_obj: dict[str, Any] | None) -> str | None:
    if not isinstance(issue_obj, dict):
        return None
    status = issue_obj.get("status")
    if isinstance(status, dict):
        name = status.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
    elif isinstance(status, str) and status.strip():
        return status.strip()
    return None


@dataclasses.dataclass
class Trigger:
    trigger_id: str
    kind: str  # issue_assigned | issue_assigned_comment | issue_mention_update | pr_comment | pr_review_comment
    number: int  # issue or PR number
    is_pr: bool
    title: str
    html_url: str
    is_assigned: bool = False
    current_status: str | None = None
    comment_id: int | None = None
    comment_body: str | None = None
    comment_url: str | None = None
    review_path: str | None = None
    review_line: int | None = None
    review_diff_hunk: str | None = None


class StateStore:
    def __init__(self, state_file: Path) -> None:
        self.state_file = state_file
        self.initialized: bool = False
        self.comments_since: str | None = None
        self.processed_triggers: list[str] = []
        self._processed_set: set[str] = set()
        self.items: dict[str, dict[str, Any]] = {}  # key: "issue:<n>" or "pr:<n>"
        self.pr_to_issue: dict[str, int] = {}
        self.load()

    def load(self) -> None:
        if not self.state_file.exists():
            return
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
        except Exception as exc:
            LOG.warning("Failed to load state from %s (%s); starting fresh", self.state_file, exc)
            return
        self.initialized = bool(data.get("initialized", False))
        self.comments_since = data.get("comments_since")
        if isinstance(data.get("processed_triggers"), list):
            self.processed_triggers = [str(t) for t in data["processed_triggers"]][-MAX_PROCESSED_TRIGGERS:]
            self._processed_set = set(self.processed_triggers)
        if isinstance(data.get("items"), dict):
            self.items = data["items"]
        if isinstance(data.get("pr_to_issue"), dict):
            self.pr_to_issue = {str(k): int(v) for k, v in data["pr_to_issue"].items()}

    def save(self) -> None:
        self._prune()
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "initialized": self.initialized,
            "comments_since": self.comments_since,
            "processed_triggers": self.processed_triggers,
            "items": self.items,
            "pr_to_issue": self.pr_to_issue,
        }
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.state_file)

    def _prune(self) -> None:
        if len(self.processed_triggers) > MAX_PROCESSED_TRIGGERS:
            self.processed_triggers = self.processed_triggers[-MAX_PROCESSED_TRIGGERS:]
            self._processed_set = set(self.processed_triggers)
        if len(self.items) > MAX_TRACKED_ITEMS:
            ordered = sorted(
                self.items.items(),
                key=lambda kv: float(kv[1].get("updated_at", 0.0)),
                reverse=True,
            )
            self.items = dict(ordered[:MAX_TRACKED_ITEMS])

    def is_processed(self, trigger_id: str) -> bool:
        return trigger_id in self._processed_set

    def mark_processed(self, trigger_id: str) -> None:
        if trigger_id not in self._processed_set:
            self.processed_triggers.append(trigger_id)
            self._processed_set.add(trigger_id)

    def get_item_for_trigger(self, trigger: Trigger) -> tuple[str, dict[str, Any]]:
        if trigger.is_pr:
            linked_issue = self.pr_to_issue.get(str(trigger.number))
            if linked_issue is not None and f"issue:{linked_issue}" in self.items:
                key = f"issue:{linked_issue}"
                return key, self.items[key]
            key = f"pr:{trigger.number}"
            return key, self.items.setdefault(key, {"pr_number": trigger.number})
        key = f"issue:{trigger.number}"
        return key, self.items.setdefault(key, {"issue_number": trigger.number})


class GitHubWorker:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.state = StateStore(config.state_dir / "state.json")
        self.queue: asyncio.Queue[Trigger] = asyncio.Queue()
        self.enqueued_ids: set[str] = set()
        self.processing_issues: set[int] = set()
        self.etags: dict[str, str] = {}
        self.git_lock = asyncio.Lock()
        self.stop_event = asyncio.Event()

        self.gh_http = httpx.AsyncClient(
            base_url="https://api.github.com",
            headers={
                "Authorization": f"Bearer {config.github_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "agy-github-worker",
            },
            timeout=httpx.Timeout(connect=10.0, read=30.0, write=30.0, pool=10.0),
        )
        self.matrix_http = httpx.AsyncClient(
            headers={"Authorization": f"Bearer {config.matrix_access_token}"},
            timeout=httpx.Timeout(connect=10.0, read=30.0, write=30.0, pool=10.0),
        )

    async def close(self) -> None:
        await self.gh_http.aclose()
        await self.matrix_http.aclose()

    def _repo_path(self, suffix: str) -> str:
        return f"/repos/{self.config.github_repo}{suffix}"

    async def gh_get(
        self, path: str, *, params: dict[str, Any] | None = None, etag_key: str | None = None
    ) -> Any | None:
        headers: dict[str, str] = {}
        if etag_key and etag_key in self.etags:
            headers["If-None-Match"] = self.etags[etag_key]
        resp = await self.gh_http.get(path, params=params, headers=headers)
        if resp.status_code == 304:
            return None
        resp.raise_for_status()
        if etag_key and "ETag" in resp.headers:
            self.etags[etag_key] = resp.headers["ETag"]
        return resp.json()

    async def send_matrix_message(self, plain_body: str, html_body: str | None = None) -> None:
        r_enc = urllib.parse.quote(self.config.matrix_room_id, safe="")
        txn_id = uuid.uuid4().hex
        payload: dict[str, Any] = {"msgtype": "m.text", "body": plain_body}
        if html_body:
            payload["format"] = "org.matrix.custom.html"
            payload["formatted_body"] = html_body
        try:
            resp = await self.matrix_http.put(
                f"{self.config.matrix_homeserver}/_matrix/client/v3/rooms/{r_enc}/send/m.room.message/{txn_id}",
                json=payload,
            )
            resp.raise_for_status()
        except Exception as exc:
            LOG.warning("Failed to send Matrix notification: %s", exc)

    async def add_reaction(self, trigger: Trigger, content: str) -> None:
        if trigger.comment_id is not None:
            if trigger.kind == "pr_review_comment":
                path = self._repo_path(f"/pulls/comments/{trigger.comment_id}/reactions")
            else:
                path = self._repo_path(f"/issues/comments/{trigger.comment_id}/reactions")
        else:
            path = self._repo_path(f"/issues/{trigger.number}/reactions")
        try:
            resp = await self.gh_http.post(path, json={"content": content})
            if resp.status_code not in (200, 201):
                LOG.debug("Reaction %s on %s returned %s", content, path, resp.status_code)
        except Exception as exc:
            LOG.debug("Reaction %s failed: %s", content, exc)

    async def set_issue_status(self, number: int, status: str) -> None:
        """Update a GitHub issue's native planning status (Draft, Backlog, Todo, In progress, In review)."""
        try:
            resp = await self.gh_http.patch(
                self._repo_path(f"/issues/{number}"), json={"status": status}
            )
            if resp.status_code >= 400:
                LOG.warning(
                    "set_issue_status(%s, %r) returned %s: %s",
                    number,
                    status,
                    resp.status_code,
                    resp.text[:200],
                )
        except Exception as exc:
            LOG.warning("set_issue_status(%s, %r) failed: %s", number, status, exc)

    async def post_issue_comment(self, number: int, body: str) -> None:
        try:
            resp = await self.gh_http.post(
                self._repo_path(f"/issues/{number}/comments"), json={"body": body}
            )
            resp.raise_for_status()
        except Exception as exc:
            LOG.warning("Failed to comment on #%d: %s", number, exc)

    async def set_pr_assignees(self, pr_number: int, assignees: list[str]) -> None:
        """Replace PR assignees (for example assigning stefancyliax and removing the bot)."""
        try:
            resp = await self.gh_http.patch(
                self._repo_path(f"/issues/{pr_number}"), json={"assignees": assignees}
            )
            if resp.status_code >= 400:
                LOG.warning(
                    "set_pr_assignees(%s, %r) returned %s: %s",
                    pr_number,
                    assignees,
                    resp.status_code,
                    resp.text[:200],
                )
        except Exception as exc:
            LOG.warning("set_pr_assignees(%s, %r) failed: %s", pr_number, assignees, exc)

    async def convert_pr_to_draft(self, node_id: str) -> None:
        """Convert an open PR to Draft via GitHub GraphQL API when manual pre-merge additions are missing."""
        query = (
            "mutation($id: ID!) { "
            "convertPullRequestToDraft(input: { pullRequestId: $id }) { "
            "pullRequest { isDraft } } }"
        )
        try:
            resp = await self.gh_http.post(
                "/graphql", json={"query": query, "variables": {"id": node_id}}
            )
            if resp.status_code >= 400:
                LOG.warning(
                    "convert_pr_to_draft(%s) returned %s: %s",
                    node_id,
                    resp.status_code,
                    resp.text[:200],
                )
        except Exception as exc:
            LOG.warning("convert_pr_to_draft(%s) failed: %s", node_id, exc)

    async def find_open_pr_for_branch(self, branch: str) -> dict[str, Any] | None:
        data = await self.gh_get(
            self._repo_path("/pulls"),
            params={"state": "open", "head": f"{self.config.repo_owner}:{branch}"},
        )
        if isinstance(data, list) and data:
            return data[0]
        return None

    async def run_git(self, cwd: Path, *args: str, check: bool = True) -> tuple[int, str, str]:
        env = os.environ.copy()
        env["PATH"] = f"/run/current-system/sw/bin:{env.get('PATH', '')}"
        proc = await asyncio.create_subprocess_exec(
            "git",
            *args,
            cwd=str(cwd),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out_b, err_b = await proc.communicate()
        out = out_b.decode("utf-8", errors="replace").strip()
        err = err_b.decode("utf-8", errors="replace").strip()
        if check and proc.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)} failed ({proc.returncode}): {err or out}")
        return proc.returncode or 0, out, err

    async def ensure_worktree(self, trigger: Trigger, item: dict[str, Any]) -> tuple[Path, str]:
        self.config.worktrees_dir.mkdir(parents=True, exist_ok=True)
        async with self.git_lock:
            await self.run_git(self.config.repo_dir, "fetch", "origin", "--prune")

            existing_wt_str = item.get("worktree_path")
            existing_branch = item.get("branch")

            if trigger.is_pr:
                pr_data = await self.gh_get(self._repo_path(f"/pulls/{trigger.number}"))
                if not isinstance(pr_data, dict):
                    raise RuntimeError(f"Could not fetch PR #{trigger.number}")
                head_ref = str(pr_data["head"]["ref"])
                wt_path = (
                    Path(existing_wt_str)
                    if existing_wt_str
                    else self.config.worktrees_dir / f"pr-{trigger.number}"
                )
                if wt_path.exists() and (wt_path / ".git").exists():
                    _, cur_branch, _ = await self.run_git(wt_path, "rev-parse", "--abbrev-ref", "HEAD")
                    if cur_branch == head_ref:
                        _, status, _ = await self.run_git(wt_path, "status", "--porcelain")
                        if not status:
                            await self.run_git(wt_path, "fetch", "origin", head_ref, check=False)
                            await self.run_git(
                                wt_path, "merge", "--ff-only", f"origin/{head_ref}", check=False
                            )
                        return wt_path, head_ref
                if wt_path.exists():
                    await self.run_git(
                        self.config.repo_dir, "worktree", "remove", "--force", str(wt_path), check=False
                    )
                await self.run_git(self.config.repo_dir, "worktree", "prune", check=False)
                await self.run_git(
                    self.config.repo_dir,
                    "worktree",
                    "add",
                    "-B",
                    head_ref,
                    str(wt_path),
                    f"origin/{head_ref}",
                )
                return wt_path, head_ref

            # Issue worktree
            if existing_wt_str and existing_branch:
                wt_path = Path(existing_wt_str)
                if wt_path.exists() and (wt_path / ".git").exists():
                    _, status, _ = await self.run_git(wt_path, "status", "--porcelain")
                    _, ahead, _ = await self.run_git(
                        wt_path, "rev-list", "--count", f"origin/main..{existing_branch}", check=False
                    )
                    if not status and ahead == "0":
                        await self.run_git(wt_path, "merge", "--ff-only", "origin/main", check=False)
                    return wt_path, str(existing_branch)

            wt_path = self.config.worktrees_dir / f"issue-{trigger.number}"
            if wt_path.exists():
                await self.run_git(
                    self.config.repo_dir, "worktree", "remove", "--force", str(wt_path), check=False
                )
            await self.run_git(self.config.repo_dir, "worktree", "prune", check=False)

            base_branch = f"agy/issue-{trigger.number}-{slugify(trigger.title)}"
            branch = base_branch
            suffix = 2
            while True:
                rc_loc, _, _ = await self.run_git(
                    self.config.repo_dir, "show-ref", "--verify", f"refs/heads/{branch}", check=False
                )
                rc_rem, _, _ = await self.run_git(
                    self.config.repo_dir,
                    "show-ref",
                    "--verify",
                    f"refs/remotes/origin/{branch}",
                    check=False,
                )
                if rc_loc != 0 and rc_rem != 0:
                    break
                branch = f"{base_branch}-{suffix}"
                suffix += 1

            await self.run_git(
                self.config.repo_dir,
                "worktree",
                "add",
                "-b",
                branch,
                str(wt_path),
                "origin/main",
            )
            return wt_path, branch

    async def refresh_repo_readonly_safe(self) -> None:
        """Fast-forward the clean main checkout so read-only issue updates see latest docs."""
        async with self.git_lock:
            rc, branch, _ = await self.run_git(
                self.config.repo_dir, "rev-parse", "--abbrev-ref", "HEAD", check=False
            )
            if rc != 0 or branch != "main":
                return
            _, status, _ = await self.run_git(
                self.config.repo_dir, "status", "--porcelain", check=False
            )
            if status:
                return
            await self.run_git(self.config.repo_dir, "fetch", "origin", "--prune", check=False)
            await self.run_git(
                self.config.repo_dir, "merge", "--ff-only", "origin/main", check=False
            )

    def build_prompt(
        self,
        trigger: Trigger,
        workdir: Path,
        branch: str | None,
        item: dict[str, Any],
        is_followup: bool,
    ) -> str:
        lines: list[str] = []

        if trigger.kind == "issue_mention_update":
            if is_followup:
                lines.append(
                    f"Follow-up `@bot-stefancyliax` mention on unassigned Issue #{trigger.number} "
                    f"(Issue Refinement Only — read-only on repo):"
                )
            else:
                lines.append(
                    "Use the `homelab-issue-to-pr` skill in **Issue Refinement Only** mode "
                    "(read-only on the repository — `bot-stefancyliax` is mentioned, NOT assigned)."
                )
                lines.append("")
                lines.append(f"- Repository: `{self.config.github_repo}`")
                lines.append(f"- Read-only repo path (cwd): `{workdir}`")
                lines.append(f"- Trigger: `{trigger.kind}` by `@{self.config.allowed_actor}`")
            lines.append(f"- Target Issue: #{trigger.number} — {trigger.title} ({trigger.html_url})")
            if trigger.comment_body:
                lines.append("")
                lines.append(f"Triggering comment from @{self.config.allowed_actor}:")
                lines.append(trigger.comment_body)
            lines.append("")
            lines.append(
                "STRICT RULES FOR MENTION-ONLY ISSUE UPDATE: "
                "Do NOT edit any repository files, do NOT create a branch, and do NOT start implementation or create a PR — "
                "even if Entropy reaches 0/10! Implementation ONLY starts when `bot-stefancyliax` is assigned to the issue. "
                "Read the full issue + all comments and relevant `docs/` / configs, update the issue body via `gh issue edit` "
                "in pragmatic ASD-STE100 English to incorporate the new input and recalculate "
                "`**Entropy:** <0-10>/10 — <rationale in English>`, and post a concise ASD-STE100 English comment on the issue "
                "summarizing the update plus any remaining numbered open questions "
                "(or confirming Entropy is now `0/10` and ready to assign `bot-stefancyliax` to start implementation). "
                "End your final reply with the required STATUS/PR_URL/ENTROPY/RISK/SUMMARY footer using "
                "`STATUS: ISSUE_UPDATED`, `PR_URL: NONE`, and `RISK: N/A` (write SUMMARY in concise German using short active "
                "sentences, one idea per sentence, and consistent homelab terms)."
            )
            return "\n".join(lines)

        if is_followup:
            lines.append(f"Follow-up trigger from GitHub ({trigger.kind}) for #{trigger.number}:")
        else:
            mode_label = "PR Follow-up" if trigger.is_pr else "Assigned Issue"
            lines.append(f"Use the `homelab-issue-to-pr` skill in this worktree ({mode_label} mode).")
            lines.append("")
            lines.append(f"- Repository: `{self.config.github_repo}`")
            lines.append(f"- Worktree path (cwd): `{workdir}`")
            if branch:
                lines.append(f"- Feature branch: `{branch}` (branched from `origin/main`)")
            lines.append(f"- Trigger: `{trigger.kind}` by `@{self.config.allowed_actor}`")

        if trigger.is_pr:
            lines.append(f"- Target Pull Request: #{trigger.number} ({trigger.html_url})")
            if item.get("issue_number"):
                lines.append(f"- Linked Issue: #{item['issue_number']}")
        else:
            lines.append(f"- Target Issue: #{trigger.number} — {trigger.title} ({trigger.html_url})")
            if item.get("pr_number"):
                lines.append(f"- Existing PR: #{item['pr_number']}")

        if trigger.comment_body:
            lines.append("")
            lines.append(f"Triggering comment from @{self.config.allowed_actor}:")
            if trigger.review_path:
                loc = f"{trigger.review_path}:{trigger.review_line}" if trigger.review_line else trigger.review_path
                lines.append(f"(Inline review comment on `{loc}`)")
            if trigger.review_diff_hunk:
                lines.append("```diff")
                lines.append(trigger.review_diff_hunk)
                lines.append("```")
            lines.append(trigger.comment_body)

        lines.append("")
        if trigger.is_pr:
            lines.append(
                "Remember: stay strictly inside this worktree, write all GitHub PRs/comments/metrics and new docs in "
                "pragmatic ASD-STE100 English (no bulk rewrites of untouched doc sections). "
                "If the PR feedback has ambiguities or open questions, do NOT guess — post concise numbered clarifying "
                "questions in ASD-STE100 English as a GitHub comment on the PR and finish with `STATUS: NEEDS_CLARIFICATION`. "
                "Otherwise implement the requested changes, run `./NixOS/check-nodes.sh` if `NixOS/` is modified, "
                "update `Risk` (0-10) and `Entropy: 0/10` on the PR, and post a concise reply comment on the PR. "
                "If pre-merge repo additions that only `@stefancyliax` can commit are still missing (for example `Agenix` "
                "secrets, SSH keys, or `.github/workflows/*` edits), keep the PR as Draft assigned to `stefancyliax` "
                "(never `bot-stefancyliax`), state what is still missing in the PR comment, and finish with "
                "`STATUS: PR_NEEDS_USER_ACTION`. Otherwise mark a Draft PR Ready for Review if applicable and finish with "
                "`STATUS: PR_UPDATED` (write SUMMARY in concise German using short active sentences, one idea per sentence, "
                "and consistent homelab terms)."
            )
        else:
            lines.append(
                "Remember: stay strictly inside this worktree and write all GitHub issue/PR updates, comments, metrics, "
                "and new docs in pragmatic ASD-STE100 English (no bulk rewrites of untouched doc sections). "
                "First, ALWAYS update the issue body via `gh issue edit` to integrate any new details/answers from comments "
                "and recalculate `**Entropy:** <0-10>/10 — <rationale in English>`. "
                "STRICT ENTROPY GATE: ALL open questions MUST be clarified in the issue before implementation starts. "
                "If ANY open questions remain (`Entropy > 0`), do NOT implement and do NOT create a PR — post concise numbered "
                "clarifying questions in ASD-STE100 English as a comment on the issue (noting `@stefancyliax` can simply reply in "
                "a comment on the issue while `bot-stefancyliax` is assigned) and finish with `STATUS: NEEDS_CLARIFICATION`, "
                "`PR_URL: NONE`, `RISK: N/A`. "
                "Once `Entropy` reaches `0/10` (all open questions clarified), immediately implement the changes in this worktree, "
                "update `docs/` and `README.md`, run `./NixOS/check-nodes.sh` if `NixOS/` is modified, commit & push, "
                "keep issue `Entropy` at `0/10`, and include `Risk` (0-10) on the PR. "
                "If the PR is missing repo-side files that only `@stefancyliax` can add before merge (such as `Agenix` `.age` "
                "secrets, SSH keys, hardware configs, or `.github/workflows/*` edits), open it as a Draft PR (`--draft`), "
                "assign it to `stefancyliax` (never `bot-stefancyliax`), post a clear PR comment listing what is missing and "
                "the exact steps to commit and push to the PR branch, and end with `STATUS: PR_NEEDS_USER_ACTION`. "
                "Otherwise open a Ready-for-Review PR and end with `STATUS: PR_OPENED` "
                "(write SUMMARY in concise German using short active sentences, one idea per sentence, and consistent homelab terms)."
            )
        return "\n".join(lines)

    def build_agy_command(
        self,
        workdir: Path,
        prompt: str,
        conversation_id: str | None,
        *,
        read_only_dirs: tuple[Path, ...] = (),
    ) -> list[str]:
        agy_cmd = [self.config.agy_bin]
        if self.config.agy_project:
            agy_cmd.extend(["--project", self.config.agy_project])
        agy_cmd.extend(
            [
                "--model",
                self.config.agy_model,
                "--dangerously-skip-permissions",
                "--print-timeout",
                self.config.agy_timeout,
                "--output-format",
                "json",
            ]
        )
        if conversation_id:
            agy_cmd.extend(["--conversation", conversation_id])
        agy_cmd.extend(["-p", prompt])

        if not read_only_dirs:
            return agy_cmd

        bwrap_bin = self.config.bwrap_bin or shutil.which("bwrap")
        if not bwrap_bin:
            raise RuntimeError(
                "Read-only issue update requires bwrap, but BWRAP_BIN is not configured or found in PATH"
            )

        cmd = [bwrap_bin, "--dev-bind", "/", "/"]
        for ro_dir in read_only_dirs:
            ro_str = str(ro_dir)
            cmd.extend(["--ro-bind", ro_str, ro_str])
        cmd.extend(["--chdir", str(workdir), "--die-with-parent", "--", *agy_cmd])
        return cmd

    async def run_agy(
        self,
        workdir: Path,
        prompt: str,
        conversation_id: str | None,
        *,
        read_only_dirs: tuple[Path, ...] = (),
    ) -> AgyResult:
        cmd = self.build_agy_command(
            workdir, prompt, conversation_id, read_only_dirs=read_only_dirs
        )

        env = os.environ.copy()
        env["PATH"] = f"/run/current-system/sw/bin:/home/kay/.local/bin:{env.get('PATH', '')}"

        LOG.info(
            "Running agy (cwd=%s, model=%s, resume=%s, readonly=%s)",
            workdir,
            self.config.agy_model,
            conversation_id or "new",
            bool(read_only_dirs),
        )
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(workdir),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(
                proc.communicate(), timeout=self.config.subprocess_timeout
            )
        except asyncio.TimeoutError:
            proc.kill()
            await proc.communicate()
            raise RuntimeError(f"agy timed out after {self.config.agy_timeout}")

        stdout = stdout_b.decode("utf-8", errors="replace")
        stderr = stderr_b.decode("utf-8", errors="replace").strip()

        if proc.returncode != 0:
            detail = stderr or stdout.strip() or f"exit code {proc.returncode}"
            raise RuntimeError(f"agy exited with {proc.returncode}: {detail[:500]}")

        result = parse_agy_output(stdout)
        if result.status and result.status.upper() not in {"SUCCESS", "OK", "COMPLETED"}:
            raise RuntimeError(f"agy returned status {result.status}: {result.response[:500]}")
        return result

    async def _run_agy_with_fallback(
        self,
        trigger: Trigger,
        workdir: Path,
        branch: str | None,
        item: dict[str, Any],
        existing_conv_id: str | None,
        *,
        read_only_dirs: tuple[Path, ...] = (),
    ) -> AgyResult:
        prompt = self.build_prompt(
            trigger, workdir, branch, item, is_followup=existing_conv_id is not None
        )
        try:
            return await self.run_agy(
                workdir, prompt, existing_conv_id, read_only_dirs=read_only_dirs
            )
        except RuntimeError as exc:
            if existing_conv_id is not None:
                LOG.warning(
                    "Resuming conversation %s failed (%s); retrying in a fresh session",
                    existing_conv_id,
                    exc,
                )
                fresh_prompt = self.build_prompt(
                    trigger, workdir, branch, item, is_followup=False
                )
                return await self.run_agy(
                    workdir, fresh_prompt, None, read_only_dirs=read_only_dirs
                )
            raise

    async def process_trigger(self, trigger: Trigger) -> None:
        item_key, item = self.state.get_item_for_trigger(trigger)
        issue_num: int | None = item.get("issue_number")
        is_mention_only = trigger.kind == "issue_mention_update"

        LOG.info("Processing %s on #%d (%s)", trigger.kind, trigger.number, trigger.trigger_id)
        await self.add_reaction(trigger, "eyes")
        if not trigger.is_pr:
            self.processing_issues.add(trigger.number)
            if not is_mention_only:
                await self.set_issue_status(trigger.number, STATUS_IN_PROGRESS)

        try:
            if is_mention_only:
                existing_conv_id: str | None = item.get("refine_conversation_id")
                await self.refresh_repo_readonly_safe()
                result = await self._run_agy_with_fallback(
                    trigger,
                    self.config.repo_dir,
                    None,
                    item,
                    existing_conv_id,
                    read_only_dirs=(self.config.repo_dir,),
                )
                conv_id = result.conversation_id or existing_conv_id
                if conv_id:
                    item["refine_conversation_id"] = conv_id

                footer = parse_footer_fields(result.response)
                entropy = footer.get("entropy")
                if not entropy:
                    iss_data = await self.gh_get(self._repo_path(f"/issues/{trigger.number}"))
                    if isinstance(iss_data, dict):
                        entropy = extract_metric_from_body(
                            str(iss_data.get("body") or ""), "Entropy"
                        )

                if is_entropy_zero(entropy):
                    next_status = STATUS_TODO
                elif entropy:
                    next_status = STATUS_DRAFT
                else:
                    next_status = STATUS_BACKLOG
                await self.set_issue_status(trigger.number, next_status)
                await self.add_reaction(trigger, "+1")
                item["updated_at"] = time.time()
                LOG.info(
                    "Completed mention-only issue update on #%d (Entropy: %s, status=%s, no Matrix notification)",
                    trigger.number,
                    entropy or "unknown",
                    next_status,
                )
                return

            existing_conv_id = item.get("conversation_id")
            wt_path, branch = await self.ensure_worktree(trigger, item)
            item["worktree_path"] = str(wt_path)
            item["branch"] = branch
            item["updated_at"] = time.time()
            self.state.save()

            result = await self._run_agy_with_fallback(
                trigger, wt_path, branch, item, existing_conv_id
            )

            conv_id = result.conversation_id or existing_conv_id
            if conv_id:
                item["conversation_id"] = conv_id

            footer = parse_footer_fields(result.response)
            status = footer.get("status", "").upper()
            pr_obj = await self.find_open_pr_for_branch(branch)
            if trigger.is_pr and pr_obj is None:
                pr_data = await self.gh_get(self._repo_path(f"/pulls/{trigger.number}"))
                if isinstance(pr_data, dict):
                    pr_obj = pr_data

            pr_url = (
                str(pr_obj["html_url"])
                if isinstance(pr_obj, dict) and pr_obj.get("html_url")
                else footer.get("pr_url", "")
            )
            if pr_url.upper() == "NONE":
                pr_url = ""

            if isinstance(pr_obj, dict) and pr_obj.get("number"):
                pr_num = int(pr_obj["number"])
                item["pr_number"] = pr_num
                if issue_num is not None:
                    self.state.pr_to_issue[str(pr_num)] = issue_num

            entropy = footer.get("entropy")
            risk = footer.get("risk")
            if isinstance(pr_obj, dict):
                pr_body = str(pr_obj.get("body") or "")
                entropy = entropy or extract_metric_from_body(pr_body, "Entropy") or "0/10"
                risk = risk or extract_metric_from_body(pr_body, "Risk")
            elif not trigger.is_pr:
                iss_data = await self.gh_get(self._repo_path(f"/issues/{trigger.number}"))
                if isinstance(iss_data, dict):
                    entropy = entropy or extract_metric_from_body(str(iss_data.get("body") or ""), "Entropy")

            summary = footer.get("summary") or (
                result.response.splitlines()[0][:240] if result.response else ""
            )

            if status == "NEEDS_CLARIFICATION":
                if not trigger.is_pr:
                    await self.set_issue_status(trigger.number, STATUS_DRAFT)
                LOG.info(
                    "Clarification needed on #%d (Entropy: %s); status=Draft, questions posted on GitHub, no Matrix notification",
                    trigger.number,
                    entropy or "unknown",
                )
            elif status == "ISSUE_UPDATED" and not trigger.is_pr:
                if item.get("pr_number") and is_entropy_zero(entropy):
                    next_status = STATUS_IN_REVIEW
                elif is_entropy_zero(entropy):
                    next_status = STATUS_TODO
                else:
                    next_status = STATUS_DRAFT
                await self.set_issue_status(trigger.number, next_status)
                await self.add_reaction(trigger, "+1")
                LOG.info(
                    "Issue #%d updated without PR changes (Entropy: %s, status=%s, no Matrix notification)",
                    trigger.number,
                    entropy or "unknown",
                    next_status,
                )
            elif not pr_url and not trigger.is_pr:
                await self.set_issue_status(trigger.number, STATUS_DRAFT)
                LOG.info(
                    "No PR opened for #%d (Entropy: %s); status=Draft, leaving clarification in GitHub comments",
                    trigger.number,
                    entropy or "unknown",
                )
            else:
                needs_user_action = status == "PR_NEEDS_USER_ACTION"
                if not trigger.is_pr:
                    await self.set_issue_status(trigger.number, STATUS_IN_REVIEW)

                if needs_user_action and isinstance(pr_obj, dict):
                    if pr_obj.get("number"):
                        await self.set_pr_assignees(
                            int(pr_obj["number"]), [self.config.allowed_actor]
                        )
                    if not pr_obj.get("draft") and pr_obj.get("node_id"):
                        await self.convert_pr_to_draft(str(pr_obj["node_id"]))

                await self.add_reaction(trigger, "+1" if needs_user_action else "rocket")

                if needs_user_action:
                    icon = "🛠️ PR braucht deine Zuarbeit"
                elif trigger.is_pr or status == "PR_UPDATED":
                    icon = "🔄 PR aktualisiert"
                else:
                    icon = "🚀 PR bereit zum Review"
                pr_title = (
                    str(pr_obj.get("title") or trigger.title)
                    if isinstance(pr_obj, dict)
                    else trigger.title
                )
                pr_label = (
                    f"#{pr_obj['number']}"
                    if isinstance(pr_obj, dict) and pr_obj.get("number")
                    else f"#{trigger.number}"
                )
                target_url = pr_url or trigger.html_url

                if not trigger.is_pr and pr_url and not item.get("issue_pr_commented"):
                    pr_intro = (
                        f"Draft PR opened (assigned to @{self.config.allowed_actor} — manual additions needed before merge): {pr_url}"
                        if needs_user_action
                        else f"PR opened: {pr_url}"
                    )
                    comment_lines = [
                        pr_intro,
                        "",
                        f"- **Entropy:** {entropy or '0/10'}",
                    ]
                    if risk and risk.upper() != "N/A":
                        comment_lines.append(f"- **Risk:** {risk}")
                    await self.post_issue_comment(trigger.number, "\n".join(comment_lines))
                    item["issue_pr_commented"] = True

                plain_lines = [
                    f"{icon}: {pr_label} — {pr_title}",
                    f"Entropy: {entropy or '0/10'}",
                ]
                if risk and risk.upper() != "N/A":
                    plain_lines.append(f"Risk: {risk}")
                plain_lines.extend([summary, target_url])
                plain = "\n".join(plain_lines)

                risk_html = (
                    f"<br><b>Risk:</b> {render_inline_markdown_to_matrix_html(risk)}"
                    if risk and risk.upper() != "N/A"
                    else ""
                )
                formatted = (
                    f"<p><b>{html.escape(icon)}: {html.escape(pr_label)}</b> — {html.escape(pr_title)}<br>"
                    f"<b>Entropy:</b> {render_inline_markdown_to_matrix_html(entropy or '0/10')}"
                    f"{risk_html}<br>"
                    f"{render_inline_markdown_to_matrix_html(summary)}<br>"
                    f'<a href="{html.escape(target_url, quote=True)}">{html.escape(target_url)}</a></p>'
                )
                await self.send_matrix_message(plain, formatted)

            item["updated_at"] = time.time()
            LOG.info("Completed %s on #%d (key=%s)", trigger.kind, trigger.number, item_key)

        except Exception as exc:
            LOG.exception("Failed processing %s on #%d", trigger.kind, trigger.number)
            if not trigger.is_pr and not is_mention_only:
                fallback_status = (
                    trigger.current_status
                    if trigger.current_status and trigger.current_status != STATUS_IN_PROGRESS
                    else STATUS_TODO
                )
                await self.set_issue_status(trigger.number, fallback_status)
            await self.add_reaction(trigger, "confused")
            await self.post_issue_comment(
                trigger.number,
                f"Automation failed: `{exc}`\n\nSee `journalctl -u agy-github-worker` / Grafana Loki for details.",
            )
            plain = (
                f"❌ agy-github-worker Fehler bei #{trigger.number} ({trigger.title}):\n"
                f"{exc}\n"
                f"{trigger.html_url}"
            )
            formatted = (
                f"<p><b>❌ agy-github-worker Fehler bei #{trigger.number}</b> ({html.escape(trigger.title)})<br>"
                f"<code>{html.escape(str(exc))}</code><br>"
                f'<a href="{html.escape(trigger.html_url)}">{html.escape(trigger.html_url)}</a></p>'
            )
            await self.send_matrix_message(plain, formatted)

        finally:
            if not trigger.is_pr:
                self.processing_issues.discard(trigger.number)
            self.state.mark_processed(trigger.trigger_id)
            self.state.save()
            self.enqueued_ids.discard(trigger.trigger_id)

    async def cleanup_worktrees(self) -> None:
        LOG.debug("Running worktree housekeeping")
        changed = False
        for key, item in list(self.state.items.items()):
            wt_str = item.get("worktree_path")
            branch = item.get("branch")
            if not wt_str:
                continue
            wt_path = Path(wt_str)
            should_clean = False

            pr_num = item.get("pr_number")
            issue_num = item.get("issue_number")
            try:
                if pr_num:
                    pr_data = await self.gh_get(self._repo_path(f"/pulls/{pr_num}"))
                    if isinstance(pr_data, dict) and pr_data.get("state") == "closed":
                        should_clean = True
                elif issue_num:
                    iss_data = await self.gh_get(self._repo_path(f"/issues/{issue_num}"))
                    if isinstance(iss_data, dict) and iss_data.get("state") == "closed":
                        should_clean = True
            except Exception as exc:
                LOG.debug("Housekeeping check failed for %s: %s", key, exc)
                continue

            if not should_clean:
                continue

            async with self.git_lock:
                if wt_path.exists():
                    LOG.info("Removing finished worktree %s (%s)", wt_path, key)
                    await self.run_git(
                        self.config.repo_dir, "worktree", "remove", "--force", str(wt_path), check=False
                    )
                await self.run_git(self.config.repo_dir, "worktree", "prune", check=False)
                if branch:
                    await self.run_git(
                        self.config.repo_dir, "branch", "-D", str(branch), check=False
                    )
            item.pop("worktree_path", None)
            item["cleaned_at"] = time.time()
            changed = True

        if changed:
            self.state.save()

    async def enqueue(self, trigger: Trigger) -> bool:
        if self.state.is_processed(trigger.trigger_id) or trigger.trigger_id in self.enqueued_ids:
            return False
        self.enqueued_ids.add(trigger.trigger_id)
        await self.queue.put(trigger)
        LOG.info("Enqueued %s on #%d (%s)", trigger.kind, trigger.number, trigger.trigger_id)
        return True

    async def initial_sync_if_needed(self) -> None:
        if self.state.initialized:
            return
        LOG.info("First startup: marking existing GitHub comments as seen to skip historical backlog")
        now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for endpoint, prefix in (
            ("/issues/comments", "issue_comment"),
            ("/pulls/comments", "pr_review_comment"),
        ):
            data = await self.gh_get(
                self._repo_path(endpoint),
                params={"sort": "updated", "direction": "desc", "per_page": 100},
            )
            if isinstance(data, list):
                for comment in data:
                    cid = comment.get("id")
                    if cid is not None:
                        self.state.mark_processed(f"{prefix}:{cid}")
        self.state.comments_since = now_iso
        self.state.initialized = True
        self.state.save()
        LOG.info("Initial GitHub state initialized (comments_since=%s)", now_iso)

    async def poll_once(self) -> None:
        state_dirty = False
        assigned_in_this_poll: set[int] = set()

        # 1. Check open issues assigned to bot-stefancyliax
        issues = await self.gh_get(
            self._repo_path("/issues"),
            params={"state": "open", "sort": "updated", "direction": "desc", "per_page": 50},
            etag_key="issues",
        )
        if isinstance(issues, list):
            for iss in issues:
                if "pull_request" in iss:
                    continue
                author = str((iss.get("user") or {}).get("login") or "").lower()
                if author not in self.config.allowed_authors:
                    continue
                num = int(iss["number"])
                if num in self.processing_issues:
                    continue
                assignees = {
                    str(a.get("login") or "").lower() for a in (iss.get("assignees") or [])
                }
                if self.config.bot_user.lower() not in assignees:
                    continue

                events = await self.gh_get(
                    self._repo_path(f"/issues/{num}/events"),
                    params={"per_page": 100},
                )
                if not isinstance(events, list):
                    continue

                latest_trigger_id: str | None = None
                for ev in reversed(events):
                    if ev.get("event") != "assigned":
                        continue
                    # GitHub's /issues/{n}/events quirk: for `assigned` events, `actor` is the
                    # assignee, while `assigner` is the user who performed the assignment.
                    who = str((ev.get("assigner") or ev.get("actor") or {}).get("login") or "").lower()
                    if (
                        who == self.config.allowed_actor.lower()
                        and str((ev.get("assignee") or {}).get("login") or "").lower()
                        == self.config.bot_user.lower()
                    ):
                        latest_trigger_id = f"event:{ev['id']}"
                        break

                if latest_trigger_id:
                    enqueued = await self.enqueue(
                        Trigger(
                            trigger_id=latest_trigger_id,
                            kind="issue_assigned",
                            number=num,
                            is_pr=False,
                            title=str(iss.get("title") or ""),
                            html_url=str(iss.get("html_url") or ""),
                            is_assigned=True,
                            current_status=get_issue_status_name(iss),
                        )
                    )
                    if enqueued:
                        assigned_in_this_poll.add(num)

        # 2. Check issue & PR conversation comments by stefancyliax:
        #    - On assigned issues: every comment triggers bot (issue update + Entropy -> PR once 0/10)
        #    - On unassigned issues: only @bot-stefancyliax mentions trigger read-only issue + Entropy update
        #    - On PRs: only @bot-stefancyliax mentions trigger PR follow-up
        since = self.state.comments_since
        params: dict[str, Any] = {"sort": "created", "direction": "asc", "per_page": 50}
        if since:
            params["since"] = since

        issue_comments = await self.gh_get(
            self._repo_path("/issues/comments"), params=params, etag_key="issue_comments"
        )
        max_updated = since
        if isinstance(issue_comments, list):
            for c in issue_comments:
                updated = str(c.get("updated_at") or c.get("created_at") or "")
                if updated and (not max_updated or updated > max_updated):
                    max_updated = updated

                cid = c.get("id")
                trig_id = f"issue_comment:{cid}"
                if cid is None or self.state.is_processed(trig_id) or trig_id in self.enqueued_ids:
                    continue
                author = str((c.get("user") or {}).get("login") or "").lower()
                if author != self.config.allowed_actor.lower():
                    continue
                body = str(c.get("body") or "")
                has_mention = mentions_bot(body, self.config.bot_user)
                seen_unassigned_id = f"issue_comment_seen_unassigned:{cid}"
                if not has_mention and self.state.is_processed(seen_unassigned_id):
                    continue

                num = extract_number_from_api_url(str(c.get("issue_url") or ""))
                if num is None:
                    continue
                if num in assigned_in_this_poll:
                    # The freshly enqueued `issue_assigned` trigger will read all comments on this issue.
                    self.state.mark_processed(trig_id)
                    state_dirty = True
                    continue

                parent = await self.gh_get(self._repo_path(f"/issues/{num}"))
                if not isinstance(parent, dict) or parent.get("state") != "open":
                    self.state.mark_processed(trig_id)
                    state_dirty = True
                    continue
                parent_author = str((parent.get("user") or {}).get("login") or "").lower()
                if parent_author not in self.config.allowed_authors:
                    self.state.mark_processed(trig_id)
                    state_dirty = True
                    continue

                is_pr = "pull_request" in parent
                if is_pr:
                    if not has_mention:
                        self.state.mark_processed(seen_unassigned_id)
                        state_dirty = True
                        continue
                    await self.enqueue(
                        Trigger(
                            trigger_id=trig_id,
                            kind="pr_comment",
                            number=num,
                            is_pr=True,
                            title=str(parent.get("title") or ""),
                            html_url=str(parent.get("html_url") or ""),
                            comment_id=int(cid),
                            comment_body=body,
                            comment_url=str(c.get("html_url") or ""),
                        )
                    )
                    continue

                parent_assignees = {
                    str(a.get("login") or "").lower() for a in (parent.get("assignees") or [])
                }
                is_assigned = self.config.bot_user.lower() in parent_assignees
                parent_status = get_issue_status_name(parent)
                if is_assigned:
                    await self.enqueue(
                        Trigger(
                            trigger_id=trig_id,
                            kind="issue_assigned_comment",
                            number=num,
                            is_pr=False,
                            title=str(parent.get("title") or ""),
                            html_url=str(parent.get("html_url") or ""),
                            is_assigned=True,
                            current_status=parent_status,
                            comment_id=int(cid),
                            comment_body=body,
                            comment_url=str(c.get("html_url") or ""),
                        )
                    )
                elif has_mention:
                    await self.enqueue(
                        Trigger(
                            trigger_id=trig_id,
                            kind="issue_mention_update",
                            number=num,
                            is_pr=False,
                            title=str(parent.get("title") or ""),
                            html_url=str(parent.get("html_url") or ""),
                            is_assigned=False,
                            current_status=parent_status,
                            comment_id=int(cid),
                            comment_body=body,
                            comment_url=str(c.get("html_url") or ""),
                        )
                    )
                else:
                    # Remember this non-mention comment on an unassigned issue so it never
                    # fires retroactively if the issue is assigned later, while still allowing
                    # an edit that adds `@bot-stefancyliax` to trigger.
                    self.state.mark_processed(seen_unassigned_id)
                    state_dirty = True

        # 3. Check inline PR review comments mentioning @bot
        review_comments = await self.gh_get(
            self._repo_path("/pulls/comments"), params=params, etag_key="pr_comments"
        )
        if isinstance(review_comments, list):
            for c in review_comments:
                updated = str(c.get("updated_at") or c.get("created_at") or "")
                if updated and (not max_updated or updated > max_updated):
                    max_updated = updated

                cid = c.get("id")
                trig_id = f"pr_review_comment:{cid}"
                if cid is None or self.state.is_processed(trig_id) or trig_id in self.enqueued_ids:
                    continue
                author = str((c.get("user") or {}).get("login") or "").lower()
                if author != self.config.allowed_actor.lower():
                    continue
                body = str(c.get("body") or "")
                if not mentions_bot(body, self.config.bot_user):
                    continue

                pr_num = extract_number_from_api_url(str(c.get("pull_request_url") or ""))
                if pr_num is None:
                    continue
                pr_data = await self.gh_get(self._repo_path(f"/pulls/{pr_num}"))
                if not isinstance(pr_data, dict) or pr_data.get("state") != "open":
                    self.state.mark_processed(trig_id)
                    state_dirty = True
                    continue
                pr_author = str((pr_data.get("user") or {}).get("login") or "").lower()
                if pr_author not in self.config.allowed_authors:
                    self.state.mark_processed(trig_id)
                    state_dirty = True
                    continue

                await self.enqueue(
                    Trigger(
                        trigger_id=trig_id,
                        kind="pr_review_comment",
                        number=pr_num,
                        is_pr=True,
                        title=str(pr_data.get("title") or ""),
                        html_url=str(pr_data.get("html_url") or ""),
                        comment_id=int(cid),
                        comment_body=body,
                        comment_url=str(c.get("html_url") or ""),
                        review_path=str(c.get("path") or "") or None,
                        review_line=c.get("line") or c.get("original_line"),
                        review_diff_hunk=str(c.get("diff_hunk") or "") or None,
                    )
                )

        if max_updated and max_updated != self.state.comments_since:
            # Keep a small overlap window (10s) so clock skew never skips comments;
            # processed_triggers prevents duplicate runs.
            try:
                parsed_dt = dt.datetime.fromisoformat(max_updated.replace("Z", "+00:00"))
                watermark = (parsed_dt - dt.timedelta(seconds=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
                if watermark != self.state.comments_since:
                    self.state.comments_since = watermark
                    self.etags.pop("issue_comments", None)
                    self.etags.pop("pr_comments", None)
                    state_dirty = True
            except ValueError:
                pass

        if state_dirty:
            self.state.save()

    async def worker_loop(self) -> None:
        last_housekeeping = time.time()
        while not self.stop_event.is_set():
            try:
                trigger = await asyncio.wait_for(self.queue.get(), timeout=2.0)
            except asyncio.TimeoutError:
                if time.time() - last_housekeeping >= HOUSEKEEPING_INTERVAL_SECONDS:
                    await self.cleanup_worktrees()
                    last_housekeeping = time.time()
                continue
            try:
                await self.process_trigger(trigger)
            finally:
                self.queue.task_done()

    async def poll_loop(self) -> None:
        backoff = 5.0
        while not self.stop_event.is_set():
            try:
                await self.initial_sync_if_needed()
                break
            except Exception as exc:
                LOG.warning("Startup sync failed (%s); retrying in %.0fs", exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 60.0)

        backoff = 5.0
        while not self.stop_event.is_set():
            try:
                await self.poll_once()
                backoff = 5.0
                await asyncio.wait_for(self.stop_event.wait(), timeout=self.config.poll_interval)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOG.warning("Poll error (%s); retrying in %.0fs", exc, backoff)
                try:
                    await asyncio.wait_for(self.stop_event.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(backoff * 2.0, 120.0)

    async def run(self) -> None:
        self.config.state_dir.mkdir(parents=True, exist_ok=True)
        self.config.worktrees_dir.mkdir(parents=True, exist_ok=True)
        LOG.info(
            "Starting agy-github-worker for %s (bot=%s, allowed=%s, model=%s, poll=%.0fs)",
            self.config.github_repo,
            self.config.bot_user,
            self.config.allowed_actor,
            self.config.agy_model,
            self.config.poll_interval,
        )
        worker = asyncio.create_task(self.worker_loop(), name="github-worker")
        poller = asyncio.create_task(self.poll_loop(), name="github-poller")
        try:
            await self.stop_event.wait()
        finally:
            poller.cancel()
            worker.cancel()
            await asyncio.gather(poller, worker, return_exceptions=True)
            await self.close()


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    config = Config.from_env()
    worker = GitHubWorker(config)

    async def _run() -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, worker.stop_event.set)
        await worker.run()

    asyncio.run(_run())


if __name__ == "__main__":
    main()
