"""Unit tests for the shared Matrix Markdown renderer and @agy sender integration."""

from __future__ import annotations

import html
import importlib.util
import sys
from pathlib import Path

import pytest

LIB_DIR = Path(__file__).resolve().parent
MODULES_DIR = LIB_DIR.parent
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

import matrix_format  # noqa: E402
from matrix_format import (  # noqa: E402
    ObsidianLinkConfig,
    build_obsidian_url,
    markdown_to_matrix_html,
    render_inline_markdown_to_matrix_html,
    render_markdown_to_matrix,
    sanitize_matrix_html,
)


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _obsidian_cfg(vault_dir: Path | None = None) -> ObsidianLinkConfig:
    return ObsidianLinkConfig(
        opener_url="https://obsidian.home.stefancyliax.de/open",
        vault_name="Knowledgebase",
        vault_dir=vault_dir or Path("/home/kay/knowledgebase"),
    )


def test_ask_screenshot_example_renders_properly() -> None:
    """Covers the real-world Ask room screenshot reported in issue #23."""
    md = (
        "**2. Integrierte GPUs (iGPUs)**\n"
        "- **`vault`**: **Intel UHD 770 (32 EU)** (`8086:4680`)\n"
        "  - Durchgereicht an `storage-node` (geprüft mit `vainfo`)\n"
        "  - CPU: i5-12600K (VM 891)\n"
        "- **`phil`**: Iris Xe (80 EU), CPU i5-1235U\n"
        "- **`nuc`**: Iris Plus 655, CPU i3-8109U\n"
        "\n"
        "**Quellen:**\n"
        "- `homelab: docs/architecture.md`\n"
        "- `homelab: docs/proxmox-setup.md`\n"
        "- `/home/kay/knowledgebase/10 Projects/Backlog/Decision - New GPU.md`\n"
        "- Vault-Verzeichnis: `/home/kay/knowledgebase`"
    )
    plain, html_out = render_markdown_to_matrix(md, obsidian=_obsidian_cfg())

    # Bold & bold+code rendered properly, no raw ** or ` leaked
    assert "<strong>2. Integrierte GPUs (iGPUs)</strong>" in html_out
    assert "<strong><code>vault</code></strong>" in html_out
    assert "<strong>Intel UHD 770 (32 EU)</strong>" in html_out
    assert "<strong>Quellen:</strong>" in html_out
    assert "**" not in html_out

    # Inline code spans rendered as <code>, no spurious .md auto-linking
    assert "<code>8086:4680</code>" in html_out
    assert "<code>storage-node</code>" in html_out
    assert "<code>vainfo</code>" in html_out
    assert "<code>homelab: docs/architecture.md</code>" in html_out
    assert "<code>homelab: docs/proxmox-setup.md</code>" in html_out
    assert "http://architecture.md" not in html_out
    assert "http://proxmox-setup.md" not in html_out

    # Vault root directory stays <code>, NOT turned into a broken link
    assert "<code>/home/kay/knowledgebase</code>" in html_out

    # Nested semantic lists
    assert "<ul>" in html_out
    assert html_out.count("<ul>") >= 3  # top list + nested sub-list + Quellen list

    # Obsidian link rewritten cleanly
    expected_url = build_obsidian_url("10 Projects/Backlog/Decision - New GPU.md", _obsidian_cfg())
    expected_href = html.escape(expected_url, quote=True)
    assert f'<a href="{expected_href}">10 Projects/Backlog/Decision - New GPU.md</a>' in html_out
    assert f"10 Projects/Backlog/Decision - New GPU.md ({expected_url})" in plain


def test_obsidian_links_with_underscores_spaces_and_parentheses(tmp_path: Path) -> None:
    vault = tmp_path / "knowledgebase"
    note = vault / "10 Projects" / "Note (2026) — A_B_C.md"
    note.parent.mkdir(parents=True)
    note.write_text("# test\n", encoding="utf-8")
    cfg = _obsidian_cfg(vault)

    md = (
        f"- Bare: {note} (aktualisiert)\n"
        f"- Backticked: `{note}`\n"
        f"- Bold backticked: **`{vault}/_Meta/foo_bar.md`**\n"
        f"- Bold bare: **{vault}/_Meta/foo_bar.md**\n"
        f"- Markdown link: [My **Note**]({note})\n"
        f"- File URI link: [Encoded](file://{vault}/10%20Projects/Note%20(2026)%20%E2%80%94%20A_B_C.md)\n"
    )
    plain, html_out = render_markdown_to_matrix(md, obsidian=cfg)

    rel_note = "10 Projects/Note (2026) — A_B_C.md"
    url_note = build_obsidian_url(rel_note, cfg)
    href_note = html.escape(url_note, quote=True)
    url_meta = build_obsidian_url("_Meta/foo_bar.md", cfg)
    href_meta = html.escape(url_meta, quote=True)

    # Underscores in filenames must NOT become <em> italics
    assert "<em>" not in html_out
    assert f'<a href="{href_note}">{rel_note}</a> (aktualisiert)' in html_out
    assert f'<strong><a href="{href_meta}">_Meta/foo_bar.md</a></strong>' in html_out
    assert f'<a href="{href_note}">My <strong>Note</strong></a>' in html_out
    assert f'<a href="{href_note}">Encoded</a>' in html_out
    assert f"{rel_note} ({url_note}) (aktualisiert)" in plain


def test_obsidian_links_untouched_in_fences_commands_urls_and_traversal() -> None:
    cfg = _obsidian_cfg()
    md = (
        "```bash\n"
        "cat /home/kay/knowledgebase/50 Daily Notes/2026-12-24.md\n"
        "```\n"
        "\n"
        "Inline command: `ls /home/kay/knowledgebase/50 Daily Notes/2026-12-24.md`\n"
        "External URL: https://example.com/home/kay/knowledgebase/foo.md\n"
        "Traversal: /home/kay/knowledgebase/../etc/passwd\n"
        "Traversal backtick: `/home/kay/knowledgebase/../etc/passwd`\n"
        "Bare prose filename: see docs/architecture.md and proxmox-setup.md.\n"
    )
    plain, html_out = render_markdown_to_matrix(md, obsidian=cfg)

    assert "obsidian.home.stefancyliax.de" not in html_out
    assert "obsidian.home.stefancyliax.de" not in plain
    assert '<pre><code class="language-bash">cat /home/kay/knowledgebase/50 Daily Notes/2026-12-24.md\n</code></pre>' in html_out
    assert "<code>ls /home/kay/knowledgebase/50 Daily Notes/2026-12-24.md</code>" in html_out
    assert '<a href="https://example.com/home/kay/knowledgebase/foo.md">' in html_out
    assert "architecture.md</a>" not in html_out
    assert "proxmox-setup.md</a>" not in html_out


def test_markdown_features_headings_lists_quotes_tables_strikethrough_urls() -> None:
    md = (
        "## Summary\n"
        "\n"
        "> Quoted *italic* and ~~old~~ text.\n"
        "\n"
        "3. Third item with [GitHub](https://github.com/stefancyliax/homelab)\n"
        "4. Bare URL (https://github.com/stefancyliax/homelab/issues/23).\n"
        "\n"
        "| Node | Note |\n"
        "| --- | --- |\n"
        "| `agent-node` | /home/kay/knowledgebase/50 Daily Notes/2026-12-24.md |\n"
        "\n"
        "---\n"
    )
    _, html_out = render_markdown_to_matrix(md, obsidian=_obsidian_cfg())

    assert "<h2>Summary</h2>" in html_out
    assert "<blockquote>" in html_out
    assert "<em>italic</em>" in html_out
    assert "<s>old</s>" in html_out
    assert '<ol start="3">' in html_out
    assert '<a href="https://github.com/stefancyliax/homelab">GitHub</a>' in html_out
    assert '(<a href="https://github.com/stefancyliax/homelab/issues/23">https://github.com/stefancyliax/homelab/issues/23</a>).' in html_out
    assert "<table>" in html_out
    assert "<td><code>agent-node</code></td>" in html_out
    expected_url = build_obsidian_url("50 Daily Notes/2026-12-24.md", _obsidian_cfg())
    expected_href = html.escape(expected_url, quote=True)
    assert f'<td><a href="{expected_href}">50 Daily Notes/2026-12-24.md</a></td>' in html_out
    assert "<hr>" in html_out


def test_html_injection_and_disallowed_schemes_sanitized() -> None:
    md = (
        '<script>alert("xss")</script>\n'
        '<img src="x" onerror="alert(1)">\n'
        "Use `<repo>: <relative-path>` or <host>:<port>.\n"
        "Bad links: [js](javascript:alert(1)) and [local](file:///etc/passwd) and [conv](conversation://abc-123).\n"
    )
    html_out = markdown_to_matrix_html(md)

    assert "<script" not in html_out
    assert "<img" not in html_out
    assert "&lt;script&gt;" in html_out
    assert "&lt;img " in html_out
    assert "<a " not in html_out
    assert "<a>" not in html_out
    assert "conversation://" not in html_out
    assert "&lt;host&gt;:&lt;port&gt;" in html_out
    assert "conv" in html_out


def test_sanitize_matrix_html_strips_disallowed_attrs_and_tags() -> None:
    dirty = (
        '<p onclick="evil()">hi <iframe src="https://evil.example"></iframe>'
        '<code class="language-python">ok</code>'
        '<code class="evil-class">nope</code>'
        '<a href="https://example.com" target="_blank" style="color:red">link</a>'
        '<a href="data:text/html,hi">bad</a></p>'
    )
    cleaned = sanitize_matrix_html(dirty)

    assert "onclick" not in cleaned
    assert "<iframe" not in cleaned
    assert '<code class="language-python">ok</code>' in cleaned
    assert "evil-class" not in cleaned
    assert "<code>nope</code>" in cleaned
    assert '<a href="https://example.com">link</a>' in cleaned
    assert "data:text/html" not in cleaned
    assert "<a>" not in cleaned
    assert "bad" in cleaned


def test_inline_markdown_renderer_for_worker_and_updater_summaries() -> None:
    summary = (
        "Wöchentliches NixOS Flake-Update (`check-nodes.sh` **grün**), "
        "siehe [PR #17](https://github.com/stefancyliax/homelab/pull/17)."
    )
    rendered = render_inline_markdown_to_matrix_html(summary)

    assert "<p>" not in rendered
    assert "<code>check-nodes.sh</code>" in rendered
    assert "<strong>grün</strong>" in rendered
    assert '<a href="https://github.com/stefancyliax/homelab/pull/17">PR #17</a>' in rendered


def test_bridge_format_matrix_reply_preserves_voice_blockquote_and_valid_html() -> None:
    bridge = _load_module("agy_matrix_bridge_test", MODULES_DIR / "agy-matrix-bridge" / "bridge.py")

    plain, html_out = bridge.format_matrix_reply(
        "**Erledigt:**\n- Gespeichert in `/home/kay/knowledgebase/50 Daily Notes/2026-12-24.md`",
        transcript="Notiere Milch <2L>",
        obsidian=_obsidian_cfg(),
    )

    assert plain.startswith('🎤 "Notiere Milch <2L>"\n\n')
    assert html_out.startswith("<blockquote>🎤 Notiere Milch &lt;2L&gt;</blockquote>\n")
    # Must NOT wrap block-level HTML in an outer <p>...</p>
    assert not html_out.startswith("<blockquote>🎤 Notiere Milch &lt;2L&gt;</blockquote><p><p>")
    assert "<strong>Erledigt:</strong>" in html_out
    assert "<ul>" in html_out
    assert "obsidian.home.stefancyliax.de/open" in html_out


def test_runner_uses_shared_markdown_renderer() -> None:
    runner = _load_module("homelab_log_review_runner_test", MODULES_DIR / "homelab-log-review" / "runner.py")
    assert runner.markdown_to_matrix_html is matrix_format.markdown_to_matrix_html

    report = (
        "### Critical / Action Needed\n"
        "- **`agent-node / executor`** (`NEW`, `[sig:abc123]`): OOM kill\n"
        "  - Next step: check `docker stats`\n"
    )
    html_out = runner.markdown_to_matrix_html(report)
    assert "<h3>Critical / Action Needed</h3>" in html_out
    assert "<strong><code>agent-node / executor</code></strong>" in html_out
    assert html_out.count("<ul>") == 2


def test_worker_and_updater_use_shared_markdown_renderer() -> None:
    worker = _load_module("agy_github_worker_test", MODULES_DIR / "agy-github-worker" / "worker.py")
    updater = _load_module("nixos_flake_updater_test", MODULES_DIR / "nixos-flake-updater" / "updater.py")
    assert worker.render_inline_markdown_to_matrix_html is matrix_format.render_inline_markdown_to_matrix_html
    assert updater.markdown_to_matrix_html is matrix_format.markdown_to_matrix_html
    assert updater.render_inline_markdown_to_matrix_html is matrix_format.render_inline_markdown_to_matrix_html

