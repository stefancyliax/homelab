#!/usr/bin/env python3
"""Unit tests for agy-matrix-bridge thread metadata environment exposure."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

_MODULE_DIR = Path(__file__).resolve().parent


def _load_bridge_module():
    # Provide lightweight stubs when optional runtime deps (httpx, markdown_it, nh3)
    # are not installed in the bare system Python environment.
    if "httpx" not in sys.modules:
        httpx_stub = types.ModuleType("httpx")

        class _DummyClient:
            def __init__(self, *args, **kwargs):
                pass

            async def aclose(self):
                pass

        class _DummyTimeout:
            def __init__(self, *args, **kwargs):
                pass

        httpx_stub.AsyncClient = _DummyClient
        httpx_stub.Client = _DummyClient
        httpx_stub.Timeout = _DummyTimeout
        sys.modules["httpx"] = httpx_stub

    if "matrix_format" not in sys.modules:
        mf_stub = types.ModuleType("matrix_format")

        class _ObsidianLinkConfig:
            def __init__(self, opener_url, vault_name, vault_dir):
                self.opener_url = opener_url
                self.vault_name = vault_name
                self.vault_dir = vault_dir

        mf_stub.ObsidianLinkConfig = _ObsidianLinkConfig
        mf_stub.build_obsidian_url = lambda rel, cfg: f"{cfg.opener_url}?file={rel}"
        mf_stub.markdown_to_matrix_html = lambda text: f"<p>{text}</p>"
        mf_stub.render_markdown_to_matrix = lambda text, obsidian=None: (text, f"<p>{text}</p>")
        sys.modules["matrix_format"] = mf_stub

    spec = importlib.util.spec_from_file_location("agy_matrix_bridge", _MODULE_DIR / "bridge.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["agy_matrix_bridge"] = mod
    spec.loader.exec_module(mod)
    return mod


bridge = _load_bridge_module()


class BridgeEnvTests(unittest.TestCase):
    def test_build_agy_env_sets_matrix_thread_vars(self) -> None:
        env = bridge.build_agy_env(
            {"PATH": "/usr/bin", "EXISTING": "1"},
            room_id="!room:example",
            thread_root="$root123",
            event_id="$event456",
        )
        self.assertEqual(env["MATRIX_ROOM_ID"], "!room:example")
        self.assertEqual(env["MATRIX_THREAD_ROOT"], "$root123")
        self.assertEqual(env["MATRIX_EVENT_ID"], "$event456")
        self.assertEqual(env["EXISTING"], "1")
        self.assertTrue(env["PATH"].startswith("/run/current-system/sw/bin:/home/kay/.local/bin:"))

    def test_run_agy_passes_matrix_env_to_subprocess(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            route = bridge.RoomRoute(
                room_id="!room:example",
                name="Product Deals",
                project="Homelab",
                working_dir=tmp_path,
                model="gemini-helium-medium",
                timeout="5m",
                subprocess_timeout=360.0,
            )
            cfg = bridge.Config(
                homeserver="http://127.0.0.1:8008",
                access_token="secret",
                allowed_user="@stefan:example",
                speaches_url="http://127.0.0.1:8000/v1/audio/transcriptions",
                speaches_model="whisper",
                agy_bin="/run/current-system/sw/bin/agy",
                rooms={route.room_id: route},
                state_dir=tmp_path / "state",
                media_dir=tmp_path / "media",
                ntfy_alert_url="",
                hostname="agent-node",
            )
            mb = bridge.MatrixBridge(cfg)

            captured_env: dict[str, str] = {}

            class _FakeProc:
                returncode = 0

                async def communicate(self):
                    out = json.dumps({"response": "ok", "conversation_id": "conv-1", "status": "OK"})
                    return out.encode("utf-8"), b""

            async def _fake_exec(*cmd, **kwargs):
                captured_env.update(kwargs["env"])
                return _FakeProc()

            with mock.patch("asyncio.create_subprocess_exec", side_effect=_fake_exec):
                res = asyncio.run(
                    mb.run_agy(
                        route,
                        "test prompt",
                        None,
                        room_id="!room:example",
                        thread_root="$root-abc",
                        event_id="$ev-xyz",
                    )
                )

            self.assertEqual(res.response, "ok")
            self.assertEqual(captured_env["MATRIX_ROOM_ID"], "!room:example")
            self.assertEqual(captured_env["MATRIX_THREAD_ROOT"], "$root-abc")
            self.assertEqual(captured_env["MATRIX_EVENT_ID"], "$ev-xyz")


if __name__ == "__main__":
    unittest.main()
