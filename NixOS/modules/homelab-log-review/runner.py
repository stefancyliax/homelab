#!/usr/bin/env python3
"""Daily homelab log review runner for agent-node.

Invokes `agy -p --output-format json` in `/home/kay/workspace/homelab` using the
`homelab-log-review` skill (which queries Loki exclusively through Executor's
`homelab-logs` tools), posts the resulting English report to the configured
Matrix room as `@agy`, and seeds the Matrix event -> `agy` conversation mapping
for `agy-matrix-bridge` so thread replies resume the same session.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
import html
import json
import logging
import os
import re
import subprocess
import sys
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

import httpx

LOG = logging.getLogger("homelab-log-review")

DEFAULT_LOOKBACK_SECONDS = 24 * 3600
MIN_LOOKBACK_SECONDS = 10 * 60
MAX_LOOKBACK_SECONDS = 72 * 3600
OVERLAP_SECONDS = 120
SEED_MAX_AGE_SECONDS = 30 * 24 * 3600


def parse_duration_seconds(value: str, default: float = 600.0) -> float:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smh]?)\s*", value)
    if not match:
        return default
    amount = float(match.group(1))
    unit = match.group(2)
    multiplier = {"": 1.0, "s": 1.0, "m": 60.0, "h": 3600.0}[unit]
    return amount * multiplier


@dataclasses.dataclass(frozen=True)
class Config:
    agy_bin: str
    agy_project: str | None
    agy_model: str
    agy_timeout: str
    subprocess_timeout: float
    work_dir: Path
    state_dir: Path
    bridge_seed_dir: Path | None
    matrix_homeserver: str
    matrix_access_token: str
    matrix_room_id: str

    @classmethod
    def from_env(cls) -> Config:
        token = os.environ.get("MATRIX_ACCESS_TOKEN", "").strip()
        if not token:
            raise RuntimeError("MATRIX_ACCESS_TOKEN is required")
        room_id = os.environ.get("MATRIX_ROOM_ID", "").strip()
        if not room_id.startswith("!"):
            raise RuntimeError(f"Invalid MATRIX_ROOM_ID: {room_id!r}")

        timeout_str = os.environ.get("AGY_TIMEOUT", "10m").strip() or "10m"
        project_raw = os.environ.get("AGY_PROJECT", "Homelab").strip()
        seed_raw = os.environ.get("BRIDGE_SEED_DIR", "").strip()

        return cls(
            agy_bin=os.environ.get("AGY_BIN", "/home/kay/.local/bin/agy"),
            agy_project=project_raw or None,
            agy_model=os.environ.get("AGY_MODEL", "gemini-4-neon-medium").strip()
            or "gemini-4-neon-medium",
            agy_timeout=timeout_str,
            subprocess_timeout=parse_duration_seconds(timeout_str, default=600.0) + 120.0,
            work_dir=Path(os.environ.get("WORK_DIR", "/home/kay/workspace/homelab")),
            state_dir=Path(
                os.environ.get("STATE_DIR", "/home/kay/.local/state/homelab-log-review")
            ),
            bridge_seed_dir=Path(seed_raw) if seed_raw else None,
            matrix_homeserver=os.environ.get(
                "MATRIX_HOMESERVER", "http://10.1.23.12:8008"
            ).rstrip("/"),
            matrix_access_token=token,
            matrix_room_id=room_id,
        )


@dataclasses.dataclass
class AgyResult:
    response: str
    conversation_id: str | None
    status: str | None


def parse_agy_output(stdout: str) -> AgyResult:
    text = stdout.strip()
    if not text:
        return AgyResult(response="", conversation_id=None, status=None)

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
        return AgyResult(response=text, conversation_id=None, status=None)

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
    return AgyResult(response=response.strip(), conversation_id=conv_id, status=status)


def load_state(state_file: Path) -> dict[str, Any]:
    if not state_file.exists():
        return {}
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        LOG.warning("Failed to load %s (%s); starting fresh", state_file, exc)
        return {}


def save_state(state_file: Path, data: dict[str, Any]) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_file.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, state_file)


def compute_window(state: dict[str, Any], now_utc: dt.datetime) -> tuple[dt.datetime, dt.datetime]:
    start_utc = now_utc - dt.timedelta(seconds=DEFAULT_LOOKBACK_SECONDS)
    last_end_raw = state.get("last_run_end")
    if isinstance(last_end_raw, str) and last_end_raw.strip():
        try:
            parsed = dt.datetime.fromisoformat(last_end_raw.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            parsed = parsed.astimezone(dt.timezone.utc)
            age = (now_utc - parsed).total_seconds()
            if MIN_LOOKBACK_SECONDS <= age <= MAX_LOOKBACK_SECONDS:
                start_utc = parsed - dt.timedelta(seconds=OVERLAP_SECONDS)
            elif age > MAX_LOOKBACK_SECONDS:
                start_utc = now_utc - dt.timedelta(seconds=MAX_LOOKBACK_SECONDS)
        except ValueError:
            LOG.warning("Ignoring unparseable last_run_end: %r", last_end_raw)
    return start_utc, now_utc


def build_prompt(start_utc: dt.datetime, end_utc: dt.datetime, local_date: str) -> str:
    start_iso = start_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    end_iso = end_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    hours = (end_utc - start_utc).total_seconds() / 3600.0
    return (
        "Run the `homelab-log-review` skill in `/home/kay/workspace/homelab` for the daily scheduled log scan.\n"
        "\n"
        f"- Report date (Europe/Berlin): {local_date}\n"
        f"- Exact scan window (UTC): start=`{start_iso}`, end=`{end_iso}` (~{hours:.1f}h)\n"
        "- Pass these exact `start` and `end` timestamps to Executor's `homelab-logs` tools (`detectAnomalies`, `summary`, `queryLogs`, `queryRaw`).\n"
        "- Pipe the `detectAnomalies` JSON into `homelab-log-baseline ingest --date "
        + local_date
        + "` so the 90-day local baseline is updated and locally muted / known-periodic patterns are filtered.\n"
        "- Focus the report on genuinely NEW, SPIKING, or otherwise weird findings (include `[sig:<id>]` on findings so the user can mute them in a thread reply).\n"
        "- Stay strictly read-only on `/home/kay/workspace/homelab` (never edit, create, or delete files in the git repo).\n"
        "- Consult `.agents/skills/homelab-log-review/known-noise.md` to filter known benign patterns.\n"
        "- Write your final response as a concise, Matrix-ready English report following the skill's format.\n"
        "- Even if no weird logs are found, return a brief `✅ Homelab Log Review ("
        + local_date
        + ") — All clear` daily heartbeat summary.\n"
        "- Do NOT emit `file://` or `conversation://` links."
    )


def _render_inline_md(text: str) -> str:
    """Render minimal inline Markdown (`code`, **bold**) safely to HTML."""
    parts = re.split(r"(`[^`\n]+`)", text)
    out: list[str] = []
    for part in parts:
        if part.startswith("`") and part.endswith("`") and len(part) >= 2:
            out.append(f"<code>{html.escape(part[1:-1])}</code>")
        else:
            escaped = html.escape(part)
            escaped = re.sub(r"\*\*([^\n*]+?)\*\*", r"<strong>\1</strong>", escaped)
            out.append(escaped)
    return "".join(out)


def markdown_to_matrix_html(text: str) -> str:
    """Convert concise Markdown report text into Matrix-safe HTML."""
    lines = text.splitlines()
    blocks: list[str] = []
    in_code = False
    code_lines: list[str] = []
    list_items: list[str] = []
    para_lines: list[str] = []

    def flush_para() -> None:
        if para_lines:
            blocks.append("<p>" + "<br>".join(_render_inline_md(x) for x in para_lines) + "</p>")
            para_lines.clear()

    def flush_list() -> None:
        if list_items:
            blocks.append("<ul>" + "".join(f"<li>{item}</li>" for item in list_items) + "</ul>")
            list_items.clear()

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            flush_para()
            flush_list()
            if in_code:
                blocks.append(f"<pre><code>{html.escape(chr(10).join(code_lines))}</code></pre>")
                code_lines.clear()
                in_code = False
            else:
                in_code = True
            continue

        if in_code:
            code_lines.append(line)
            continue

        if not stripped:
            flush_para()
            flush_list()
            continue

        heading = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if heading:
            flush_para()
            flush_list()
            level = min(4, len(heading.group(1)) + 1)
            blocks.append(f"<h{level}>{_render_inline_md(heading.group(2))}</h{level}>")
            continue

        bullet = re.match(r"^[-*]\s+(.*)$", stripped)
        if bullet:
            flush_para()
            list_items.append(_render_inline_md(bullet.group(1)))
            continue

        flush_list()
        para_lines.append(stripped)

    if in_code and code_lines:
        blocks.append(f"<pre><code>{html.escape(chr(10).join(code_lines))}</code></pre>")
    flush_para()
    flush_list()
    return "\n".join(blocks) or f"<p>{html.escape(text)}</p>"


def run_agy(config: Config, prompt: str) -> AgyResult:
    cmd = [config.agy_bin]
    if config.agy_project:
        cmd.extend(["--project", config.agy_project])
    cmd.extend(
        [
            "--model",
            config.agy_model,
            "--dangerously-skip-permissions",
            "--print-timeout",
            config.agy_timeout,
            "--output-format",
            "json",
            "--add-dir",
            str(config.state_dir),
            "-p",
            prompt,
        ]
    )

    env = os.environ.copy()
    env["PATH"] = f"/home/kay/.local/bin:/run/current-system/sw/bin:{env.get('PATH', '')}"

    LOG.info(
        "Running agy (project=%s, model=%s, cwd=%s, timeout=%s)",
        config.agy_project or "-",
        config.agy_model,
        config.work_dir,
        config.agy_timeout,
    )
    proc = subprocess.run(
        cmd,
        cwd=str(config.work_dir),
        env=env,
        capture_output=True,
        text=True,
        timeout=config.subprocess_timeout,
    )
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        raise RuntimeError(f"agy exited with {proc.returncode}: {detail[:800]}")

    result = parse_agy_output(proc.stdout)
    if result.status and result.status.upper() not in {"SUCCESS", "OK", "COMPLETED"}:
        raise RuntimeError(f"agy returned status {result.status}: {result.response[:500]}")
    if not result.response:
        raise RuntimeError("agy returned an empty report")
    return result


def send_matrix_report(config: Config, plain_body: str, html_body: str) -> str | None:
    r_enc = urllib.parse.quote(config.matrix_room_id, safe="")
    txn_id = uuid.uuid4().hex
    payload: dict[str, Any] = {
        "msgtype": "m.text",
        "body": plain_body,
        "format": "org.matrix.custom.html",
        "formatted_body": html_body,
    }
    url = f"{config.matrix_homeserver}/_matrix/client/v3/rooms/{r_enc}/send/m.room.message/{txn_id}"
    with httpx.Client(
        headers={"Authorization": f"Bearer {config.matrix_access_token}"},
        timeout=httpx.Timeout(connect=10.0, read=30.0, write=30.0, pool=10.0),
    ) as client:
        resp = client.put(url, json=payload)
        resp.raise_for_status()
        event_id = resp.json().get("event_id")
        return str(event_id) if event_id else None


def seed_bridge_thread(
    seed_dir: Path | None, room_id: str, event_id: str | None, conversation_id: str | None
) -> None:
    """Write a small handoff file so agy-matrix-bridge resumes this session on thread replies."""
    if seed_dir is None or not event_id or not conversation_id:
        return
    try:
        seed_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(seed_dir, 0o700)

        # Prune stale seed files
        cutoff = time.time() - SEED_MAX_AGE_SECONDS
        for child in seed_dir.glob("*.json"):
            try:
                if child.stat().st_mtime < cutoff:
                    child.unlink(missing_ok=True)
            except OSError:
                continue

        key_hash = hashlib.sha256(f"{room_id}:{event_id}".encode("utf-8")).hexdigest()[:32]
        dest = seed_dir / f"{key_hash}.json"
        tmp = seed_dir / f".{key_hash}.{uuid.uuid4().hex}.tmp"
        payload = {
            "room_id": room_id,
            "event_id": event_id,
            "conversation_id": conversation_id,
            "created_at": time.time(),
        }
        tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, dest)
        LOG.info("Seeded bridge thread mapping %s -> %s", event_id, conversation_id)
    except Exception as exc:
        LOG.warning("Failed to seed bridge thread mapping (non-fatal): %s", exc)


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    config = Config.from_env()
    state_file = config.state_dir / "state.json"
    state = load_state(state_file)

    now_utc = dt.datetime.now(dt.timezone.utc)
    local_date = dt.datetime.now().astimezone().strftime("%Y-%m-%d")
    start_utc, end_utc = compute_window(state, now_utc)

    prompt = build_prompt(start_utc, end_utc, local_date)
    result = run_agy(config, prompt)

    html_body = markdown_to_matrix_html(result.response)
    event_id = send_matrix_report(config, result.response, html_body)
    LOG.info(
        "Posted daily log review to Matrix (room=%s, event=%s, conv=%s)",
        config.matrix_room_id,
        event_id or "-",
        result.conversation_id or "-",
    )

    seed_bridge_thread(config.bridge_seed_dir, config.matrix_room_id, event_id, result.conversation_id)

    save_state(
        state_file,
        {
            "last_run_start": start_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "last_run_end": end_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "last_event_id": event_id,
            "last_conversation_id": result.conversation_id,
        },
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        LOG.exception("Daily homelab log review failed: %s", exc)
        raise SystemExit(1)
