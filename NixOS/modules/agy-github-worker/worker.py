#!/usr/bin/env python3
"""GitHub issue-to-PR worker for Antigravity (agy) on agent-node.

Polls `stefancyliax/homelab` (ETag-cached, no public ingress) for triggers strictly
from `stefancyliax` and orchestrates three specialized agents plus deterministic checks:
- 1. Spec agent (`homelab-spec`, `bwrap` read-only, `bot-stefancyliax`): clarifies
  requirements on unassigned `@bot-stefancyliax` mentions and assigned issues, updates
  the issue body, and scores `Entropy` (0-10) until `0/10`.
- 2. Implementation agent (`homelab-implement`, isolated Git worktree, `bot-stefancyliax`):
  implements clarified issues (`Entropy: 0/10`), fixes deterministic check failures or
  `REQUEST_CHANGES` review findings, handles PR assignment (`pr_assigned`) and PR
  comments (every comment on PRs assigned to `bot-stefancyliax` without `@mention`;
  `@bot-stefancyliax` mentions on other PRs), and opens either a Ready-for-Review PR
  assigned to `bot-stefancyliax` or a Draft PR assigned to `stefancyliax`
  (`PR_NEEDS_USER_ACTION`) when pre-merge repo additions are required.
- 3. Deterministic checks (`worker.py`): runs `./NixOS/check-nodes.sh` (for `NixOS/`
  edits), `pytest`, `python3 -m py_compile`, and `bash -n`, feeding failures back to
  Implementation within `MAX_FIX_LOOPS`.
- 4. Review & Risk agent (`homelab-review-risk`, fresh `bwrap` read-only context,
  `homelab-reviewer[bot]` GitHub App with automatic quota fallback): audits every new
  commit (`pr.head.sha`) on open PRs, submits a native PR review (`APPROVE`,
  `REQUEST_CHANGES`, or `COMMENT`), emits a `Review & Risk` GitHub Check Run with an
  independent `Risk` score (0-10), and triggers up to `MAX_FIX_LOOPS` automatic fix
  loops on PRs assigned to `bot-stefancyliax` before escalating and reassigning to
  `@stefancyliax`.

Posts Matrix notifications to the Homelab room via `@agy` when a PR is opened,
updated, escalated, or on worker errors. Tracks workflow progress with native GitHub
issue states (`Draft` -> `Backlog` -> `Todo` -> `In progress` -> `In review` -> `Done`
on merge), deterministically syncs the yellow `needs-manual-steps` label across open PRs
from `stefancyliax` and `bot-stefancyliax` based on `## Manual Steps` and
`## Operational Notes / Manual Steps`, and cleans up worktrees once PRs or issues close.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import html
import importlib.util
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

try:
    import jwt
except ModuleNotFoundError:  # pragma: no cover - optional outside NixOS Python env
    jwt = None  # type: ignore[assignment]

_SHARED_LIB = Path(__file__).resolve().parent.parent / "lib"
if _SHARED_LIB.is_dir() and str(_SHARED_LIB) not in sys.path:
    sys.path.insert(0, str(_SHARED_LIB))

from matrix_format import render_inline_markdown_to_matrix_html  # noqa: E402

LOG = logging.getLogger("agy-github-worker")

MAX_PROCESSED_TRIGGERS = 2000
MAX_TRACKED_ITEMS = 500
HOUSEKEEPING_INTERVAL_SECONDS = 3600
CHECK_STEP_TIMEOUT_SECONDS = 900.0
CHECK_OUTPUT_LIMIT = 4000
STATUS_DRAFT = "Draft"
STATUS_BACKLOG = "Backlog"
STATUS_TODO = "Todo"
STATUS_IN_PROGRESS = "In progress"
STATUS_IN_REVIEW = "In review"
CHECK_RUN_NAME = "Review & Risk"
MANUAL_STEPS_LABEL = "needs-manual-steps"
MANUAL_STEPS_LABEL_COLOR = "fbca04"
MANUAL_STEPS_LABEL_DESCRIPTION = "Pull request requires manual steps before or after merge"

MANUAL_STEPS_HEADINGS = frozenset(
    {
        "manual steps",
        "operational notes / manual steps",
    }
)
NON_SUBSTANTIVE_MANUAL_STEP_RE = re.compile(
    r"^(?:"
    r"[-–—]+"
    r"|none(?:\s+(?:required|needed|necessary|expected))?"
    r"|nothing(?:\s+(?:required|needed|necessary|expected))?"
    r"|n/?a|not\s+applicable"
    r"|no\s+(?:manual\s+)?(?:steps?|actions?|intervention|work|changes|reboots?)"
    r"(?:\s+or\s+(?:manual\s+)?(?:steps?|actions?|reboots?))?"
    r"(?:\s+(?:are|is))?"
    r"(?:\s+(?:required|needed|necessary|expected))?"
    r"|no\s+operational\s+notes(?:\s*(?:/|or)\s*manual\s+steps)?"
    r"(?:\s+(?:are|is))?"
    r"(?:\s+(?:required|needed|necessary|expected))?"
    r")$",
    re.IGNORECASE,
)
TEMPLATE_INSTRUCTION_RE = re.compile(
    r"^(?:"
    r"include\s+only\s+when\s+needed\b.*"
    r"|omit\s+(?:this\s+section\s+)?(?:if|when)\b.*"
    r"|remove\s+(?:this\s+section\s+)?(?:if|when)\b.*"
    r"|list\s+(?:any\s+)?manual\s+steps\b.*"
    r"|separate\s+pre-merge\b.*"
    r")$",
    re.IGNORECASE,
)

QUOTA_ERROR_RE = re.compile(
    r"(?:\b429\b|quota|RESOURCE_EXHAUSTED|rate[\s_-]*limit|capacity|overloaded)",
    re.IGNORECASE,
)


def parse_duration_seconds(value: str, default: float = 1200.0) -> float:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smh]?)\s*", value)
    if not match:
        return default
    amount = float(match.group(1))
    unit = match.group(2)
    multiplier = {"": 1.0, "s": 1.0, "m": 60.0, "h": 3600.0}[unit]
    return amount * multiplier


def is_quota_or_capacity_error(message: str) -> bool:
    return bool(message and QUOTA_ERROR_RE.search(message))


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


def _normalize_heading_title(raw_title: str) -> str:
    cleaned = raw_title.strip().rstrip("#").strip().rstrip(":").strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    cleaned = re.sub(r"\s*/\s*", " / ", cleaned)
    return cleaned.lower()


def _fence_marker(line: str) -> tuple[str, int] | None:
    match = re.match(r"^\s*(`{3,}|~{3,})", line)
    if not match:
        return None
    seq = match.group(1)
    return seq[0], len(seq)


def extract_manual_steps_sections(body: str | None) -> list[str]:
    """Extract text under `## Manual Steps` and `## Operational Notes / Manual Steps`."""
    if not body:
        return []

    sections: list[str] = []
    current_lines: list[str] = []
    active_level: int | None = None
    fence_char: str | None = None
    fence_len = 0

    for line in body.splitlines():
        fence = _fence_marker(line)
        if fence is not None:
            f_char, f_len = fence
            if fence_char is None:
                fence_char = f_char
                fence_len = f_len
            elif f_char == fence_char and f_len >= fence_len and re.fullmatch(
                rf"\s*{re.escape(fence_char)}{{{fence_len},}}\s*", line
            ):
                fence_char = None
                fence_len = 0
            if active_level is not None:
                current_lines.append(line)
            continue

        if fence_char is not None:
            if active_level is not None:
                current_lines.append(line)
            continue

        heading_match = re.match(r"^\s*(#{1,6})\s+(.+?)\s*$", line)
        if heading_match:
            level = len(heading_match.group(1))
            norm_title = _normalize_heading_title(heading_match.group(2))
            if active_level is not None and level <= active_level:
                sections.append("\n".join(current_lines))
                current_lines = []
                active_level = None
            if active_level is None:
                if level in (2, 3) and norm_title in MANUAL_STEPS_HEADINGS:
                    active_level = level
                    current_lines = []
            else:
                current_lines.append(line)
            continue

        if active_level is not None:
            current_lines.append(line)

    if active_level is not None:
        sections.append("\n".join(current_lines))

    return sections


def _strip_outer_wrappers(text: str) -> str:
    value = text.strip()
    pairs = (("*", "*"), ("_", "_"), ("`", "`"), ("(", ")"), ("[", "]"), ('"', '"'), ("'", "'"))
    changed = True
    while changed and len(value) >= 2:
        changed = False
        for left, right in pairs:
            if value.startswith(left) and value.endswith(right):
                value = value[len(left) : -len(right)].strip()
                changed = True
                break
    return value


def _section_has_substantive_manual_steps(section_text: str) -> bool:
    without_comments = re.sub(r"<!--.*?-->", "", section_text, flags=re.DOTALL)
    fence_char: str | None = None
    fence_len = 0

    for line in without_comments.splitlines():
        fence = _fence_marker(line)
        if fence is not None:
            f_char, f_len = fence
            if fence_char is None:
                fence_char = f_char
                fence_len = f_len
            elif f_char == fence_char and f_len >= fence_len and re.fullmatch(
                rf"\s*{re.escape(fence_char)}{{{fence_len},}}\s*", line
            ):
                fence_char = None
                fence_len = 0
            continue

        stripped = line.strip()
        if not stripped:
            continue

        if fence_char is not None:
            return True

        if re.fullmatch(r"(?:[-*_]\s*){3,}", stripped):
            continue
        if re.match(r"^#{1,6}\s+", stripped):
            continue

        cleaned = re.sub(r"^(?:>\s*)+", "", stripped)
        cleaned = re.sub(r"^(?:[-*+]|\d+[.)])\s+", "", cleaned)
        cleaned = re.sub(r"^\[[ xX]\]\s+", "", cleaned)
        cleaned = cleaned.strip()
        if not cleaned:
            continue

        if re.fullmatch(r"<[^>]+>", cleaned):
            continue

        normalized = re.sub(r"\s+", " ", _strip_outer_wrappers(cleaned)).strip(" .!:;").lower()
        if not normalized:
            continue
        if NON_SUBSTANTIVE_MANUAL_STEP_RE.fullmatch(normalized):
            continue
        if TEMPLATE_INSTRUCTION_RE.fullmatch(normalized):
            continue

        return True

    return False


def pr_requires_manual_steps(body: str | None) -> bool:
    """Return True when a PR body contains substantive entries under a manual-steps heading."""
    for section in extract_manual_steps_sections(body):
        if _section_has_substantive_manual_steps(section):
            return True
    return False


def pr_has_label(pr_obj: dict[str, Any], label_name: str) -> bool:
    target = label_name.lower()
    for lbl in pr_obj.get("labels") or []:
        if isinstance(lbl, dict):
            name = str(lbl.get("name") or "").lower()
        else:
            name = str(lbl or "").lower()
        if name == target:
            return True
    return False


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
    agy_spec_model: str
    agy_impl_model: str
    agy_review_model: str
    agy_review_fallback_model: str
    max_fix_loops: int
    agy_timeout: str
    subprocess_timeout: float
    agy_project: str | None
    matrix_homeserver: str
    matrix_access_token: str
    matrix_room_id: str
    bwrap_bin: str | None = None
    gh_app_id: str | None = None
    gh_app_private_key_file: Path | None = None
    gh_app_installation_id: str | None = None

    @property
    def agy_model(self) -> str:
        return self.agy_impl_model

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

        legacy_model = os.environ.get("AGY_MODEL", "gemini-4-neon-high").strip() or "gemini-4-neon-high"
        spec_model = os.environ.get("AGY_SPEC_MODEL", "").strip() or legacy_model
        impl_model = os.environ.get("AGY_IMPL_MODEL", "").strip() or legacy_model
        review_model = os.environ.get("AGY_REVIEW_MODEL", "claude-opus-5-5-high").strip() or "claude-opus-5-5-high"
        review_fallback_model = (
            os.environ.get("AGY_REVIEW_FALLBACK_MODEL", "gemini-4-neon-xhigh").strip()
            or "gemini-4-neon-xhigh"
        )
        try:
            max_fix_loops = max(0, int(os.environ.get("MAX_FIX_LOOPS", "3").strip() or "3"))
        except ValueError:
            max_fix_loops = 3

        app_id = (
            os.environ.get("GH_APP_REVIEWER_ID", "").strip()
            or os.environ.get("GITHUB_APP_ID", "").strip()
            or None
        )
        app_key_raw = (
            os.environ.get("GH_APP_REVIEWER_PRIVATE_KEY_FILE", "").strip()
            or os.environ.get("GITHUB_APP_PRIVATE_KEY_FILE", "").strip()
        )
        app_install_id = (
            os.environ.get("GH_APP_REVIEWER_INSTALLATION_ID", "").strip()
            or os.environ.get("GITHUB_APP_INSTALLATION_ID", "").strip()
            or None
        )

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
            agy_spec_model=spec_model,
            agy_impl_model=impl_model,
            agy_review_model=review_model,
            agy_review_fallback_model=review_fallback_model,
            max_fix_loops=max_fix_loops,
            agy_timeout=timeout_str,
            subprocess_timeout=parse_duration_seconds(timeout_str, default=1200.0) + 120.0,
            agy_project=project_raw or None,
            matrix_homeserver=os.environ.get("MATRIX_HOMESERVER", "http://10.1.23.12:8008").rstrip("/"),
            matrix_access_token=matrix_token,
            matrix_room_id=matrix_room_id,
            bwrap_bin=os.environ.get("BWRAP_BIN", "").strip() or None,
            gh_app_id=app_id,
            gh_app_private_key_file=Path(app_key_raw) if app_key_raw else None,
            gh_app_installation_id=app_install_id,
        )


class GitHubAppAuth:
    """Signs local GitHub App JWTs and exchanges them for 1-hour installation tokens."""

    def __init__(
        self,
        app_id: str | None,
        private_key_file: Path | None,
        installation_id: str | None = None,
    ) -> None:
        self.app_id = app_id.strip() if app_id else None
        self.private_key_file = private_key_file
        self.installation_id = installation_id.strip() if installation_id else None
        self._cached_token: str | None = None
        self._token_expires_at: float = 0.0

    def is_configured(self) -> bool:
        return bool(
            self.app_id
            and self.private_key_file is not None
            and self.private_key_file.is_file()
        )

    def build_jwt(self, now: float | None = None) -> str:
        if not self.is_configured():
            raise RuntimeError("GitHub App reviewer credentials are not configured")
        if jwt is None:
            raise RuntimeError("PyJWT is required for GitHub App authentication")
        assert self.private_key_file is not None
        assert self.app_id is not None

        ts = int(now if now is not None else time.time())
        private_key = self.private_key_file.read_text(encoding="utf-8")
        payload = {
            "iat": ts - 60,
            "exp": ts + 540,
            "iss": self.app_id,
        }
        encoded = jwt.encode(payload, private_key, algorithm="RS256")
        if isinstance(encoded, bytes):
            return encoded.decode("utf-8")
        return str(encoded)

    async def get_installation_token(
        self,
        http_client: httpx.AsyncClient,
        repo: str,
        *,
        now: float | None = None,
    ) -> str:
        ts = now if now is not None else time.time()
        if self._cached_token and ts < (self._token_expires_at - 120.0):
            return self._cached_token

        app_jwt = self.build_jwt(now=ts)
        jwt_headers = {
            "Authorization": f"Bearer {app_jwt}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

        if not self.installation_id:
            inst_resp = await http_client.get(
                f"/repos/{repo}/installation",
                headers=jwt_headers,
            )
            inst_resp.raise_for_status()
            inst_data = inst_resp.json()
            inst_id = inst_data.get("id") if isinstance(inst_data, dict) else None
            if not inst_id:
                raise RuntimeError(f"Could not resolve GitHub App installation for {repo}")
            self.installation_id = str(inst_id)

        tok_resp = await http_client.post(
            f"/app/installations/{self.installation_id}/access_tokens",
            headers=jwt_headers,
        )
        tok_resp.raise_for_status()
        tok_data = tok_resp.json()
        token = str(tok_data.get("token") or "").strip() if isinstance(tok_data, dict) else ""
        if not token:
            raise RuntimeError("GitHub App installation token response missing 'token'")

        expires_at_raw = tok_data.get("expires_at") if isinstance(tok_data, dict) else None
        expires_ts = ts + 3600.0
        if isinstance(expires_at_raw, str) and expires_at_raw:
            try:
                parsed = dt.datetime.fromisoformat(expires_at_raw.replace("Z", "+00:00"))
                expires_ts = parsed.timestamp()
            except ValueError:
                pass

        self._cached_token = token
        self._token_expires_at = expires_ts
        return token


@dataclasses.dataclass
class AgyResult:
    response: str
    conversation_id: str | None
    status: str | None
    raw_stdout: str


@dataclasses.dataclass
class CheckStepResult:
    name: str
    command: str
    passed: bool
    returncode: int
    output: str


@dataclasses.dataclass
class DeterministicCheckReport:
    changed_files: list[str]
    results: list[CheckStepResult]

    @property
    def passed(self) -> bool:
        return all(step.passed for step in self.results)

    def format_markdown(self) -> str:
        if not self.results:
            return "No deterministic checks were required for the changed files."
        lines: list[str] = []
        for step in self.results:
            icon = "PASS" if step.passed else "FAIL"
            lines.append(f"- **{step.name}** (`{step.command}`): {icon} (exit {step.returncode})")
            if not step.passed and step.output:
                trimmed = step.output[-CHECK_OUTPUT_LIMIT:]
                lines.append("```text")
                lines.append(trimmed)
                lines.append("```")
        return "\n".join(lines)


@dataclasses.dataclass
class ReviewOutcome:
    verdict: str  # APPROVE | REQUEST_CHANGES | COMMENT
    risk: str
    check_summary: str
    summary_de: str
    review_body: str
    model_used: str
    used_fallback: bool = False
    fallback_from: str | None = None
    fallback_reason: str | None = None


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


def extract_delimited_section(text: str, tag: str) -> str | None:
    pattern = re.compile(
        rf"<<<{re.escape(tag)}>>>\s*\n?(.*?)\n?\s*<<<END_{re.escape(tag)}>>>",
        re.DOTALL,
    )
    match = pattern.search(text)
    if match:
        return match.group(1).strip()
    return None


def parse_review_output(
    text: str,
    *,
    model_used: str,
    used_fallback: bool = False,
    fallback_from: str | None = None,
    fallback_reason: str | None = None,
) -> ReviewOutcome:
    raw_verdict = (extract_delimited_section(text, "VERDICT") or "").strip().upper()
    if raw_verdict not in {"APPROVE", "REQUEST_CHANGES", "COMMENT"}:
        verdict_match = re.search(r"\b(APPROVE|REQUEST_CHANGES|COMMENT)\b", raw_verdict)
        raw_verdict = verdict_match.group(1) if verdict_match else "COMMENT"

    review_body = extract_delimited_section(text, "REVIEW_BODY") or text.strip()
    risk = (
        extract_delimited_section(text, "RISK")
        or extract_metric_from_body(review_body, "Risk")
        or "5/10 — Review did not return an explicit Risk score"
    )
    check_summary = (
        extract_delimited_section(text, "CHECK_SUMMARY")
        or f"Review & Risk completed with verdict `{raw_verdict}` and Risk `{risk}`."
    )
    summary_de = (
        extract_delimited_section(text, "SUMMARY_DE")
        or f"Review & Risk abgeschlossen ({raw_verdict}, Risk: {risk})."
    )

    return ReviewOutcome(
        verdict=raw_verdict,
        risk=risk,
        check_summary=check_summary,
        summary_de=summary_de,
        review_body=review_body,
        model_used=model_used,
        used_fallback=used_fallback,
        fallback_from=fallback_from,
        fallback_reason=fallback_reason,
    )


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
    kind: str  # issue_assigned | issue_assigned_comment | issue_mention_update | pr_assigned | pr_comment | pr_review_comment | pr_commit_review
    number: int  # issue or PR number
    is_pr: bool
    title: str
    html_url: str
    is_assigned: bool = False
    is_bot_pr: bool = False
    current_status: str | None = None
    comment_id: int | None = None
    comment_body: str | None = None
    comment_url: str | None = None
    review_path: str | None = None
    review_line: int | None = None
    review_diff_hunk: str | None = None
    head_sha: str | None = None
    head_ref: str | None = None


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

    def peek_item_for_pr(self, pr_number: int) -> dict[str, Any] | None:
        linked_issue = self.pr_to_issue.get(str(pr_number))
        if linked_issue is not None and f"issue:{linked_issue}" in self.items:
            return self.items[f"issue:{linked_issue}"]
        return self.items.get(f"pr:{pr_number}")

    def get_item_for_pr(self, pr_number: int) -> tuple[str, dict[str, Any]]:
        linked_issue = self.pr_to_issue.get(str(pr_number))
        if linked_issue is not None and f"issue:{linked_issue}" in self.items:
            key = f"issue:{linked_issue}"
            return key, self.items[key]
        key = f"pr:{pr_number}"
        return key, self.items.setdefault(key, {"pr_number": pr_number})

    def get_item_for_trigger(self, trigger: Trigger) -> tuple[str, dict[str, Any]]:
        if trigger.is_pr:
            return self.get_item_for_pr(trigger.number)
        key = f"issue:{trigger.number}"
        return key, self.items.setdefault(key, {"issue_number": trigger.number})


class GitHubWorker:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.state = StateStore(config.state_dir / "state.json")
        self.queue: asyncio.Queue[Trigger] = asyncio.Queue()
        self.enqueued_ids: set[str] = set()
        self.processing_issues: set[int] = set()
        self.processing_prs: set[int] = set()
        self.etags: dict[str, str] = {}
        self.git_lock = asyncio.Lock()
        self.stop_event = asyncio.Event()
        self._manual_steps_label_ensured: bool = False

        self.app_auth = GitHubAppAuth(
            app_id=config.gh_app_id,
            private_key_file=config.gh_app_private_key_file,
            installation_id=config.gh_app_installation_id,
        )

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

    def _is_assigned_to_bot(self, obj: dict[str, Any]) -> bool:
        assignees = {
            str(a.get("login") or "").lower() for a in (obj.get("assignees") or [])
        }
        return self.config.bot_user.lower() in assignees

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
        if trigger.kind == "pr_commit_review":
            return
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

    async def ensure_manual_steps_label(self) -> bool:
        """Ensure the yellow `needs-manual-steps` label exists in the repository."""
        if self._manual_steps_label_ensured:
            return True

        encoded = urllib.parse.quote(MANUAL_STEPS_LABEL, safe="")
        try:
            resp = await self.gh_http.get(self._repo_path(f"/labels/{encoded}"))
            if resp.status_code == 200:
                self._manual_steps_label_ensured = True
                return True
            if resp.status_code != 404:
                LOG.warning(
                    "ensure_manual_steps_label GET returned %s: %s",
                    resp.status_code,
                    resp.text[:200],
                )
                return False

            create_resp = await self.gh_http.post(
                self._repo_path("/labels"),
                json={
                    "name": MANUAL_STEPS_LABEL,
                    "color": MANUAL_STEPS_LABEL_COLOR,
                    "description": MANUAL_STEPS_LABEL_DESCRIPTION,
                },
            )
            if create_resp.status_code in (200, 201):
                LOG.info(
                    "Created label %r (#%s) in %s",
                    MANUAL_STEPS_LABEL,
                    MANUAL_STEPS_LABEL_COLOR,
                    self.config.github_repo,
                )
                self._manual_steps_label_ensured = True
                return True
            if create_resp.status_code == 422 and "already_exists" in create_resp.text.lower():
                self._manual_steps_label_ensured = True
                return True
            LOG.warning(
                "ensure_manual_steps_label POST returned %s: %s",
                create_resp.status_code,
                create_resp.text[:200],
            )
            return False
        except Exception as exc:
            LOG.warning("ensure_manual_steps_label failed: %s", exc)
            return False

    async def add_pr_label(self, pr_number: int, label_name: str) -> bool:
        try:
            resp = await self.gh_http.post(
                self._repo_path(f"/issues/{pr_number}/labels"),
                json={"labels": [label_name]},
            )
            if resp.status_code < 400:
                return True
            LOG.warning(
                "add_pr_label(%s, %r) returned %s: %s",
                pr_number,
                label_name,
                resp.status_code,
                resp.text[:200],
            )
            return False
        except Exception as exc:
            LOG.warning("add_pr_label(%s, %r) failed: %s", pr_number, label_name, exc)
            return False

    async def remove_pr_label(self, pr_number: int, label_name: str) -> bool:
        encoded = urllib.parse.quote(label_name, safe="")
        try:
            resp = await self.gh_http.delete(
                self._repo_path(f"/issues/{pr_number}/labels/{encoded}")
            )
            if resp.status_code in (200, 204, 404):
                return True
            LOG.warning(
                "remove_pr_label(%s, %r) returned %s: %s",
                pr_number,
                label_name,
                resp.status_code,
                resp.text[:200],
            )
            return False
        except Exception as exc:
            LOG.warning("remove_pr_label(%s, %r) failed: %s", pr_number, label_name, exc)
            return False

    async def sync_pr_manual_steps_label(self, pr_obj: dict[str, Any]) -> bool:
        """Deterministically add or remove `needs-manual-steps` on an open PR."""
        pr_num = pr_obj.get("number")
        if not pr_num:
            return False

        needs_label = pr_requires_manual_steps(str(pr_obj.get("body") or ""))
        has_label = pr_has_label(pr_obj, MANUAL_STEPS_LABEL)
        if needs_label == has_label:
            return False

        if needs_label:
            if not await self.ensure_manual_steps_label():
                return False
            added = await self.add_pr_label(int(pr_num), MANUAL_STEPS_LABEL)
            if added:
                LOG.info("Added label %r to PR #%d", MANUAL_STEPS_LABEL, int(pr_num))
            return added

        removed = await self.remove_pr_label(int(pr_num), MANUAL_STEPS_LABEL)
        if removed:
            LOG.info("Removed label %r from PR #%d", MANUAL_STEPS_LABEL, int(pr_num))
        return removed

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

    async def submit_pr_review(
        self,
        pr_number: int,
        commit_sha: str,
        event: str,
        body: str,
    ) -> dict[str, Any] | None:
        """Submit a native GitHub PR review as `homelab-reviewer[bot]` (or fallback COMMENT)."""
        if self.app_auth.is_configured():
            token = await self.app_auth.get_installation_token(self.gh_http, self.config.github_repo)
            resp = await self.gh_http.post(
                self._repo_path(f"/pulls/{pr_number}/reviews"),
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "commit_id": commit_sha,
                    "event": event,
                    "body": body,
                },
            )
            resp.raise_for_status()
            data = resp.json()
            return data if isinstance(data, dict) else None

        LOG.warning(
            "homelab-reviewer GitHub App is not provisioned yet; posting COMMENT review on PR #%d as %s",
            pr_number,
            self.config.bot_user,
        )
        fallback_note = (
            f"> **Notice:** `homelab-reviewer[bot]` is not provisioned yet (`GH_APP_REVIEWER_ID` / "
            f"`gh-app-reviewer.age`). Posted as `COMMENT` via `{self.config.bot_user}` "
            f"(evaluated verdict: `{event}`).\n\n"
        )
        resp = await self.gh_http.post(
            self._repo_path(f"/pulls/{pr_number}/reviews"),
            json={
                "commit_id": commit_sha,
                "event": "COMMENT",
                "body": fallback_note + body,
            },
        )
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, dict) else None

    async def create_check_run(
        self,
        head_sha: str,
        *,
        conclusion: str,
        title: str,
        summary: str,
        text: str,
        name: str = CHECK_RUN_NAME,
    ) -> dict[str, Any] | None:
        """Emit a GitHub Check Run (`Review & Risk`) via `homelab-reviewer[bot]`."""
        if not self.app_auth.is_configured():
            LOG.warning(
                "Skipping Check Run %r on %s: homelab-reviewer GitHub App is not provisioned yet",
                name,
                head_sha[:8],
            )
            return None

        token = await self.app_auth.get_installation_token(self.gh_http, self.config.github_repo)
        completed_at = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        resp = await self.gh_http.post(
            self._repo_path("/check-runs"),
            headers={"Authorization": f"Bearer {token}"},
            json={
                "name": name,
                "head_sha": head_sha,
                "status": "completed",
                "conclusion": conclusion,
                "completed_at": completed_at,
                "output": {
                    "title": title[:255],
                    "summary": summary[:65535],
                    "text": text[:65535],
                },
            },
        )
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, dict) else None

    async def find_open_pr_for_branch(self, branch: str) -> dict[str, Any] | None:
        data = await self.gh_get(
            self._repo_path("/pulls"),
            params={"state": "open", "head": f"{self.config.repo_owner}:{branch}"},
        )
        if isinstance(data, list) and data:
            return data[0]
        return None

    async def run_subprocess(
        self,
        cmd: list[str],
        *,
        cwd: Path,
        timeout: float = CHECK_STEP_TIMEOUT_SECONDS,
    ) -> tuple[int, str, str]:
        env = os.environ.copy()
        env["PATH"] = f"/home/kay/.local/bin:/run/current-system/sw/bin:{env.get('PATH', '')}"
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(cwd),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.communicate()
            return 124, "", f"Command timed out after {timeout:.0f}s: {' '.join(cmd)}"
        out = out_b.decode("utf-8", errors="replace").strip()
        err = err_b.decode("utf-8", errors="replace").strip()
        return proc.returncode or 0, out, err

    async def run_git(self, cwd: Path, *args: str, check: bool = True) -> tuple[int, str, str]:
        rc, out, err = await self.run_subprocess(["git", *args], cwd=cwd, timeout=180.0)
        if check and rc != 0:
            raise RuntimeError(f"git {' '.join(args)} failed ({rc}): {err or out}")
        return rc, out, err

    async def ensure_worktree(self, trigger: Trigger, item: dict[str, Any]) -> tuple[Path, str]:
        self.config.worktrees_dir.mkdir(parents=True, exist_ok=True)
        async with self.git_lock:
            await self.run_git(self.config.repo_dir, "fetch", "origin", "--prune")

            existing_wt_str = item.get("worktree_path")
            existing_branch = item.get("branch")

            if trigger.is_pr:
                head_ref = trigger.head_ref
                if not head_ref:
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
                                wt_path, "reset", "--hard", f"origin/{head_ref}", check=False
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
        """Fast-forward the clean main checkout so read-only Spec runs see latest docs."""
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

    async def get_changed_files(self, workdir: Path, base_ref: str = "origin/main") -> list[str]:
        files: set[str] = set()
        rc, out, _ = await self.run_git(workdir, "diff", "--name-only", f"{base_ref}...HEAD", check=False)
        if rc != 0:
            _, out, _ = await self.run_git(workdir, "diff", "--name-only", base_ref, check=False)
        for line in out.splitlines():
            p = line.strip()
            if p:
                files.add(p)

        _, status_out, _ = await self.run_git(workdir, "status", "--porcelain", check=False)
        for line in status_out.splitlines():
            if len(line) >= 4:
                path_part = line[3:].strip()
                if " -> " in path_part:
                    path_part = path_part.split(" -> ", 1)[1].strip()
                if path_part:
                    files.add(path_part)
        return sorted(files)

    async def run_deterministic_checks(
        self,
        workdir: Path,
        *,
        base_ref: str = "origin/main",
        enforce_workflow_guard: bool = True,
    ) -> DeterministicCheckReport:
        """Run deterministic validation checks directly without an LLM testing agent."""
        changed_files = await self.get_changed_files(workdir, base_ref=base_ref)
        results: list[CheckStepResult] = []

        if enforce_workflow_guard:
            workflow_edits = [f for f in changed_files if f.startswith(".github/workflows/")]
            if workflow_edits:
                results.append(
                    CheckStepResult(
                        name="workflow-guard",
                        command="git diff .github/workflows/",
                        passed=False,
                        returncode=1,
                        output=f"Disallowed workflow modifications: {', '.join(workflow_edits)}",
                    )
                )

        if any(f.startswith("NixOS/") for f in changed_files) and (workdir / "NixOS" / "check-nodes.sh").is_file():
            rc, out, err = await self.run_subprocess(
                ["bash", "./NixOS/check-nodes.sh"],
                cwd=workdir,
                timeout=CHECK_STEP_TIMEOUT_SECONDS,
            )
            combined = "\n".join(part for part in (out, err) if part)
            results.append(
                CheckStepResult(
                    name="NixOS/check-nodes.sh",
                    command="bash ./NixOS/check-nodes.sh",
                    passed=(rc == 0),
                    returncode=rc,
                    output=combined,
                )
            )

        py_files = [f for f in changed_files if f.endswith(".py") and (workdir / f).is_file()]
        if py_files:
            cmd = [sys.executable, "-m", "py_compile", *py_files]
            rc, out, err = await self.run_subprocess(cmd, cwd=workdir, timeout=120.0)
            combined = "\n".join(part for part in (out, err) if part)
            results.append(
                CheckStepResult(
                    name="python3 -m py_compile",
                    command=f"python3 -m py_compile {' '.join(py_files)}",
                    passed=(rc == 0),
                    returncode=rc,
                    output=combined,
                )
            )

        sh_files = [f for f in changed_files if f.endswith(".sh") and (workdir / f).is_file()]
        for sh_file in sh_files:
            rc, out, err = await self.run_subprocess(["bash", "-n", sh_file], cwd=workdir, timeout=60.0)
            combined = "\n".join(part for part in (out, err) if part)
            results.append(
                CheckStepResult(
                    name=f"bash -n {sh_file}",
                    command=f"bash -n {sh_file}",
                    passed=(rc == 0),
                    returncode=rc,
                    output=combined,
                )
            )

        if py_files:
            test_files: set[str] = set()
            for py_rel in py_files:
                py_path = workdir / py_rel
                parent = py_path.parent
                for pattern in ("test_*.py", "*_test.py"):
                    for candidate in parent.glob(pattern):
                        test_files.add(str(candidate.relative_to(workdir)))
                if py_rel.startswith("NixOS/modules/lib/"):
                    modules_dir = workdir / "NixOS" / "modules"
                    if modules_dir.is_dir():
                        for candidate in modules_dir.rglob("test_*.py"):
                            test_files.add(str(candidate.relative_to(workdir)))

            sorted_tests = sorted(test_files)
            if sorted_tests:
                has_pytest = importlib.util.find_spec("pytest") is not None
                if has_pytest:
                    cmd = [sys.executable, "-m", "pytest", "-q", *sorted_tests]
                    step_name = "pytest"
                    cmd_str = f"pytest -q {' '.join(sorted_tests)}"
                else:
                    cmd = [sys.executable, "-m", "unittest", *sorted_tests]
                    step_name = "unittest"
                    cmd_str = f"python3 -m unittest {' '.join(sorted_tests)}"
                rc, out, err = await self.run_subprocess(cmd, cwd=workdir, timeout=300.0)
                combined = "\n".join(part for part in (out, err) if part)
                results.append(
                    CheckStepResult(
                        name=step_name,
                        command=cmd_str,
                        passed=(rc == 0),
                        returncode=rc,
                        output=combined,
                    )
                )

        return DeterministicCheckReport(changed_files=changed_files, results=results)

    def build_spec_prompt(
        self,
        trigger: Trigger,
        workdir: Path,
        *,
        is_followup: bool,
    ) -> str:
        is_mention_only = trigger.kind == "issue_mention_update"
        lines: list[str] = []
        if is_followup:
            mode_desc = "mention-only refinement" if is_mention_only else "assigned issue spec"
            lines.append(
                f"Follow-up Spec stage ({mode_desc}, read-only via bwrap) for Issue #{trigger.number}:"
            )
        else:
            mode_label = "issue_mention_update" if is_mention_only else "assigned issue spec"
            lines.append(
                f"Use the `homelab-spec` skill in `{mode_label}` mode "
                "(strictly read-only on the repository via `bwrap`)."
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
        if is_mention_only:
            lines.append(
                "STRICT RULES: Stay read-only. Never edit repository files, create branches, or open PRs, "
                "even if Entropy reaches `0/10`. Read the full issue, all comments, and relevant `docs/` and configs. "
                "Update the issue body via `gh issue edit` in pragmatic ASD-STE100 English and recalculate "
                "`**Entropy:** <0-10>/10 — <rationale in English>`. Post a concise ASD-STE100 English comment "
                "summarizing the update plus numbered open questions (or confirm Entropy is `0/10` and ready to assign "
                "`bot-stefancyliax`). End with `STATUS: ISSUE_UPDATED`, `ENTROPY: ...`, and concise German `SUMMARY: ...`."
            )
        else:
            lines.append(
                "STRICT RULES: Stay read-only. Never edit repository files, create branches, or open PRs here — "
                "`worker.py` will run the Implementation agent automatically once Entropy reaches `0/10`. "
                "Read the full issue, all comments, and relevant `docs/` and configs. Update the issue body via "
                "`gh issue edit` in pragmatic ASD-STE100 English to integrate all answers and recalculate "
                "`**Entropy:** <0-10>/10 — <rationale in English>`. "
                "If ANY open question remains (`Entropy > 0`), post concise numbered clarifying questions in "
                "ASD-STE100 English on the issue (noting `@stefancyliax` can reply directly while `bot-stefancyliax` "
                "is assigned) and finish with `STATUS: NEEDS_CLARIFICATION`. "
                "If `Entropy` is `0/10` (all questions clarified), finish immediately with `STATUS: READY_FOR_IMPL`. "
                "End with `STATUS: ...`, `ENTROPY: ...`, and concise German `SUMMARY: ...`."
            )
        return "\n".join(lines)

    def build_impl_prompt(
        self,
        trigger: Trigger,
        workdir: Path,
        branch: str | None,
        item: dict[str, Any],
        *,
        mode: str,
        feedback: str | None = None,
        is_followup: bool = False,
    ) -> str:
        lines: list[str] = []
        if is_followup and mode in {"pr_comment", "pr_review_comment", "check_fix", "review_fix"}:
            lines.append(f"Follow-up Implementation stage (`{mode}`) in worktree `{workdir}`:")
        else:
            lines.append(f"Use the `homelab-implement` skill in this worktree (`{mode}` mode).")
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

        if mode == "pr_assigned":
            lines.append("")
            lines.append(
                f"@{self.config.allowed_actor} assigned `@{self.config.bot_user}` to this open PR. "
                f"Inspect the PR diff, open `CHANGES_REQUESTED` reviews (including `Review & Risk` findings), "
                f"and comments (`gh pr view {trigger.number} -R {self.config.github_repo} --comments`). "
                "Fix all blocking issues or merge conflicts, update docs and tests as needed, commit, push, "
                "and post a concise reply comment on the PR."
            )

        if mode in {"pr_comment", "pr_review_comment"} and trigger.comment_body:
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

        if feedback:
            lines.append("")
            if mode == "check_fix":
                lines.append("Deterministic checks failed in this worktree. Fix every error below, commit, and push:")
            else:
                lines.append("Review & Risk (`homelab-reviewer[bot]`) requested changes. Fix every blocking issue below, commit, push, and reply briefly on the PR:")
            lines.append(feedback)

        lines.append("")
        lines.append(
            "Remember: stay strictly inside this worktree, never modify `.github/workflows/*`, never commit to `main`, "
            "update relevant `docs/` and `README.md` tasks, and follow pragmatic ASD-STE100 English for new docs, PRs, "
            "and comments (no bulk rewrites of untouched sections). Commit with Conventional Commits and push with "
            "`git push -u origin HEAD`. For new issues, update the issue `**Entropy:**` line with the PR number. "
            "If pre-merge repo additions that only `@stefancyliax` can commit are missing (such as `Agenix` `.age` "
            "secrets, SSH keys, hardware configs, or `.github/workflows/*` edits), open or keep a Draft PR (`--draft`), "
            "assign it to `stefancyliax` (never `bot-stefancyliax`), post a clear PR comment listing what is missing "
            "and the exact steps to commit and push to the PR branch, and return `STATUS: PR_NEEDS_USER_ACTION`. "
            "Otherwise open a Ready-for-Review PR (`Closes #<n>`, `--assignee bot-stefancyliax`) or mark a Draft PR "
            "Ready for Review once complete. "
            "`worker.py` runs deterministic checks and the independent Review & Risk agent automatically after you "
            "finish. End with the required STATUS/PR_URL/ENTROPY/RISK/SUMMARY footer (SUMMARY in concise German)."
        )
        return "\n".join(lines)

    def build_review_prompt(
        self,
        workdir: Path,
        pr_obj: dict[str, Any],
        check_report: DeterministicCheckReport,
        linked_issue: int | None,
    ) -> str:
        pr_num = pr_obj.get("number")
        pr_title = pr_obj.get("title") or ""
        pr_url = pr_obj.get("html_url") or ""
        pr_author = (pr_obj.get("user") or {}).get("login") or "unknown"
        head_sha = (pr_obj.get("head") or {}).get("sha") or ""
        base_ref = (pr_obj.get("base") or {}).get("ref") or "main"

        lines = [
            "Use the `homelab-review-risk` skill in this read-only worktree (enforced by `bwrap`).",
            "",
            f"- Repository: `{self.config.github_repo}`",
            f"- Read-only worktree path (cwd): `{workdir}`",
            f"- Pull Request: #{pr_num} — {pr_title} ({pr_url})",
            f"- PR Author: `{pr_author}`",
            f"- Head SHA: `{head_sha}` (base: `origin/{base_ref}`)",
        ]
        if linked_issue is not None:
            lines.append(f"- Linked Issue: #{linked_issue}")
        lines.extend(
            [
                "",
                "## Deterministic Checks Summary (already executed by `worker.py`)",
                check_report.format_markdown(),
                "",
                "Audit `git diff origin/main...HEAD` and changed files against `.agents/rules/guide.md`, "
                "ASD-STE100 writing rules, security boundaries, and NixOS or Compose conventions. "
                "Do NOT edit files and do NOT submit the GitHub PR review or Check Run directly — "
                "return the exact delimited sections (`<<<VERDICT>>>`, `<<<RISK>>>`, `<<<CHECK_SUMMARY>>>`, "
                "`<<<SUMMARY_DE>>>`, `<<<REVIEW_BODY>>>`) so `worker.py` publishes them through `homelab-reviewer[bot]`.",
            ]
        )
        return "\n".join(lines)

    def build_agy_command(
        self,
        workdir: Path,
        prompt: str,
        conversation_id: str | None,
        *,
        model: str | None = None,
        read_only_dirs: tuple[Path, ...] = (),
    ) -> list[str]:
        selected_model = model or self.config.agy_impl_model
        agy_cmd = [self.config.agy_bin]
        if self.config.agy_project:
            agy_cmd.extend(["--project", self.config.agy_project])
        agy_cmd.extend(
            [
                "--model",
                selected_model,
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
                "Read-only agent execution requires bwrap, but BWRAP_BIN is not configured or found in PATH"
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
        model: str | None = None,
        read_only_dirs: tuple[Path, ...] = (),
    ) -> AgyResult:
        selected_model = model or self.config.agy_impl_model
        cmd = self.build_agy_command(
            workdir,
            prompt,
            conversation_id,
            model=selected_model,
            read_only_dirs=read_only_dirs,
        )

        env = os.environ.copy()
        env["PATH"] = f"/run/current-system/sw/bin:/home/kay/.local/bin:{env.get('PATH', '')}"

        LOG.info(
            "Running agy (cwd=%s, model=%s, resume=%s, readonly=%s)",
            workdir,
            selected_model,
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

    async def _run_stage_with_resume_fallback(
        self,
        *,
        workdir: Path,
        model: str,
        existing_conv_id: str | None,
        prompt_builder: Any,
        read_only_dirs: tuple[Path, ...] = (),
    ) -> AgyResult:
        prompt = prompt_builder(existing_conv_id is not None)
        try:
            return await self.run_agy(
                workdir,
                prompt,
                existing_conv_id,
                model=model,
                read_only_dirs=read_only_dirs,
            )
        except RuntimeError as exc:
            if existing_conv_id is not None:
                LOG.warning(
                    "Resuming conversation %s failed (%s); retrying in a fresh session",
                    existing_conv_id,
                    exc,
                )
                fresh_prompt = prompt_builder(False)
                return await self.run_agy(
                    workdir,
                    fresh_prompt,
                    None,
                    model=model,
                    read_only_dirs=read_only_dirs,
                )
            raise

    async def run_review_stage(
        self,
        *,
        workdir: Path,
        pr_obj: dict[str, Any],
        check_report: DeterministicCheckReport,
        linked_issue: int | None,
    ) -> ReviewOutcome:
        """Run Review & Risk in a fresh bwrap read-only session with automatic quota fallback."""
        prompt = self.build_review_prompt(workdir, pr_obj, check_report, linked_issue)
        primary_model = self.config.agy_review_model
        fallback_model = self.config.agy_review_fallback_model

        model_used = primary_model
        used_fallback = False
        fallback_reason: str | None = None

        try:
            result = await self.run_agy(
                workdir,
                prompt,
                None,
                model=primary_model,
                read_only_dirs=(workdir,),
            )
        except RuntimeError as exc:
            err_msg = str(exc)
            if (
                is_quota_or_capacity_error(err_msg)
                and fallback_model
                and fallback_model != primary_model
            ):
                LOG.warning(
                    "Review & Risk hit quota/capacity on %s (%s); retrying once with fallback model %s",
                    primary_model,
                    err_msg[:200],
                    fallback_model,
                )
                model_used = fallback_model
                used_fallback = True
                fallback_reason = err_msg[:200]
                result = await self.run_agy(
                    workdir,
                    prompt,
                    None,
                    model=fallback_model,
                    read_only_dirs=(workdir,),
                )
            else:
                raise

        outcome = parse_review_output(
            result.response,
            model_used=model_used,
            used_fallback=used_fallback,
            fallback_from=primary_model if used_fallback else None,
            fallback_reason=fallback_reason,
        )
        if not check_report.passed and outcome.verdict == "APPROVE":
            outcome.verdict = "REQUEST_CHANGES"
            if not re.match(r"^\s*(?:9|10)(?:\s*/\s*10)?\b", outcome.risk):
                outcome.risk = "9/10 — Deterministic validation checks failed"
        return outcome

    def _format_review_artifacts(
        self,
        outcome: ReviewOutcome,
        check_report: DeterministicCheckReport,
    ) -> tuple[str, str, str, str, str]:
        """Format PR review body and Check Run (conclusion, title, summary, text)."""
        if outcome.used_fallback:
            model_header = (
                f"> **Reviewer model:** `{outcome.model_used}` "
                f"(automatic fallback from `{outcome.fallback_from}` due to quota/capacity error)"
            )
            fallback_summary_line = (
                f"\n\n**Model fallback:** Used `{outcome.model_used}` after `{outcome.fallback_from}` "
                "hit a quota or capacity limit."
            )
        else:
            model_header = f"> **Reviewer model:** `{outcome.model_used}`"
            fallback_summary_line = ""

        pr_review_body = f"{model_header}\n\n{outcome.review_body}"

        conclusion_map = {
            "APPROVE": "success",
            "REQUEST_CHANGES": "failure",
            "COMMENT": "neutral",
        }
        conclusion = conclusion_map.get(outcome.verdict, "neutral")
        check_title = f"{outcome.verdict} — Risk: {outcome.risk}"
        check_summary = (
            f"**Verdict:** `{outcome.verdict}`\n"
            f"**Risk:** {outcome.risk}\n"
            f"**Model:** `{outcome.model_used}`\n\n"
            f"{outcome.check_summary}"
            f"{fallback_summary_line}"
        )
        check_text = (
            f"## Deterministic Checks\n{check_report.format_markdown()}\n\n"
            f"## Review Details\n{outcome.review_body}"
        )
        return pr_review_body, conclusion, check_title, check_summary, check_text

    async def _publish_review_and_check(
        self,
        pr_number: int,
        head_sha: str,
        outcome: ReviewOutcome,
        check_report: DeterministicCheckReport,
    ) -> None:
        pr_review_body, conclusion, check_title, check_summary, check_text = (
            self._format_review_artifacts(outcome, check_report)
        )
        await self.submit_pr_review(pr_number, head_sha, outcome.verdict, pr_review_body)
        await self.create_check_run(
            head_sha,
            conclusion=conclusion,
            title=check_title,
            summary=check_summary,
            text=check_text,
        )

    async def _resolve_pr_and_head_sha(
        self,
        trigger: Trigger,
        branch: str,
        wt_path: Path,
        item: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str]:
        pr_obj: dict[str, Any] | None = None
        if trigger.is_pr:
            pr_data = await self.gh_get(self._repo_path(f"/pulls/{trigger.number}"))
            if isinstance(pr_data, dict):
                pr_obj = pr_data
        if pr_obj is None:
            pr_obj = await self.find_open_pr_for_branch(branch)
        if pr_obj is None and item.get("pr_number"):
            pr_data = await self.gh_get(self._repo_path(f"/pulls/{item['pr_number']}"))
            if isinstance(pr_data, dict) and pr_data.get("state") == "open":
                pr_obj = pr_data

        head_sha = ""
        if isinstance(pr_obj, dict):
            head_sha = str((pr_obj.get("head") or {}).get("sha") or "")
        if not head_sha:
            _, head_sha, _ = await self.run_git(wt_path, "rev-parse", "HEAD", check=False)
        return pr_obj, head_sha

    async def _notify_matrix_pr_result(
        self,
        *,
        icon: str,
        pr_label: str,
        pr_title: str,
        entropy: str,
        risk: str | None,
        summary: str,
        target_url: str,
    ) -> None:
        plain_lines = [
            f"{icon}: {pr_label} — {pr_title}",
            f"Entropy: {entropy}",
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
            f"<b>Entropy:</b> {render_inline_markdown_to_matrix_html(entropy)}"
            f"{risk_html}<br>"
            f"{render_inline_markdown_to_matrix_html(summary)}<br>"
            f'<a href="{html.escape(target_url, quote=True)}">{html.escape(target_url)}</a></p>'
        )
        await self.send_matrix_message(plain, formatted)

    async def _run_checks_review_and_fix_loop(
        self,
        *,
        trigger: Trigger,
        item: dict[str, Any],
        wt_path: Path,
        branch: str,
        is_bot_pr: bool,
        notify_matrix_on_success: bool,
        initial_footer: dict[str, str] | None = None,
    ) -> None:
        """Run deterministic checks + Review & Risk with up to MAX_FIX_LOOPS auto-fix retries."""
        issue_num: int | None = item.get("issue_number")
        fix_loops = 0
        latest_footer: dict[str, str] = dict(initial_footer or {})
        tracked_pr_num: int | None = trigger.number if trigger.is_pr else item.get("pr_number")
        if tracked_pr_num is not None:
            self.processing_prs.add(tracked_pr_num)

        try:
            while True:
                check_report = await self.run_deterministic_checks(
                    wt_path,
                    enforce_workflow_guard=is_bot_pr,
                )

                while not check_report.passed and is_bot_pr and fix_loops < self.config.max_fix_loops:
                    fix_loops += 1
                    item["fix_loops_used"] = fix_loops
                    LOG.info(
                        "Deterministic checks failed for #%d; starting Implementation fix loop %d/%d",
                        trigger.number,
                        fix_loops,
                        self.config.max_fix_loops,
                    )
                    impl_conv_id = item.get("impl_conversation_id") or item.get("conversation_id")
                    fix_res = await self._run_stage_with_resume_fallback(
                        workdir=wt_path,
                        model=self.config.agy_impl_model,
                        existing_conv_id=impl_conv_id,
                        prompt_builder=lambda is_fu, rep=check_report: self.build_impl_prompt(
                            trigger,
                            wt_path,
                            branch,
                            item,
                            mode="check_fix",
                            feedback=rep.format_markdown(),
                            is_followup=is_fu,
                        ),
                    )
                    if fix_res.conversation_id or impl_conv_id:
                        item["impl_conversation_id"] = fix_res.conversation_id or impl_conv_id
                    fix_footer = parse_footer_fields(fix_res.response)
                    for key, val in fix_footer.items():
                        if val:
                            latest_footer[key] = val
                    check_report = await self.run_deterministic_checks(
                        wt_path,
                        enforce_workflow_guard=is_bot_pr,
                    )

                pr_obj, head_sha = await self._resolve_pr_and_head_sha(trigger, branch, wt_path, item)
                if isinstance(pr_obj, dict) and pr_obj.get("number"):
                    pr_num = int(pr_obj["number"])
                    item["pr_number"] = pr_num
                    tracked_pr_num = pr_num
                    self.processing_prs.add(pr_num)
                    if issue_num is not None:
                        self.state.pr_to_issue[str(pr_num)] = issue_num
                    await self.sync_pr_manual_steps_label(pr_obj)

                if not check_report.passed and is_bot_pr:
                    target_num = tracked_pr_num or trigger.number
                    target_url = (
                        str(pr_obj["html_url"])
                        if isinstance(pr_obj, dict) and pr_obj.get("html_url")
                        else trigger.html_url
                    )
                    if head_sha and tracked_pr_num is not None:
                        await self.create_check_run(
                            head_sha,
                            conclusion="failure",
                            title="REQUEST_CHANGES — Risk: 9/10 — Deterministic checks failed",
                            summary=(
                                f"Deterministic checks still failed after `{fix_loops}/{self.config.max_fix_loops}` "
                                "automatic fix loops."
                            ),
                            text=check_report.format_markdown(),
                        )
                        item["last_reviewed_sha"] = head_sha
                    if tracked_pr_num is not None:
                        await self.set_pr_assignees(tracked_pr_num, [self.config.allowed_actor])
                    await self.post_issue_comment(
                        target_num,
                        f"@{self.config.allowed_actor} Deterministic validation checks still fail after "
                        f"`{fix_loops}/{self.config.max_fix_loops}` automatic fix loops. Manual intervention is needed.\n\n"
                        f"{check_report.format_markdown()}",
                    )
                    if not trigger.is_pr:
                        await self.set_issue_status(
                            trigger.number, STATUS_IN_REVIEW if tracked_pr_num else STATUS_DRAFT
                        )
                    await self._notify_matrix_pr_result(
                        icon="⚠️ Eskalation (Checks fehlgeschlagen)",
                        pr_label=f"#{target_num}",
                        pr_title=str((pr_obj or {}).get("title") or trigger.title),
                        entropy="0/10",
                        risk="9/10 — Deterministic validation checks failed",
                        summary=(
                            f"Deterministische Checks scheiterten nach {fix_loops} automatischen Fix-Loops. "
                            "Bitte manuell prüfen."
                        ),
                        target_url=target_url,
                    )
                    return

                if not isinstance(pr_obj, dict) or not pr_obj.get("number"):
                    if not trigger.is_pr:
                        await self.set_issue_status(trigger.number, STATUS_DRAFT)
                        LOG.warning("No PR opened after Implementation for #%d; set status=Draft", trigger.number)
                    return

                pr_num = int(pr_obj["number"])
                pr_url = str(pr_obj.get("html_url") or trigger.html_url)
                pr_title = str(pr_obj.get("title") or trigger.title)

                review_outcome = await self.run_review_stage(
                    workdir=wt_path,
                    pr_obj=pr_obj,
                    check_report=check_report,
                    linked_issue=issue_num,
                )
                await self._publish_review_and_check(pr_num, head_sha, review_outcome, check_report)

                item["last_reviewed_sha"] = head_sha
                item["last_review_verdict"] = review_outcome.verdict
                item["last_review_risk"] = review_outcome.risk
                item["updated_at"] = time.time()
                self.state.save()

                if review_outcome.verdict == "REQUEST_CHANGES" and is_bot_pr:
                    if fix_loops < self.config.max_fix_loops:
                        fix_loops += 1
                        item["fix_loops_used"] = fix_loops
                        LOG.info(
                            "Review & Risk requested changes on PR #%d; starting Implementation fix loop %d/%d",
                            pr_num,
                            fix_loops,
                            self.config.max_fix_loops,
                        )
                        impl_conv_id = item.get("impl_conversation_id") or item.get("conversation_id")
                        fix_res = await self._run_stage_with_resume_fallback(
                            workdir=wt_path,
                            model=self.config.agy_impl_model,
                            existing_conv_id=impl_conv_id,
                            prompt_builder=lambda is_fu, rev=review_outcome: self.build_impl_prompt(
                                trigger,
                                wt_path,
                                branch,
                                item,
                                mode="review_fix",
                                feedback=rev.review_body,
                                is_followup=is_fu,
                            ),
                        )
                        if fix_res.conversation_id or impl_conv_id:
                            item["impl_conversation_id"] = fix_res.conversation_id or impl_conv_id
                        fix_footer = parse_footer_fields(fix_res.response)
                        for key, val in fix_footer.items():
                            if val:
                                latest_footer[key] = val
                        continue

                    # Exhausted MAX_FIX_LOOPS -> escalate and hand back to @stefancyliax
                    LOG.warning(
                        "PR #%d still has REQUEST_CHANGES after %d/%d automatic fix loops; escalating",
                        pr_num,
                        fix_loops,
                        self.config.max_fix_loops,
                    )
                    await self.set_pr_assignees(pr_num, [self.config.allowed_actor])
                    await self.post_issue_comment(
                        pr_num,
                        f"@{self.config.allowed_actor} `Review & Risk` still requests changes after "
                        f"`{fix_loops}/{self.config.max_fix_loops}` automatic fix loops. "
                        "Please review the latest findings and guide the next step.",
                    )
                    if not trigger.is_pr:
                        await self.set_issue_status(trigger.number, STATUS_IN_REVIEW)
                    await self._notify_matrix_pr_result(
                        icon="⚠️ PR benötigt manuelles Review",
                        pr_label=f"#{pr_num}",
                        pr_title=pr_title,
                        entropy="0/10",
                        risk=review_outcome.risk,
                        summary=(
                            f"Review & Risk fordert nach {fix_loops} Fix-Loops weiterhin Änderungen. "
                            f"{review_outcome.summary_de}"
                        ),
                        target_url=pr_url,
                    )
                    return

                # Review finished without further auto-fix loops
                latest_status = latest_footer.get("status", "").upper()
                needs_user_action = latest_status == "PR_NEEDS_USER_ACTION"

                if needs_user_action:
                    await self.set_pr_assignees(pr_num, [self.config.allowed_actor])
                    if not pr_obj.get("draft") and pr_obj.get("node_id"):
                        await self.convert_pr_to_draft(str(pr_obj["node_id"]))
                elif is_bot_pr and not self._is_assigned_to_bot(pr_obj):
                    await self.set_pr_assignees(pr_num, [self.config.bot_user])

                if not trigger.is_pr:
                    await self.set_issue_status(trigger.number, STATUS_IN_REVIEW)
                    if not item.get("issue_pr_commented"):
                        pr_intro = (
                            f"Draft PR opened (assigned to @{self.config.allowed_actor} — manual additions needed before merge): {pr_url}"
                            if needs_user_action
                            else f"PR opened: {pr_url}"
                        )
                        comment_lines = [
                            pr_intro,
                            "",
                            "- **Entropy:** 0/10",
                            f"- **Risk:** {review_outcome.risk}",
                            f"- **Review & Risk:** `{review_outcome.verdict}` (`{review_outcome.model_used}`)",
                        ]
                        await self.post_issue_comment(trigger.number, "\n".join(comment_lines))
                        item["issue_pr_commented"] = True

                await self.add_reaction(trigger, "+1" if needs_user_action else "rocket")

                if notify_matrix_on_success:
                    if needs_user_action:
                        icon = "🛠️ PR braucht deine Zuarbeit"
                        summary = latest_footer.get("summary", "") or review_outcome.summary_de
                    elif trigger.is_pr or latest_status == "PR_UPDATED":
                        icon = "🔄 PR aktualisiert"
                        summary = review_outcome.summary_de or latest_footer.get("summary", "")
                    else:
                        icon = "🚀 PR bereit zum Review"
                        summary = review_outcome.summary_de or latest_footer.get("summary", "")
                    await self._notify_matrix_pr_result(
                        icon=icon,
                        pr_label=f"#{pr_num}",
                        pr_title=pr_title,
                        entropy="0/10",
                        risk=review_outcome.risk,
                        summary=summary,
                        target_url=pr_url,
                    )
                return
        finally:
            if tracked_pr_num is not None:
                self.processing_prs.discard(tracked_pr_num)

    async def process_trigger(self, trigger: Trigger) -> None:
        item_key, item = self.state.get_item_for_trigger(trigger)
        is_mention_only = trigger.kind == "issue_mention_update"

        LOG.info("Processing %s on #%d (%s)", trigger.kind, trigger.number, trigger.trigger_id)
        await self.add_reaction(trigger, "eyes")
        if not trigger.is_pr:
            self.processing_issues.add(trigger.number)
            if not is_mention_only:
                await self.set_issue_status(trigger.number, STATUS_IN_PROGRESS)
        else:
            self.processing_prs.add(trigger.number)

        try:
            # Path 1: Standalone commit review on any open PR (`pr_commit_review`)
            if trigger.kind == "pr_commit_review":
                pr_data = await self.gh_get(self._repo_path(f"/pulls/{trigger.number}"))
                if not isinstance(pr_data, dict) or pr_data.get("state") != "open":
                    LOG.info("Skipping pr_commit_review on #%d: PR is no longer open", trigger.number)
                    return
                live_sha = str((pr_data.get("head") or {}).get("sha") or "")
                if trigger.head_sha and live_sha and live_sha != trigger.head_sha:
                    LOG.info(
                        "Skipping stale pr_commit_review on #%d (%s != %s)",
                        trigger.number,
                        trigger.head_sha[:8],
                        live_sha[:8],
                    )
                    return
                if live_sha and item.get("last_reviewed_sha") == live_sha:
                    LOG.info("Skipping pr_commit_review on #%d: %s already reviewed", trigger.number, live_sha[:8])
                    return

                is_bot_pr = self._is_assigned_to_bot(pr_data)
                wt_path, branch = await self.ensure_worktree(trigger, item)
                item["worktree_path"] = str(wt_path)
                item["branch"] = branch
                item["pr_number"] = trigger.number
                item["updated_at"] = time.time()
                self.state.save()

                await self._run_checks_review_and_fix_loop(
                    trigger=trigger,
                    item=item,
                    wt_path=wt_path,
                    branch=branch,
                    is_bot_pr=is_bot_pr,
                    notify_matrix_on_success=False,
                )
                return

            # Path 2: Unassigned issue mention -> Spec agent only (bwrap read-only)
            if is_mention_only:
                existing_spec_id = item.get("spec_conversation_id") or item.get("refine_conversation_id")
                await self.refresh_repo_readonly_safe()
                result = await self._run_stage_with_resume_fallback(
                    workdir=self.config.repo_dir,
                    model=self.config.agy_spec_model,
                    existing_conv_id=existing_spec_id,
                    prompt_builder=lambda is_fu: self.build_spec_prompt(
                        trigger, self.config.repo_dir, is_followup=is_fu
                    ),
                    read_only_dirs=(self.config.repo_dir,),
                )
                conv_id = result.conversation_id or existing_spec_id
                if conv_id:
                    item["spec_conversation_id"] = conv_id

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
                    "Completed Spec mention-only update on #%d (Entropy: %s, status=%s)",
                    trigger.number,
                    entropy or "unknown",
                    next_status,
                )
                return

            # Path 3: Assigned issue -> Stage 1 Spec (bwrap read-only) -> Stage 2 Implementation -> Checks -> Review
            if not trigger.is_pr:
                existing_spec_id = item.get("spec_conversation_id") or item.get("refine_conversation_id")
                await self.refresh_repo_readonly_safe()
                spec_res = await self._run_stage_with_resume_fallback(
                    workdir=self.config.repo_dir,
                    model=self.config.agy_spec_model,
                    existing_conv_id=existing_spec_id,
                    prompt_builder=lambda is_fu: self.build_spec_prompt(
                        trigger, self.config.repo_dir, is_followup=is_fu
                    ),
                    read_only_dirs=(self.config.repo_dir,),
                )
                spec_conv_id = spec_res.conversation_id or existing_spec_id
                if spec_conv_id:
                    item["spec_conversation_id"] = spec_conv_id

                spec_footer = parse_footer_fields(spec_res.response)
                spec_status = spec_footer.get("status", "").upper()
                entropy = spec_footer.get("entropy")
                iss_data = await self.gh_get(self._repo_path(f"/issues/{trigger.number}"))
                if isinstance(iss_data, dict):
                    body_entropy = extract_metric_from_body(str(iss_data.get("body") or ""), "Entropy")
                    if body_entropy:
                        entropy = body_entropy

                if spec_status == "NEEDS_CLARIFICATION" or not is_entropy_zero(entropy):
                    await self.set_issue_status(trigger.number, STATUS_DRAFT)
                    item["updated_at"] = time.time()
                    LOG.info(
                        "Spec gate paused #%d for clarification (Entropy: %s, status=Draft)",
                        trigger.number,
                        entropy or "unknown",
                    )
                    return

                # Entropy is 0/10 -> proceed to Stage 2 Implementation in isolated worktree
                wt_path, branch = await self.ensure_worktree(trigger, item)
                item["worktree_path"] = str(wt_path)
                item["branch"] = branch
                item["fix_loops_used"] = 0
                item["updated_at"] = time.time()
                self.state.save()

                impl_conv_id = item.get("impl_conversation_id") or item.get("conversation_id")
                impl_res = await self._run_stage_with_resume_fallback(
                    workdir=wt_path,
                    model=self.config.agy_impl_model,
                    existing_conv_id=impl_conv_id,
                    prompt_builder=lambda is_fu: self.build_impl_prompt(
                        trigger,
                        wt_path,
                        branch,
                        item,
                        mode="issue_implement",
                        is_followup=is_fu,
                    ),
                )
                if impl_res.conversation_id or impl_conv_id:
                    item["impl_conversation_id"] = impl_res.conversation_id or impl_conv_id
                impl_footer = parse_footer_fields(impl_res.response)

                await self._run_checks_review_and_fix_loop(
                    trigger=trigger,
                    item=item,
                    wt_path=wt_path,
                    branch=branch,
                    is_bot_pr=True,
                    notify_matrix_on_success=True,
                    initial_footer=impl_footer,
                )
                return

            # Path 4: PR conversation comment or inline PR review comment -> Implementation -> Checks -> Review
            wt_path, branch = await self.ensure_worktree(trigger, item)
            item["worktree_path"] = str(wt_path)
            item["branch"] = branch
            item["pr_number"] = trigger.number
            item["fix_loops_used"] = 0
            item["updated_at"] = time.time()
            self.state.save()

            impl_conv_id = item.get("impl_conversation_id") or item.get("conversation_id")
            impl_res = await self._run_stage_with_resume_fallback(
                workdir=wt_path,
                model=self.config.agy_impl_model,
                existing_conv_id=impl_conv_id,
                prompt_builder=lambda is_fu: self.build_impl_prompt(
                    trigger,
                    wt_path,
                    branch,
                    item,
                    mode=trigger.kind,
                    is_followup=is_fu,
                ),
            )
            if impl_res.conversation_id or impl_conv_id:
                item["impl_conversation_id"] = impl_res.conversation_id or impl_conv_id
            impl_footer = parse_footer_fields(impl_res.response)

            if impl_footer.get("status", "").upper() == "NEEDS_CLARIFICATION":
                LOG.info(
                    "PR #%d feedback needs clarification; questions posted on GitHub, no Matrix notification",
                    trigger.number,
                )
                item["updated_at"] = time.time()
                return

            await self._run_checks_review_and_fix_loop(
                trigger=trigger,
                item=item,
                wt_path=wt_path,
                branch=branch,
                is_bot_pr=trigger.is_bot_pr,
                notify_matrix_on_success=True,
                initial_footer=impl_footer,
            )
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
            else:
                self.processing_prs.discard(trigger.number)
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
        LOG.info("First startup: marking existing GitHub comments and open PR heads as seen")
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

        open_prs = await self.gh_get(
            self._repo_path("/pulls"),
            params={"state": "open", "per_page": 50},
        )
        if isinstance(open_prs, list):
            for pr in open_prs:
                pr_num = pr.get("number")
                head_sha = str((pr.get("head") or {}).get("sha") or "")
                if pr_num and head_sha:
                    _, item = self.state.get_item_for_pr(int(pr_num))
                    item["last_reviewed_sha"] = head_sha
                    self.state.mark_processed(f"pr_commit:{int(pr_num)}:{head_sha}")

        self.state.comments_since = now_iso
        self.state.initialized = True
        self.state.save()
        LOG.info("Initial GitHub state initialized (comments_since=%s)", now_iso)

    async def poll_once(self) -> None:
        state_dirty = False
        assigned_in_this_poll: set[int] = set()
        pr_commented_in_this_poll: set[int] = set()

        # 1. Check open issues assigned to bot-stefancyliax
        issues = await self.gh_get(
            self._repo_path("/issues"),
            params={"state": "open", "sort": "updated", "direction": "desc", "per_page": 50},
            etag_key="issues",
        )
        if isinstance(issues, list):
            for iss in issues:
                is_pr = "pull_request" in iss
                author = str((iss.get("user") or {}).get("login") or "").lower()
                if author not in self.config.allowed_authors:
                    continue
                num = int(iss["number"])
                if is_pr:
                    if num in self.processing_prs:
                        continue
                elif num in self.processing_issues:
                    continue
                if not self._is_assigned_to_bot(iss):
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
                            kind="pr_assigned" if is_pr else "issue_assigned",
                            number=num,
                            is_pr=is_pr,
                            title=str(iss.get("title") or ""),
                            html_url=str(iss.get("html_url") or ""),
                            is_assigned=True,
                            is_bot_pr=is_pr,
                            current_status=None if is_pr else get_issue_status_name(iss),
                        )
                    )
                    if enqueued:
                        if is_pr:
                            pr_commented_in_this_poll.add(num)
                        else:
                            assigned_in_this_poll.add(num)

        # 2. Check issue & PR conversation comments by stefancyliax:
        #    - On assigned issues: every comment triggers Spec (and Implementation once 0/10)
        #    - On unassigned issues: only @bot-stefancyliax mentions trigger read-only Spec update
        #    - On PRs assigned to bot-stefancyliax: every comment triggers Implementation without @mention
        #    - On other PRs: only @bot-stefancyliax mentions trigger Implementation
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
                    is_bot_pr = self._is_assigned_to_bot(parent)
                    if not is_bot_pr and not has_mention:
                        self.state.mark_processed(seen_unassigned_id)
                        state_dirty = True
                        continue
                    enqueued = await self.enqueue(
                        Trigger(
                            trigger_id=trig_id,
                            kind="pr_comment",
                            number=num,
                            is_pr=True,
                            title=str(parent.get("title") or ""),
                            html_url=str(parent.get("html_url") or ""),
                            is_bot_pr=is_bot_pr,
                            comment_id=int(cid),
                            comment_body=body,
                            comment_url=str(c.get("html_url") or ""),
                        )
                    )
                    if enqueued:
                        pr_commented_in_this_poll.add(num)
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
                    self.state.mark_processed(seen_unassigned_id)
                    state_dirty = True

        # 3. Check inline PR review comments:
        #    - On PRs assigned to bot-stefancyliax: every inline comment triggers Implementation without @mention
        #    - On other PRs: requires @bot-stefancyliax mention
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
                has_mention = mentions_bot(body, self.config.bot_user)
                seen_no_mention_id = f"pr_review_comment_seen_no_mention:{cid}"
                if not has_mention and self.state.is_processed(seen_no_mention_id):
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

                is_bot_pr = self._is_assigned_to_bot(pr_data)
                if not is_bot_pr and not has_mention:
                    self.state.mark_processed(seen_no_mention_id)
                    state_dirty = True
                    continue

                enqueued = await self.enqueue(
                    Trigger(
                        trigger_id=trig_id,
                        kind="pr_review_comment",
                        number=pr_num,
                        is_pr=True,
                        title=str(pr_data.get("title") or ""),
                        html_url=str(pr_data.get("html_url") or ""),
                        is_bot_pr=is_bot_pr,
                        comment_id=int(cid),
                        comment_body=body,
                        comment_url=str(c.get("html_url") or ""),
                        review_path=str(c.get("path") or "") or None,
                        review_line=c.get("line") or c.get("original_line"),
                        review_diff_hunk=str(c.get("diff_hunk") or "") or None,
                    )
                )
                if enqueued:
                    pr_commented_in_this_poll.add(pr_num)

        # 4. Poll open PRs (ETag-cached) for `needs-manual-steps` label sync and automatic Review & Risk on new commits
        open_prs = await self.gh_get(
            self._repo_path("/pulls"),
            params={"state": "open", "sort": "updated", "direction": "desc", "per_page": 50},
            etag_key="open_pulls",
        )
        if isinstance(open_prs, list):
            for pr in open_prs:
                pr_author = str((pr.get("user") or {}).get("login") or "").lower()
                if pr_author not in self.config.allowed_authors:
                    continue
                await self.sync_pr_manual_steps_label(pr)
                pr_num = int(pr["number"])
                if pr_num in self.processing_prs or pr_num in pr_commented_in_this_poll:
                    continue
                head_info = pr.get("head") or {}
                head_sha = str(head_info.get("sha") or "")
                head_ref = str(head_info.get("ref") or "") or None
                if not head_sha:
                    continue

                existing_item = self.state.peek_item_for_pr(pr_num)
                if existing_item and existing_item.get("last_reviewed_sha") == head_sha:
                    continue

                await self.enqueue(
                    Trigger(
                        trigger_id=f"pr_commit:{pr_num}:{head_sha}",
                        kind="pr_commit_review",
                        number=pr_num,
                        is_pr=True,
                        title=str(pr.get("title") or ""),
                        html_url=str(pr.get("html_url") or ""),
                        is_bot_pr=self._is_assigned_to_bot(pr),
                        head_sha=head_sha,
                        head_ref=head_ref,
                    )
                )

        if max_updated and max_updated != self.state.comments_since:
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

        await self.ensure_manual_steps_label()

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
            "Starting agy-github-worker for %s (bot=%s, allowed=%s, spec=%s, impl=%s, review=%s, fallback=%s, max_fix_loops=%d, app_configured=%s, poll=%.0fs)",
            self.config.github_repo,
            self.config.bot_user,
            self.config.allowed_actor,
            self.config.agy_spec_model,
            self.config.agy_impl_model,
            self.config.agy_review_model,
            self.config.agy_review_fallback_model,
            self.config.max_fix_loops,
            self.app_auth.is_configured(),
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
