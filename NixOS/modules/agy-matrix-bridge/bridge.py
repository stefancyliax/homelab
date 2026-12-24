#!/usr/bin/env python3
"""Matrix bridge for Antigravity (agy) on agent-node.

Listens to configured unencrypted Matrix rooms on the private Synapse
homeserver, transcribes voice messages via Speaches, stages images/files
locally, and dispatches each message sequentially to `agy -p` using that
room's configured project, working directory, model, and skill/prompt.
Replies in a Matrix thread (or direct replies) resume the corresponding `agy`
conversation via `--conversation <id>`.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import hashlib
import html
import json
import logging
import mimetypes
import os
import re
import shutil
import signal
import sys
import time
import urllib.parse
import uuid
from pathlib import Path, PurePosixPath
from typing import Any

import httpx

LOG = logging.getLogger("agy-matrix-bridge")

SUPPORTED_MSGTYPES = frozenset({"m.text", "m.notice", "m.audio", "m.image", "m.file", "m.video"})
MAX_TRACKED_THREADS = 500
MAX_TRACKED_EVENTS = 2000
MEDIA_MAX_AGE_SECONDS = 24 * 60 * 60


@dataclasses.dataclass(frozen=True)
class RoomRoute:
    room_id: str
    name: str
    project: str | None
    working_dir: Path
    model: str
    timeout: str
    subprocess_timeout: float
    add_dirs: tuple[Path, ...] = ()
    read_only_dirs: tuple[Path, ...] = ()
    skill: str | None = None
    prompt: str | None = None
    attachment_prompt: str | None = None


def _opt_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _parse_dir_list(value: Any, *, field_label: str) -> tuple[Path, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise RuntimeError(f"Invalid {field_label}: expected a list of directory paths")
    dirs: list[Path] = []
    for item in value:
        path_str = _opt_str(item)
        if path_str:
            dirs.append(Path(path_str))
    return tuple(dirs)


def load_routes(routes_file: Path) -> dict[str, RoomRoute]:
    raw = json.loads(routes_file.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise RuntimeError(f"Invalid routes config in {routes_file}: expected JSON object")

    defaults = raw.get("defaults") if isinstance(raw.get("defaults"), dict) else {}
    default_project = _opt_str(defaults.get("project")) if "project" in defaults else "Knowledgebase"
    default_working_dir = _opt_str(defaults.get("workingDir")) or "/home/kay/knowledgebase"
    default_model = _opt_str(defaults.get("model")) or "gemini-4-hydrogen-medium"
    default_timeout = _opt_str(defaults.get("timeout")) or "5m"

    raw_rooms = raw.get("rooms")
    if not isinstance(raw_rooms, dict):
        raise RuntimeError(f"Invalid routes config in {routes_file}: 'rooms' must be a JSON object")

    routes: dict[str, RoomRoute] = {}
    for room_id, spec in raw_rooms.items():
        room_key = str(room_id).strip()
        if not room_key.startswith("!"):
            raise RuntimeError(f"Invalid Matrix room ID in {routes_file}: {room_id!r}")
        if not isinstance(spec, dict):
            raise RuntimeError(f"Route for {room_key} in {routes_file} must be a JSON object")

        project = _opt_str(spec["project"]) if "project" in spec else default_project
        working_dir = Path(_opt_str(spec.get("workingDir")) or default_working_dir)
        model = _opt_str(spec.get("model")) or default_model
        timeout = _opt_str(spec.get("timeout")) or default_timeout
        add_dirs = _parse_dir_list(
            spec.get("addDirs"), field_label=f"addDirs for {room_key} in {routes_file}"
        )
        read_only_dirs = _parse_dir_list(
            spec.get("readOnlyDirs"), field_label=f"readOnlyDirs for {room_key} in {routes_file}"
        )
        routes[room_key] = RoomRoute(
            room_id=room_key,
            name=_opt_str(spec.get("name")) or room_key,
            project=project,
            working_dir=working_dir,
            model=model,
            timeout=timeout,
            subprocess_timeout=parse_duration_seconds(timeout, default=300.0) + 60.0,
            add_dirs=add_dirs,
            read_only_dirs=read_only_dirs,
            skill=_opt_str(spec.get("skill")),
            prompt=_opt_str(spec.get("prompt")),
            attachment_prompt=_opt_str(spec.get("attachmentPrompt")),
        )
    return routes


@dataclasses.dataclass(frozen=True)
class ObsidianLinkConfig:
    opener_url: str
    vault_name: str
    vault_dir: Path


@dataclasses.dataclass(frozen=True)
class Config:
    homeserver: str
    access_token: str
    allowed_user: str
    speaches_url: str
    speaches_model: str
    agy_bin: str
    rooms: dict[str, RoomRoute]
    state_dir: Path
    media_dir: Path
    ntfy_alert_url: str
    hostname: str
    bwrap_bin: str | None = None
    obsidian: ObsidianLinkConfig | None = None

    @classmethod
    def from_env(cls) -> Config:
        access_token = os.environ.get("MATRIX_ACCESS_TOKEN", "").strip()
        if not access_token:
            raise RuntimeError("MATRIX_ACCESS_TOKEN is required")

        allowed_user = os.environ.get("MATRIX_ALLOWED_USER", "").strip()
        if not allowed_user:
            raise RuntimeError("MATRIX_ALLOWED_USER is required")

        routes_file_raw = os.environ.get("ROUTES_FILE", "").strip()
        if not routes_file_raw:
            raise RuntimeError("ROUTES_FILE is required")
        rooms = load_routes(Path(routes_file_raw))

        state_dir = Path(os.environ.get("STATE_DIR", "/home/kay/.local/state/agy-matrix-bridge"))
        media_dir = Path(os.environ.get("MEDIA_DIR", str(state_dir / "media")))

        obsidian_opener_url = os.environ.get("OBSIDIAN_OPENER_URL", "").strip().rstrip("/")
        obsidian_vault_name = (
            os.environ.get("OBSIDIAN_VAULT_NAME", "Knowledgebase").strip() or "Knowledgebase"
        )
        obsidian_vault_dir = os.environ.get("OBSIDIAN_VAULT_DIR", "/home/kay/knowledgebase").strip()
        obsidian_cfg = (
            ObsidianLinkConfig(
                opener_url=obsidian_opener_url,
                vault_name=obsidian_vault_name,
                vault_dir=Path(obsidian_vault_dir),
            )
            if obsidian_opener_url and obsidian_vault_dir
            else None
        )

        return cls(
            homeserver=os.environ.get("MATRIX_HOMESERVER", "http://10.1.23.12:8008").rstrip("/"),
            access_token=access_token,
            allowed_user=allowed_user,
            speaches_url=os.environ.get(
                "SPEACHES_URL", "http://10.1.23.12:8000/v1/audio/transcriptions"
            ),
            speaches_model=os.environ.get(
                "SPEACHES_MODEL", "deepdml/faster-whisper-large-v3-turbo-ct2"
            ),
            agy_bin=os.environ.get("AGY_BIN", "/home/kay/.local/bin/agy"),
            rooms=rooms,
            state_dir=state_dir,
            media_dir=media_dir,
            ntfy_alert_url=os.environ.get("NTFY_ALERT_URL", "").strip(),
            hostname=os.uname().nodename,
            bwrap_bin=os.environ.get("BWRAP_BIN", "").strip() or None,
            obsidian=obsidian_cfg,
        )


def parse_duration_seconds(value: str, default: float = 300.0) -> float:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smh]?)\s*", value)
    if not match:
        return default
    amount = float(match.group(1))
    unit = match.group(2)
    multiplier = {"": 1.0, "s": 1.0, "m": 60.0, "h": 3600.0}[unit]
    return amount * multiplier


def parse_mxc_url(mxc_url: str) -> tuple[str, str]:
    parsed = urllib.parse.urlparse(mxc_url)
    if parsed.scheme != "mxc" or not parsed.netloc:
        raise ValueError(f"Invalid mxc URL: {mxc_url!r}")
    media_id = parsed.path.lstrip("/")
    if not media_id or "/" in media_id or ".." in media_id:
        raise ValueError(f"Invalid mxc media ID in {mxc_url!r}")
    return parsed.netloc, media_id


def sanitize_filename(raw_name: str, mimetype: str | None, fallback_stem: str = "attachment") -> str:
    name = Path(raw_name.replace("\\", "/")).name.strip() if raw_name else ""
    name = re.sub(r"[^\w.\- ()]", "_", name).strip(". ")
    if not name:
        name = fallback_stem
    if "." not in name and mimetype:
        ext = mimetypes.guess_extension(mimetype.split(";")[0].strip())
        if ext == ".jpe":
            ext = ".jpg"
        elif ext == ".oga":
            ext = ".ogg"
        if ext:
            name = f"{name}{ext}"
    return name[:180]


def strip_matrix_reply_fallback(body: str) -> str:
    """Strip Matrix's legacy `> <@user> quote\\n\\n` prefix from reply bodies."""
    if not body.startswith("> "):
        return body
    lines = body.splitlines()
    idx = 0
    while idx < len(lines) and lines[idx].startswith(">"):
        idx += 1
    while idx < len(lines) and lines[idx].strip() == "":
        idx += 1
    stripped = "\n".join(lines[idx:]).strip()
    return stripped or body


def extract_media_name_and_caption(content: dict[str, Any], default_stem: str) -> tuple[str, str]:
    """Extract (safe_filename, optional_caption) from a Matrix media message.

    Element / MSC1767 sets `filename` to the original filename and puts any user
    caption in `body`. Without a caption, `body` itself is the filename.
    """
    info = content.get("info") if isinstance(content.get("info"), dict) else {}
    mimetype = info.get("mimetype") if isinstance(info.get("mimetype"), str) else None
    raw_filename = content.get("filename") if isinstance(content.get("filename"), str) else ""
    raw_body = content.get("body") if isinstance(content.get("body"), str) else ""

    if raw_filename:
        caption = raw_body.strip() if raw_body.strip() and raw_body.strip() != raw_filename.strip() else ""
        filename = sanitize_filename(raw_filename, mimetype, fallback_stem=default_stem)
    else:
        caption = ""
        filename = sanitize_filename(raw_body, mimetype, fallback_stem=default_stem)

    if caption and content.get("m.relates_to", {}).get("m.in_reply_to"):
        caption = strip_matrix_reply_fallback(caption)
    return filename, caption


@dataclasses.dataclass
class AgyResult:
    response: str
    conversation_id: str | None
    status: str | None
    raw_stdout: str


def parse_agy_output(stdout: str) -> AgyResult:
    """Parse `agy --output-format json` stdout defensively."""
    text = stdout.strip()
    if not text:
        return AgyResult(response="", conversation_id=None, status=None, raw_stdout=stdout)

    data: dict[str, Any] | None = None
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            data = parsed
    except json.JSONDecodeError:
        # Tolerate diagnostic lines printed before the final JSON object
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

    conversation_id = (
        data.get("conversation_id")
        or data.get("conversationId")
        or data.get("session_id")
    )
    if conversation_id is not None:
        conversation_id = str(conversation_id).strip() or None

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
        conversation_id=conversation_id,
        status=status,
        raw_stdout=stdout,
    )


class StateStore:
    """Persists sync token, processed event IDs, and Matrix thread -> agy conversation mappings."""

    def __init__(self, state_file: Path) -> None:
        self.state_file = state_file
        self.next_batch: str | None = None
        self.threads: dict[str, dict[str, Any]] = {}
        self.event_to_root: dict[str, str] = {}
        self.processed_events: list[str] = []
        self._processed_set: set[str] = set()
        self.load()

    def load(self) -> None:
        if not self.state_file.exists():
            return
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
        except Exception as exc:
            LOG.warning("Failed to load state from %s (%s); starting fresh", self.state_file, exc)
            return
        self.next_batch = data.get("next_batch")
        if isinstance(data.get("threads"), dict):
            self.threads = data["threads"]
        if isinstance(data.get("event_to_root"), dict):
            self.event_to_root = data["event_to_root"]
        if isinstance(data.get("processed_events"), list):
            self.processed_events = [str(e) for e in data["processed_events"]][-MAX_TRACKED_EVENTS:]
            self._processed_set = set(self.processed_events)

    def save(self) -> None:
        self._prune()
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "next_batch": self.next_batch,
            "threads": self.threads,
            "event_to_root": self.event_to_root,
            "processed_events": self.processed_events,
        }
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.state_file)

    def _prune(self) -> None:
        if len(self.threads) > MAX_TRACKED_THREADS:
            ordered = sorted(
                self.threads.items(),
                key=lambda item: float(item[1].get("updated_at", 0.0)),
                reverse=True,
            )
            self.threads = dict(ordered[:MAX_TRACKED_THREADS])
        if len(self.event_to_root) > MAX_TRACKED_EVENTS:
            keys = list(self.event_to_root.keys())[-MAX_TRACKED_EVENTS:]
            self.event_to_root = {k: self.event_to_root[k] for k in keys}
        if len(self.processed_events) > MAX_TRACKED_EVENTS:
            self.processed_events = self.processed_events[-MAX_TRACKED_EVENTS:]
            self._processed_set = set(self.processed_events)

    def is_processed(self, event_id: str) -> bool:
        return event_id in self._processed_set

    def mark_processed(self, event_id: str) -> None:
        if event_id not in self._processed_set:
            self.processed_events.append(event_id)
            self._processed_set.add(event_id)

    def resolve_thread_root(self, room_id: str, event_id: str, content: dict[str, Any]) -> str:
        relates = content.get("m.relates_to")
        if isinstance(relates, dict):
            if relates.get("rel_type") == "m.thread" and isinstance(relates.get("event_id"), str):
                return relates["event_id"]
            in_reply = relates.get("m.in_reply_to")
            if isinstance(in_reply, dict) and isinstance(in_reply.get("event_id"), str):
                parent_id = in_reply["event_id"]
                return self.event_to_root.get(f"{room_id}:{parent_id}", parent_id)
        return event_id

    def get_conversation_id(self, room_id: str, thread_root: str) -> str | None:
        entry = self.threads.get(f"{room_id}:{thread_root}")
        if isinstance(entry, dict) and isinstance(entry.get("conversation_id"), str):
            return entry["conversation_id"]
        return None

    def record_thread(
        self,
        room_id: str,
        thread_root: str,
        event_ids: list[str],
        conversation_id: str | None,
    ) -> None:
        for ev_id in event_ids:
            if ev_id:
                self.event_to_root[f"{room_id}:{ev_id}"] = thread_root
        if conversation_id:
            self.threads[f"{room_id}:{thread_root}"] = {
                "conversation_id": conversation_id,
                "updated_at": time.time(),
            }


def build_prompt(
    *,
    route: RoomRoute,
    is_followup: bool,
    timestamp_iso: str,
    msg_kind: str,
    text: str,
    transcript: str | None = None,
    attachment_path: Path | None = None,
    attachment_name: str | None = None,
    attachment_mime: str | None = None,
    attachment_size: int | None = None,
    parent_context: str | None = None,
) -> str:
    lines: list[str] = []
    if is_followup:
        lines.append(f"Follow-up message from Matrix ({msg_kind}, {timestamp_iso}):")
        if route.read_only_dirs:
            ro_list = ", ".join(str(p) for p in route.read_only_dirs)
            lines.append(
                f"Reminder: stay strictly read-only on {ro_list} and do not modify files or external state."
            )
    else:
        if route.prompt:
            lines.append(route.prompt)
        elif route.skill:
            lines.append(
                f"Use the `{route.skill}` skill to handle this incoming Matrix message."
            )
        else:
            lines.append("Incoming message from Matrix:")
        lines.append("")
        lines.append(f"- Timestamp: {timestamp_iso}")
        lines.append(f"- Source: Matrix ({msg_kind})")
        if parent_context:
            lines.append("")
            lines.append("Parent Matrix message this reply refers to:")
            lines.append(parent_context[:4000])

    if transcript is not None:
        lines.append("")
        lines.append("Transcribed voice message:")
        lines.append(transcript)
    elif text:
        lines.append("")
        label = "Caption / note:" if attachment_path is not None else "Message:"
        lines.append(label)
        lines.append(text)

    if attachment_path is not None:
        lines.append("")
        lines.append("Attached file (staged locally):")
        lines.append(f"- Local path: {attachment_path}")
        if attachment_name:
            lines.append(f"- Original filename: {attachment_name}")
        if attachment_mime:
            lines.append(f"- MIME type: {attachment_mime}")
        if attachment_size is not None:
            lines.append(f"- Size: {attachment_size} bytes")
        if route.attachment_prompt:
            lines.append(route.attachment_prompt)

    lines.append("")
    lines.append(
        "Keep your final reply concise and formatted cleanly for a Matrix chat message."
    )
    return "\n".join(lines)


KNOWN_VAULT_EXT_RE = re.compile(
    r"^([^\n`<>\"']+?\.(?:md|canvas|base|jpe?g|png|webp|gif|svg|pdf|txt|csv|json|mp3|m4a|ogg|wav|mp4|mov|py))"
    r"(?=$|[\s,;:)\]>\"'!?]|(?:\.(?:\s|$)))",
    re.IGNORECASE,
)


def build_obsidian_url(rel_path: str, obsidian: ObsidianLinkConfig) -> str:
    vault_q = urllib.parse.quote(obsidian.vault_name, safe="")
    file_q = urllib.parse.quote(rel_path, safe="")
    return f"{obsidian.opener_url}?vault={vault_q}&file={file_q}"


def _validate_vault_relpath(raw_rel: str, *, unquote: bool = False) -> str | None:
    rel = urllib.parse.unquote(raw_rel) if unquote else raw_rel
    rel = rel.strip()
    if not rel or rel.startswith("/") or rel.endswith("/") or "\n" in rel or "\r" in rel:
        return None
    parts = PurePosixPath(rel).parts
    if not parts or any(part in ("..", "") for part in parts):
        return None
    return rel


def _extract_bare_vault_relpath(segment: str, vault_dir: Path, *, unquote: bool = False) -> tuple[str, int] | None:
    """Extract (rel_path, consumed_len) from text immediately following the vault prefix.

    Checks existing files under `vault_dir` first so filenames with spaces, umlauts,
    or parentheses match cleanly even when followed by prose on the same line.
    Falls back to matching known Obsidian file extensions when `vault_dir` is absent.
    """
    if vault_dir.is_dir():
        vault_root = vault_dir.resolve()
        boundaries: list[int] = [len(segment)]
        for idx, ch in enumerate(segment):
            if ch in " \t,;)]}>\"'":
                boundaries.append(idx)
            elif ch in ".:" and (idx + 1 == len(segment) or segment[idx + 1] in " \t,;)]}>\"'"):
                boundaries.append(idx)
        for end in sorted(set(boundaries), reverse=True):
            if end <= 0:
                continue
            raw_cand = segment[:end]
            rel = _validate_vault_relpath(raw_cand, unquote=unquote)
            if rel is None:
                continue
            try:
                target = vault_dir / rel
                if target.is_file() and target.resolve().is_relative_to(vault_root):
                    return rel, end
            except OSError:
                continue

    match = KNOWN_VAULT_EXT_RE.match(segment)
    if match:
        raw_cand = match.group(1)
        rel = _validate_vault_relpath(raw_cand, unquote=unquote)
        if rel is not None:
            return rel, len(raw_cand)
    return None


def _render_line_with_obsidian_links(line: str, obsidian: ObsidianLinkConfig) -> tuple[str, str]:
    vault_prefix = str(obsidian.vault_dir).rstrip("/") + "/"
    if vault_prefix not in line:
        return line, html.escape(line)

    prefix_re = re.compile(
        r"(?P<md>\[(?P<md_label>[^\]\n]+)\]\(<?(?P<md_file>file://)?"
        + re.escape(vault_prefix)
        + r"(?P<md_rel>[^)\n>]+)>?\))"
        r"|(?P<bt>`(?P<bt_file>file://)?"
        + re.escape(vault_prefix)
        + r"(?P<bt_rel>[^`\n]+)`)"
        r"|(?P<bare>(?P<bare_file>file://)?"
        + re.escape(vault_prefix)
        + r")"
    )

    plain_parts: list[str] = []
    html_parts: list[str] = []
    pos = 0
    line_len = len(line)

    while pos < line_len:
        match = prefix_re.search(line, pos)
        if not match:
            tail = line[pos:]
            plain_parts.append(tail)
            html_parts.append(html.escape(tail))
            break

        if match.start() > pos:
            chunk = line[pos : match.start()]
            plain_parts.append(chunk)
            html_parts.append(html.escape(chunk))

        if match.group("md") is not None:
            label = match.group("md_label").strip()
            rel = _validate_vault_relpath(
                match.group("md_rel"), unquote=bool(match.group("md_file"))
            )
            if rel is not None:
                url = build_obsidian_url(rel, obsidian)
                display = label or rel
                plain_parts.append(f"{display} ({url})")
                html_parts.append(f'<a href="{html.escape(url, quote=True)}">{html.escape(display)}</a>')
            else:
                raw = match.group(0)
                plain_parts.append(raw)
                html_parts.append(html.escape(raw))
            pos = match.end()
            continue

        if match.group("bt") is not None:
            rel = _validate_vault_relpath(
                match.group("bt_rel"), unquote=bool(match.group("bt_file"))
            )
            if rel is not None:
                url = build_obsidian_url(rel, obsidian)
                plain_parts.append(f"{rel} ({url})")
                html_parts.append(f'<a href="{html.escape(url, quote=True)}">{html.escape(rel)}</a>')
            else:
                raw = match.group(0)
                plain_parts.append(raw)
                html_parts.append(html.escape(raw))
            pos = match.end()
            continue

        # Bare vault path: bound the candidate segment before the next vault prefix on this line
        next_match = prefix_re.search(line, match.end())
        segment_end = next_match.start() if next_match else line_len
        segment = line[match.end() : segment_end]
        extracted = _extract_bare_vault_relpath(
            segment, obsidian.vault_dir, unquote=bool(match.group("bare_file"))
        )
        if extracted is not None:
            rel, consumed = extracted
            url = build_obsidian_url(rel, obsidian)
            plain_parts.append(f"{rel} ({url})")
            html_parts.append(f'<a href="{html.escape(url, quote=True)}">{html.escape(rel)}</a>')
            pos = match.end() + consumed
        else:
            raw = match.group(0)
            plain_parts.append(raw)
            html_parts.append(html.escape(raw))
            pos = match.end()

    return "".join(plain_parts), "".join(html_parts)


def render_text_with_obsidian_links(
    text: str, obsidian: ObsidianLinkConfig | None
) -> tuple[str, str]:
    """Return (plain_text, html_text_with_br) converting vault file paths to Obsidian links."""
    if obsidian is None:
        return text, html.escape(text).replace("\n", "<br>")
    plain_lines: list[str] = []
    html_lines: list[str] = []
    for line in text.split("\n"):
        plain_line, html_line = _render_line_with_obsidian_links(line, obsidian)
        plain_lines.append(plain_line)
        html_lines.append(html_line)
    return "\n".join(plain_lines), "<br>".join(html_lines)


def format_matrix_reply(
    agy_response: str,
    transcript: str | None = None,
    obsidian: ObsidianLinkConfig | None = None,
) -> tuple[str, str]:
    """Return (plain_body, html_body) for a Matrix reply."""
    summary = agy_response.strip() or "No response."
    plain_summary, html_summary = render_text_with_obsidian_links(summary, obsidian)
    if transcript is not None:
        plain = f'🎤 "{transcript}"\n\n{plain_summary}'
        formatted = (
            f"<blockquote>🎤 {html.escape(transcript)}</blockquote>"
            f"<p>{html_summary}</p>"
        )
        return plain, formatted
    plain = plain_summary
    formatted = f"<p>{html_summary}</p>"
    return plain, formatted


@dataclasses.dataclass
class QueuedEvent:
    room_id: str
    event: dict[str, Any]
    batch_token: str
    is_last_in_batch: bool = True
    pending_reaction_id: str | None = None


def build_agy_command(
    config: Config,
    route: RoomRoute,
    prompt: str,
    conversation_id: str | None,
) -> list[str]:
    """Build the `agy -p` command, optionally wrapped in `bwrap` for kernel read-only mounts."""
    agy_cmd = [config.agy_bin]
    if route.project:
        agy_cmd.extend(["--project", route.project])
    agy_cmd.extend(
        [
            "--model",
            route.model,
            "--dangerously-skip-permissions",
            "--print-timeout",
            route.timeout,
            "--output-format",
            "json",
            "--add-dir",
            str(config.media_dir),
        ]
    )
    for extra_dir in route.add_dirs:
        agy_cmd.extend(["--add-dir", str(extra_dir)])
    if conversation_id:
        agy_cmd.extend(["--conversation", conversation_id])
    agy_cmd.extend(["-p", prompt])

    if not route.read_only_dirs:
        return agy_cmd

    bwrap_bin = config.bwrap_bin or shutil.which("bwrap")
    if not bwrap_bin:
        raise RuntimeError(
            f"Room {route.name} configures readOnlyDirs, but bwrap is not configured or found in PATH"
        )

    cmd = [bwrap_bin, "--dev-bind", "/", "/"]
    for ro_dir in route.read_only_dirs:
        ro_str = str(ro_dir)
        cmd.extend(["--ro-bind", ro_str, ro_str])
    cmd.extend(["--chdir", str(route.working_dir), "--die-with-parent", "--", *agy_cmd])
    return cmd


class MatrixBridge:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.state = StateStore(config.state_dir / "state.json")
        self.bot_user_id: str = ""
        self.queue: asyncio.Queue[QueuedEvent] = asyncio.Queue()
        self.warned_encrypted_rooms: set[str] = set()
        self.enqueued_events: set[str] = set()
        self._in_flight: int = 0
        self.stop_event = asyncio.Event()
        self.http = httpx.AsyncClient(
            headers={"Authorization": f"Bearer {config.access_token}"},
            timeout=httpx.Timeout(connect=10.0, read=60.0, write=30.0, pool=10.0),
        )
        self.plain_http = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=10.0, read=180.0, write=60.0, pool=10.0),
        )

    async def close(self) -> None:
        await self.http.aclose()
        await self.plain_http.aclose()

    def _url(self, path: str) -> str:
        return f"{self.config.homeserver}{path}"

    async def whoami(self) -> str:
        resp = await self.http.get(self._url("/_matrix/client/v3/account/whoami"))
        resp.raise_for_status()
        user_id = resp.json()["user_id"]
        LOG.info("Authenticated as %s on %s", user_id, self.config.homeserver)
        return user_id

    async def join_room(self, room_id: str) -> None:
        encoded = urllib.parse.quote(room_id, safe="")
        resp = await self.http.post(self._url(f"/_matrix/client/v3/join/{encoded}"), json={})
        resp.raise_for_status()
        LOG.info("Joined room %s", room_id)

    async def send_read_receipt(self, room_id: str, event_id: str) -> None:
        r_enc = urllib.parse.quote(room_id, safe="")
        e_enc = urllib.parse.quote(event_id, safe="")
        try:
            await self.http.post(
                self._url(f"/_matrix/client/v3/rooms/{r_enc}/receipt/m.read/{e_enc}"),
                json={},
            )
        except Exception as exc:
            LOG.debug("Read receipt failed for %s: %s", event_id, exc)

    async def set_typing(self, room_id: str, typing: bool, timeout_ms: int = 120_000) -> None:
        r_enc = urllib.parse.quote(room_id, safe="")
        u_enc = urllib.parse.quote(self.bot_user_id, safe="")
        payload: dict[str, Any] = {"typing": typing}
        if typing:
            payload["timeout"] = timeout_ms
        try:
            await self.http.put(
                self._url(f"/_matrix/client/v3/rooms/{r_enc}/typing/{u_enc}"),
                json=payload,
            )
        except Exception as exc:
            LOG.debug("Typing indicator failed in %s: %s", room_id, exc)

    async def send_reaction(self, room_id: str, event_id: str, key: str) -> str | None:
        r_enc = urllib.parse.quote(room_id, safe="")
        txn_id = uuid.uuid4().hex
        payload = {
            "m.relates_to": {
                "rel_type": "m.annotation",
                "event_id": event_id,
                "key": key,
            }
        }
        try:
            resp = await self.http.put(
                self._url(f"/_matrix/client/v3/rooms/{r_enc}/send/m.reaction/{txn_id}"),
                json=payload,
            )
            resp.raise_for_status()
            return resp.json().get("event_id")
        except Exception as exc:
            LOG.debug("Reaction %s failed on %s: %s", key, event_id, exc)
            return None

    async def redact_event(self, room_id: str, event_id: str) -> None:
        r_enc = urllib.parse.quote(room_id, safe="")
        e_enc = urllib.parse.quote(event_id, safe="")
        txn_id = uuid.uuid4().hex
        try:
            await self.http.put(
                self._url(f"/_matrix/client/v3/rooms/{r_enc}/redact/{e_enc}/{txn_id}"),
                json={"reason": "done"},
            )
        except Exception as exc:
            LOG.debug("Redact failed for %s: %s", event_id, exc)

    async def send_thread_reply(
        self,
        room_id: str,
        thread_root: str,
        reply_to: str,
        plain_body: str,
        html_body: str | None = None,
    ) -> str | None:
        r_enc = urllib.parse.quote(room_id, safe="")
        txn_id = uuid.uuid4().hex
        payload: dict[str, Any] = {
            "msgtype": "m.text",
            "body": plain_body,
            "m.relates_to": {
                "rel_type": "m.thread",
                "event_id": thread_root,
                "is_falling_back": True,
                "m.in_reply_to": {"event_id": reply_to},
            },
        }
        if html_body:
            payload["format"] = "org.matrix.custom.html"
            payload["formatted_body"] = html_body
        resp = await self.http.put(
            self._url(f"/_matrix/client/v3/rooms/{r_enc}/send/m.room.message/{txn_id}"),
            json=payload,
        )
        resp.raise_for_status()
        return resp.json().get("event_id")

    async def send_notice(self, room_id: str, body: str) -> None:
        r_enc = urllib.parse.quote(room_id, safe="")
        txn_id = uuid.uuid4().hex
        try:
            await self.http.put(
                self._url(f"/_matrix/client/v3/rooms/{r_enc}/send/m.room.message/{txn_id}"),
                json={"msgtype": "m.notice", "body": body},
            )
        except Exception as exc:
            LOG.warning("Failed to send notice to %s: %s", room_id, exc)

    def load_external_thread_conversation(self, room_id: str, thread_root: str) -> str | None:
        """Read an optional handoff file written by scheduled jobs (e.g. homelab-log-review)."""
        seed_dir = self.config.state_dir / "external_threads"
        if not seed_dir.is_dir():
            return None
        key_hash = hashlib.sha256(f"{room_id}:{thread_root}".encode("utf-8")).hexdigest()[:32]
        seed_file = seed_dir / f"{key_hash}.json"
        if not seed_file.is_file():
            return None
        try:
            data = json.loads(seed_file.read_text(encoding="utf-8"))
            if (
                isinstance(data, dict)
                and data.get("room_id") == room_id
                and data.get("event_id") == thread_root
                and isinstance(data.get("conversation_id"), str)
                and data["conversation_id"].strip()
            ):
                return data["conversation_id"].strip()
        except Exception as exc:
            LOG.warning("Failed to read external thread seed %s: %s", seed_file, exc)
        return None

    async def fetch_event_body(self, room_id: str, event_id: str) -> str | None:
        """Best-effort fetch of a parent Matrix event's text body for context on unmapped replies."""
        r_enc = urllib.parse.quote(room_id, safe="")
        e_enc = urllib.parse.quote(event_id, safe="")
        try:
            resp = await self.http.get(
                self._url(f"/_matrix/client/v3/rooms/{r_enc}/event/{e_enc}")
            )
            if resp.status_code != 200:
                return None
            content = resp.json().get("content")
            if isinstance(content, dict) and isinstance(content.get("body"), str):
                body = content["body"].strip()
                return body or None
        except Exception as exc:
            LOG.debug("Failed to fetch parent event %s in %s: %s", event_id, room_id, exc)
        return None

    async def download_mxc(self, mxc_url: str) -> bytes:
        server, media_id = parse_mxc_url(mxc_url)
        s_enc = urllib.parse.quote(server, safe="")
        m_enc = urllib.parse.quote(media_id, safe="")
        # Synapse 1.111+ uses authenticated media under /_matrix/client/v1/media/download
        resp = await self.http.get(
            self._url(f"/_matrix/client/v1/media/download/{s_enc}/{m_enc}"),
            follow_redirects=True,
        )
        if resp.status_code == 404:
            resp = await self.http.get(
                self._url(f"/_matrix/media/v3/download/{s_enc}/{m_enc}"),
                follow_redirects=True,
            )
        resp.raise_for_status()
        return resp.content

    async def transcribe_audio(self, audio_bytes: bytes, filename: str, mimetype: str) -> str:
        resp = await self.plain_http.post(
            self.config.speaches_url,
            files={"file": (filename, audio_bytes, mimetype)},
            data={"model": self.config.speaches_model},
        )
        resp.raise_for_status()
        ctype = resp.headers.get("content-type", "")
        if "json" in ctype:
            return str(resp.json().get("text", "")).strip()
        return resp.text.strip()

    async def alert_ntfy(self, title: str, message: str) -> None:
        if not self.config.ntfy_alert_url:
            return
        try:
            await self.plain_http.post(
                self.config.ntfy_alert_url,
                headers={"Title": title, "Tags": "x", "Priority": "high"},
                content=f"{self.config.hostname}: {message}".encode("utf-8"),
                timeout=10.0,
            )
        except Exception as exc:
            LOG.warning("Failed to send ntfy alert: %s", exc)

    def prune_old_media(self) -> None:
        if not self.config.media_dir.exists():
            return
        cutoff = time.time() - MEDIA_MAX_AGE_SECONDS
        for child in self.config.media_dir.iterdir():
            try:
                if child.stat().st_mtime < cutoff:
                    if child.is_dir():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        child.unlink(missing_ok=True)
            except OSError:
                continue

    def stage_media(self, event_id: str, filename: str, data: bytes) -> Path:
        safe_event = re.sub(r"[^\w\-]", "_", event_id).strip("_")[:64] or uuid.uuid4().hex
        event_dir = self.config.media_dir / safe_event
        event_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.config.media_dir, 0o700)
        os.chmod(event_dir, 0o700)
        dest = event_dir / filename
        dest.write_bytes(data)
        os.chmod(dest, 0o600)
        return dest

    async def run_agy(
        self, route: RoomRoute, prompt: str, conversation_id: str | None
    ) -> AgyResult:
        self.config.media_dir.mkdir(parents=True, exist_ok=True)
        for ro_dir in route.read_only_dirs:
            if not ro_dir.is_dir():
                raise RuntimeError(
                    f"Configured readOnlyDir {ro_dir} for room {route.name} does not exist"
                )
        cmd = build_agy_command(self.config, route, prompt, conversation_id)

        env = os.environ.copy()
        env["PATH"] = f"/home/kay/.local/bin:/run/current-system/sw/bin:{env.get('PATH', '')}"

        LOG.info(
            "Running agy (room=%s, project=%s, cwd=%s, model=%s, ro=%s, resume=%s)",
            route.name,
            route.project or "-",
            route.working_dir,
            route.model,
            ",".join(str(p) for p in route.read_only_dirs) if route.read_only_dirs else "-",
            conversation_id or "new",
        )
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(route.working_dir),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(
                proc.communicate(), timeout=route.subprocess_timeout
            )
        except asyncio.TimeoutError:
            proc.kill()
            await proc.communicate()
            raise RuntimeError(f"agy timed out after {route.timeout}")

        stdout = stdout_b.decode("utf-8", errors="replace")
        stderr = stderr_b.decode("utf-8", errors="replace").strip()

        if proc.returncode != 0:
            detail = stderr or stdout.strip() or f"exit code {proc.returncode}"
            raise RuntimeError(f"agy exited with {proc.returncode}: {detail[:500]}")

        result = parse_agy_output(stdout)
        if result.status and result.status.upper() not in {"SUCCESS", "OK", "COMPLETED"}:
            raise RuntimeError(f"agy returned status {result.status}: {result.response[:500]}")
        return result

    async def process_event(self, item: QueuedEvent) -> None:
        room_id = item.room_id
        event = item.event
        event_id = str(event.get("event_id", ""))
        content = event.get("content", {})
        msgtype = str(content.get("msgtype", ""))

        route = self.config.rooms.get(room_id)
        route_name = route.name if route is not None else room_id
        thread_root = self.state.resolve_thread_root(room_id, event_id, content)
        existing_conv_id = self.state.get_conversation_id(room_id, thread_root)
        if existing_conv_id is None and thread_root != event_id:
            existing_conv_id = self.load_external_thread_conversation(room_id, thread_root)

        origin_ts = event.get("origin_server_ts")
        if isinstance(origin_ts, (int, float)):
            timestamp = dt.datetime.fromtimestamp(origin_ts / 1000.0).astimezone()
        else:
            timestamp = dt.datetime.now().astimezone()
        timestamp_iso = timestamp.isoformat(timespec="seconds")

        typing_started = False
        try:
            if route is None:
                LOG.debug("Skipping event %s in unconfigured room %s", event_id, room_id)
                return

            await self.set_typing(room_id, True)
            typing_started = True
            transcript: str | None = None
            text = ""
            attachment_path: Path | None = None
            attachment_name: str | None = None
            attachment_mime: str | None = None
            attachment_size: int | None = None
            msg_kind = msgtype.removeprefix("m.")

            if msgtype in ("m.text", "m.notice"):
                raw_body = str(content.get("body", "")).strip()
                if content.get("m.relates_to", {}).get("m.in_reply_to"):
                    raw_body = strip_matrix_reply_fallback(raw_body)
                if not raw_body:
                    return
                text = raw_body
                msg_kind = "text"

            elif msgtype == "m.audio":
                mxc_url = content.get("url")
                if not isinstance(mxc_url, str) or not mxc_url:
                    raise RuntimeError("Voice message is missing media URL (encrypted attachment?)")
                info = content.get("info") if isinstance(content.get("info"), dict) else {}
                mimetype = str(info.get("mimetype") or "audio/ogg")
                filename, _ = extract_media_name_and_caption(content, default_stem="voice")
                LOG.info("Downloading voice message %s (%s)", event_id, filename)
                audio_bytes = await self.download_mxc(mxc_url)
                LOG.info("Transcribing %d bytes via Speaches", len(audio_bytes))
                transcript = await self.transcribe_audio(audio_bytes, filename, mimetype)
                if not transcript:
                    await self.send_thread_reply(
                        room_id,
                        thread_root,
                        event_id,
                        "I couldn't detect any speech in that voice message.",
                    )
                    await self.send_reaction(room_id, event_id, "❌")
                    return
                msg_kind = "voice"

            elif msgtype in ("m.image", "m.file", "m.video"):
                mxc_url = content.get("url")
                if not isinstance(mxc_url, str) or not mxc_url:
                    raise RuntimeError(f"{msg_kind} message is missing media URL (encrypted attachment?)")
                info = content.get("info") if isinstance(content.get("info"), dict) else {}
                attachment_mime = str(info.get("mimetype") or "application/octet-stream")
                attachment_name, caption = extract_media_name_and_caption(
                    content, default_stem=msg_kind
                )
                LOG.info("Downloading %s %s (%s)", msg_kind, event_id, attachment_name)
                media_bytes = await self.download_mxc(mxc_url)
                attachment_size = len(media_bytes)
                attachment_path = self.stage_media(event_id, attachment_name, media_bytes)
                text = caption

            else:
                return

            parent_context: str | None = None
            if existing_conv_id is None and thread_root != event_id:
                parent_context = await self.fetch_event_body(room_id, thread_root)

            prompt = build_prompt(
                route=route,
                is_followup=existing_conv_id is not None,
                timestamp_iso=timestamp_iso,
                msg_kind=msg_kind,
                text=text,
                transcript=transcript,
                attachment_path=attachment_path,
                attachment_name=attachment_name,
                attachment_mime=attachment_mime,
                attachment_size=attachment_size,
                parent_context=parent_context,
            )

            try:
                result = await self.run_agy(route, prompt, existing_conv_id)
            except RuntimeError as exc:
                if existing_conv_id is not None:
                    LOG.warning(
                        "Resuming conversation %s failed (%s); retrying in a fresh session",
                        existing_conv_id,
                        exc,
                    )
                    if parent_context is None and thread_root != event_id:
                        parent_context = await self.fetch_event_body(room_id, thread_root)
                    fresh_prompt = build_prompt(
                        route=route,
                        is_followup=False,
                        timestamp_iso=timestamp_iso,
                        msg_kind=msg_kind,
                        text=text,
                        transcript=transcript,
                        attachment_path=attachment_path,
                        attachment_name=attachment_name,
                        attachment_mime=attachment_mime,
                        attachment_size=attachment_size,
                        parent_context=parent_context,
                    )
                    result = await self.run_agy(route, fresh_prompt, None)
                else:
                    raise

            plain_reply, html_reply = format_matrix_reply(
                result.response, transcript=transcript, obsidian=self.config.obsidian
            )
            reply_event_id = await self.send_thread_reply(
                room_id, thread_root, event_id, plain_reply, html_reply
            )
            conv_id = result.conversation_id or existing_conv_id
            self.state.record_thread(
                room_id,
                thread_root,
                [event_id, reply_event_id] if reply_event_id else [event_id],
                conv_id,
            )
            await self.send_reaction(room_id, event_id, "✅")
            LOG.info(
                "Processed %s in %s (thread=%s, conv=%s)",
                event_id,
                route.name,
                thread_root,
                conv_id,
            )

        except Exception as exc:
            LOG.exception("Failed to process event %s in %s", event_id, route_name)
            await self.send_reaction(room_id, event_id, "❌")
            try:
                await self.send_thread_reply(
                    room_id,
                    thread_root,
                    event_id,
                    f"Failed to process message: {exc}",
                )
            except Exception:
                LOG.exception("Failed to send error reply to Matrix")
            await self.alert_ntfy(
                "agy-matrix-bridge failed", f"Room {route_name}, event {event_id}: {exc}"
            )

        finally:
            if typing_started:
                await self.set_typing(room_id, False)
            if item.pending_reaction_id:
                await self.redact_event(room_id, item.pending_reaction_id)
            self.state.mark_processed(event_id)
            if item.is_last_in_batch:
                self.state.next_batch = item.batch_token
            self.state.save()
            self.enqueued_events.discard(event_id)
            self._in_flight = max(0, self._in_flight - 1)

    async def worker_loop(self) -> None:
        last_prune = time.time()
        while not self.stop_event.is_set():
            try:
                item = await asyncio.wait_for(self.queue.get(), timeout=1.0)
            except asyncio.TimeoutError:
                if time.time() - last_prune > 3600:
                    self.prune_old_media()
                    last_prune = time.time()
                continue
            try:
                await self.process_event(item)
            finally:
                self.queue.task_done()

    async def handle_invites(self, invites: dict[str, Any]) -> None:
        for room_id, room_data in invites.items():
            events = room_data.get("invite_state", {}).get("events", [])
            invited_by_allowed = any(
                ev.get("sender") == self.config.allowed_user for ev in events
            )
            if invited_by_allowed:
                try:
                    await self.join_room(room_id)
                    if room_id not in self.config.rooms:
                        LOG.info(
                            "Joined unconfigured room %s; add it to NixOS/modules/agy-matrix-bridge.nix to enable",
                            room_id,
                        )
                        await self.send_notice(
                            room_id,
                            f"Joined room {room_id}. This room is not configured yet — add it to "
                            "NixOS/modules/agy-matrix-bridge.nix to route messages here to a skill or project.",
                        )
                except Exception as exc:
                    LOG.warning("Failed to join invited room %s: %s", room_id, exc)
            else:
                LOG.warning("Ignoring invite to %s from non-allowlisted user", room_id)

    async def initial_sync_if_needed(self) -> None:
        if self.state.next_batch:
            LOG.info("Resuming sync from saved batch token")
            return
        LOG.info("No saved sync token; performing initial sync to skip historical backlog")
        resp = await self.http.get(
            self._url("/_matrix/client/v3/sync"),
            params={"timeout": "0"},
        )
        resp.raise_for_status()
        data = resp.json()
        await self.handle_invites(data.get("rooms", {}).get("invite", {}))
        self.state.next_batch = data["next_batch"]
        self.state.save()
        LOG.info("Initial sync complete")

    async def sync_loop(self) -> None:
        backoff = 2.0
        while not self.stop_event.is_set():
            try:
                if not self.bot_user_id:
                    self.bot_user_id = await self.whoami()
                await self.initial_sync_if_needed()
                break
            except Exception as exc:
                LOG.warning("Startup handshake failed (%s); retrying in %.0fs", exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 30.0)

        memory_since = self.state.next_batch
        backoff = 2.0

        while not self.stop_event.is_set():
            try:
                params = {"timeout": "30000"}
                if memory_since:
                    params["since"] = memory_since
                resp = await self.http.get(self._url("/_matrix/client/v3/sync"), params=params)
                resp.raise_for_status()
                data = resp.json()
                backoff = 2.0

                next_batch = data.get("next_batch")
                if not next_batch:
                    continue

                await self.handle_invites(data.get("rooms", {}).get("invite", {}))

                batch_events: list[tuple[str, dict[str, Any]]] = []
                for room_id, room_data in data.get("rooms", {}).get("join", {}).items():
                    if room_id not in self.config.rooms:
                        continue
                    events = room_data.get("timeline", {}).get("events", [])
                    for ev in events:
                        sender = ev.get("sender")
                        if sender == self.bot_user_id or sender != self.config.allowed_user:
                            continue

                        ev_id = str(ev.get("event_id", ""))
                        if not ev_id or self.state.is_processed(ev_id) or ev_id in self.enqueued_events:
                            continue

                        ev_type = ev.get("type")
                        if ev_type == "m.room.encrypted":
                            if room_id not in self.warned_encrypted_rooms:
                                self.warned_encrypted_rooms.add(room_id)
                                LOG.warning("Received encrypted event in %s; notifying user", room_id)
                                await self.send_notice(
                                    room_id,
                                    "This room is encrypted, so I cannot read messages here. "
                                    "Please create an unencrypted room and invite me.",
                                )
                            continue

                        if ev_type != "m.room.message":
                            continue

                        msgtype = ev.get("content", {}).get("msgtype")
                        if msgtype not in SUPPORTED_MSGTYPES:
                            continue

                        batch_events.append((room_id, ev))

                for idx, (room_id, ev) in enumerate(batch_events):
                    ev_id = str(ev["event_id"])
                    self.enqueued_events.add(ev_id)
                    self._in_flight += 1
                    await self.send_read_receipt(room_id, ev_id)
                    pending_id = await self.send_reaction(room_id, ev_id, "⏳")
                    await self.queue.put(
                        QueuedEvent(
                            room_id=room_id,
                            event=ev,
                            batch_token=next_batch,
                            is_last_in_batch=(idx == len(batch_events) - 1),
                            pending_reaction_id=pending_id,
                        )
                    )

                memory_since = next_batch
                if not batch_events and self._in_flight == 0:
                    self.state.next_batch = next_batch
                    self.state.save()

            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOG.warning("Sync error (%s); retrying in %.0fs", exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 30.0)

    async def run(self) -> None:
        self.config.state_dir.mkdir(parents=True, exist_ok=True)
        self.config.media_dir.mkdir(parents=True, exist_ok=True)
        self.prune_old_media()

        if not self.config.rooms:
            LOG.warning("No Matrix rooms configured; bridge will ignore all room messages")
        else:
            for route in self.config.rooms.values():
                LOG.info(
                    "Configured room %s (%s): project=%s, cwd=%s, skill=%s, model=%s, ro=%s",
                    route.room_id,
                    route.name,
                    route.project or "-",
                    route.working_dir,
                    route.skill or "-",
                    route.model,
                    ",".join(str(p) for p in route.read_only_dirs) if route.read_only_dirs else "-",
                )

        worker = asyncio.create_task(self.worker_loop(), name="agy-worker")
        syncer = asyncio.create_task(self.sync_loop(), name="matrix-sync")
        try:
            await self.stop_event.wait()
        finally:
            syncer.cancel()
            worker.cancel()
            await asyncio.gather(syncer, worker, return_exceptions=True)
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
    bridge = MatrixBridge(config)

    async def _run() -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, bridge.stop_event.set)
        await bridge.run()

    asyncio.run(_run())


if __name__ == "__main__":
    main()
