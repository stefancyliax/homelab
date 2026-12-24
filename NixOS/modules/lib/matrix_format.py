"""Shared Markdown -> Matrix HTML (`org.matrix.custom.html`) renderer for @agy senders.

Provides CommonMark + GFM (tables, strikethrough) rendering via `markdown-it-py`,
strict Matrix-spec HTML sanitization via `nh3`, explicit `http(s)://` bare-URL
auto-linking (without fuzzy TLD matching on `.md` filenames), and fence-/code-span-aware
Obsidian vault path link rewriting.
"""

from __future__ import annotations

import dataclasses
import html
import re
import urllib.parse
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath

import nh3
from markdown_it import MarkdownIt

MATRIX_ALLOWED_TAGS: frozenset[str] = frozenset(
    {
        "p",
        "br",
        "strong",
        "b",
        "em",
        "i",
        "u",
        "del",
        "s",
        "sup",
        "sub",
        "code",
        "pre",
        "ul",
        "ol",
        "li",
        "blockquote",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "hr",
        "a",
        "table",
        "thead",
        "tbody",
        "tr",
        "th",
        "td",
        "caption",
        "details",
        "summary",
    }
)

MATRIX_ALLOWED_ATTRIBUTES: dict[str, set[str]] = {
    "a": {"href"},
    "ol": {"start"},
    "code": {"class"},
}

MATRIX_ALLOWED_URL_SCHEMES: set[str] = {"https", "http", "mailto"}

_CODE_LANG_CLASS_RE = re.compile(r"^language-[A-Za-z0-9_.+-]+$")
_BARE_URL_RE = re.compile(r"https?://[^\s<>\"']+")
_FENCE_OPEN_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})")
_MD_LABEL_ESCAPE_RE = re.compile(r"([\\`*_\[\]<>~|])")
_HREFLESS_ANCHOR_RE = re.compile(r"<a>(.*?)</a>", re.DOTALL)

KNOWN_VAULT_EXT_RE = re.compile(
    r"^([^\n`<>\"'|]+?\.(?:md|canvas|base|jpe?g|png|webp|gif|svg|pdf|txt|csv|json|mp3|m4a|ogg|wav|mp4|mov|py))"
    r"(?=$|[\s,;:)\]>\"'!?|*]|(?:\.(?:\s|$)))",
    re.IGNORECASE,
)

_MD_PARSER = MarkdownIt(
    "commonmark",
    {
        "html": False,
        "breaks": True,
        "linkify": False,
    },
).enable(["table", "strikethrough"])


@dataclasses.dataclass(frozen=True)
class ObsidianLinkConfig:
    opener_url: str
    vault_name: str
    vault_dir: Path


def build_obsidian_url(rel_path: str, obsidian: ObsidianLinkConfig) -> str:
    vault_q = urllib.parse.quote(obsidian.vault_name, safe="")
    file_q = urllib.parse.quote(rel_path, safe="")
    return f"{obsidian.opener_url}?vault={vault_q}&file={file_q}"


def _escape_md_label(label: str) -> str:
    return _MD_LABEL_ESCAPE_RE.sub(r"\\\1", label)


def _validate_vault_relpath(raw_rel: str, *, unquote: bool = False) -> str | None:
    rel = urllib.parse.unquote(raw_rel) if unquote else raw_rel
    rel = rel.strip()
    if not rel or rel.startswith("/") or rel.endswith("/") or "\n" in rel or "\r" in rel:
        return None
    parts = PurePosixPath(rel).parts
    if not parts or any(part in ("..", "") for part in parts):
        return None
    return rel


def _extract_bare_vault_relpath(
    segment: str, vault_dir: Path, *, unquote: bool = False
) -> tuple[str, int] | None:
    """Extract (rel_path, consumed_len) from text immediately following the vault prefix.

    Checks existing files under `vault_dir` first so filenames with spaces, umlauts,
    or parentheses match cleanly even when followed by prose on the same line.
    Falls back to matching known Obsidian file extensions when `vault_dir` is absent.
    """
    if vault_dir.is_dir():
        vault_root = vault_dir.resolve()
        boundaries: list[int] = [len(segment)]
        for idx, ch in enumerate(segment):
            if ch in " \t,;)]}>\"'|*":
                boundaries.append(idx)
            elif ch in ".:" and (
                idx + 1 == len(segment) or segment[idx + 1] in " \t,;)]}>\"'|*"
            ):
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


def _rewrite_line_obsidian_links(line: str, obsidian: ObsidianLinkConfig) -> tuple[str, str]:
    """Rewrite vault paths in a single non-fenced Markdown line.

    Returns `(plain_line, markdown_line)` where:
    - Backticked spans whose *entire* content is a vault file path become Obsidian links.
    - Backticked spans containing commands or non-file vault directories stay untouched.
    - Markdown links `[label](vault_path)` preserve their label and rewrite the target URL.
    - Bare vault paths become Obsidian links while preserving surrounding Markdown syntax.
    """
    vault_prefix = str(obsidian.vault_dir).rstrip("/") + "/"
    if vault_prefix not in line:
        return line, line

    md_link_re = re.compile(
        r"\[(?P<md_label>[^\]\n]+)\]\("
        r"(?:"
        r"<(?P<md_angle_file>file://)?" + re.escape(vault_prefix) + r"(?P<md_angle_rel>[^>\n]+)>"
        r"|"
        r"(?P<md_file>file://)?" + re.escape(vault_prefix) + r"(?P<md_rel>(?:[^()\n]+|\([^()\n]*\))+)"
        r")\)"
    )
    bare_re = re.compile(r"(?<![A-Za-z0-9/])(?P<bare_file>file://)?" + re.escape(vault_prefix))
    vault_exact_re = re.compile(r"^(?P<file>file://)?" + re.escape(vault_prefix) + r"(?P<rel>.+)$")

    plain_parts: list[str] = []
    md_parts: list[str] = []
    pos = 0
    line_len = len(line)

    while pos < line_len:
        ch = line[pos]

        # 1. Inline code span (`...` or ``...``)
        if ch == "`":
            tick_end = pos
            while tick_end < line_len and line[tick_end] == "`":
                tick_end += 1
            ticks = line[pos:tick_end]
            close_idx = line.find(ticks, tick_end)
            # Ensure closing delimiter is exact tick run length
            while close_idx != -1:
                after = close_idx + len(ticks)
                before_ok = close_idx == tick_end or line[close_idx - 1] != "`"
                after_ok = after == line_len or line[after] != "`"
                if before_ok and after_ok:
                    break
                close_idx = line.find(ticks, close_idx + 1)

            if close_idx != -1:
                inner = line[tick_end:close_idx]
                raw_span = line[pos : close_idx + len(ticks)]
                exact_match = vault_exact_re.match(inner.strip())
                if exact_match is not None:
                    rel = _validate_vault_relpath(
                        exact_match.group("rel"), unquote=bool(exact_match.group("file"))
                    )
                    if rel is not None:
                        url = build_obsidian_url(rel, obsidian)
                        plain_parts.append(f"{rel} ({url})")
                        md_parts.append(f"[{_escape_md_label(rel)}]({url})")
                        pos = close_idx + len(ticks)
                        continue
                plain_parts.append(raw_span)
                md_parts.append(raw_span)
                pos = close_idx + len(ticks)
                continue

            plain_parts.append(ticks)
            md_parts.append(ticks)
            pos = tick_end
            continue

        # 2. Markdown link targeting the vault: [label](/home/kay/knowledgebase/...)
        if ch == "[":
            md_match = md_link_re.match(line, pos)
            if md_match is not None:
                label = md_match.group("md_label").strip()
                if md_match.group("md_angle_rel") is not None:
                    raw_rel = md_match.group("md_angle_rel")
                    unquote = bool(md_match.group("md_angle_file"))
                else:
                    raw_rel = md_match.group("md_rel")
                    unquote = bool(md_match.group("md_file"))
                rel = _validate_vault_relpath(raw_rel, unquote=unquote)
                if rel is not None:
                    url = build_obsidian_url(rel, obsidian)
                    display_plain = label or rel
                    display_md = label or _escape_md_label(rel)
                    plain_parts.append(f"{display_plain} ({url})")
                    md_parts.append(f"[{display_md}]({url})")
                else:
                    raw = md_match.group(0)
                    plain_parts.append(raw)
                    md_parts.append(raw)
                pos = md_match.end()
                continue

        # 3. Bare vault path: (file://)?/home/kay/knowledgebase/...
        bare_match = bare_re.match(line, pos)
        if bare_match is not None:
            next_bare = bare_re.search(line, bare_match.end())
            segment_end = next_bare.start() if next_bare else line_len
            segment = line[bare_match.end() : segment_end]
            extracted = _extract_bare_vault_relpath(
                segment, obsidian.vault_dir, unquote=bool(bare_match.group("bare_file"))
            )
            if extracted is not None:
                rel, consumed = extracted
                url = build_obsidian_url(rel, obsidian)
                plain_parts.append(f"{rel} ({url})")
                md_parts.append(f"[{_escape_md_label(rel)}]({url})")
                pos = bare_match.end() + consumed
            else:
                raw = bare_match.group(0)
                plain_parts.append(raw)
                md_parts.append(raw)
                pos = bare_match.end()
            continue

        # 4. Copy plain character chunk up to next interesting token
        next_candidates = [
            idx
            for idx in (
                line.find("`", pos + 1),
                line.find("[", pos + 1),
                line.find("file://", pos + 1),
                line.find(vault_prefix, pos + 1),
            )
            if idx != -1
        ]
        next_pos = min(next_candidates) if next_candidates else line_len
        chunk = line[pos:next_pos]
        plain_parts.append(chunk)
        md_parts.append(chunk)
        pos = next_pos

    return "".join(plain_parts), "".join(md_parts)


def rewrite_obsidian_links(
    text: str, obsidian: ObsidianLinkConfig | None
) -> tuple[str, str]:
    """Rewrite Obsidian vault paths outside fenced code blocks.

    Returns `(plain_text, markdown_text)`.
    """
    if obsidian is None:
        return text, text

    plain_lines: list[str] = []
    md_lines: list[str] = []
    fence_char: str | None = None
    fence_len = 0

    for line in text.split("\n"):
        if fence_char is not None:
            plain_lines.append(line)
            md_lines.append(line)
            stripped = line.lstrip(" ")
            indent = len(line) - len(stripped)
            if indent <= 3 and stripped.startswith(fence_char * fence_len):
                rest = stripped.lstrip(fence_char)
                if not rest.strip():
                    fence_char = None
                    fence_len = 0
            continue

        fence_match = _FENCE_OPEN_RE.match(line)
        if fence_match is not None:
            marker = fence_match.group(1)
            info = line[fence_match.end() :]
            # CommonMark: backtick info strings cannot contain backticks
            if marker[0] == "~" or "`" not in info:
                fence_char = marker[0]
                fence_len = len(marker)
                plain_lines.append(line)
                md_lines.append(line)
                continue

        plain_line, md_line = _rewrite_line_obsidian_links(line, obsidian)
        plain_lines.append(plain_line)
        md_lines.append(md_line)

    return "\n".join(plain_lines), "\n".join(md_lines)


def _trim_url_trailing_punct(url: str) -> tuple[str, str]:
    """Trim sentence-ending punctuation from a bare URL while preserving balanced parens."""
    trailing = ""
    while url:
        last = url[-1]
        if last in ".,;:!?":
            trailing = last + trailing
            url = url[:-1]
        elif last == ")" and url.count(")") > url.count("("):
            trailing = last + trailing
            url = url[:-1]
        elif last == "]" and url.count("]") > url.count("["):
            trailing = last + trailing
            url = url[:-1]
        else:
            break
    return url, trailing


def _linkify_plain_text_urls(text: str) -> str:
    """Escape HTML text and wrap explicit `http(s)://` URLs in `<a>` tags."""
    out: list[str] = []
    pos = 0
    for match in _BARE_URL_RE.finditer(text):
        if match.start() > pos:
            out.append(html.escape(text[pos : match.start()]))
        raw_url = match.group(0)
        url, trailing = _trim_url_trailing_punct(raw_url)
        if url:
            out.append(f'<a href="{html.escape(url, quote=True)}">{html.escape(url)}</a>')
        if trailing:
            out.append(html.escape(trailing))
        pos = match.end()
    if pos < len(text):
        out.append(html.escape(text[pos:]))
    return "".join(out)


class _BareUrlLinkifier(HTMLParser):
    """Auto-link explicit `http(s)://` URLs in HTML text nodes outside `<a>`/`<code>`/`<pre>`."""

    _SKIP_TAGS = frozenset({"a", "code", "pre"})
    _VOID_TAGS = frozenset({"br", "hr"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def _format_attrs(self, attrs: list[tuple[str, str | None]]) -> str:
        if not attrs:
            return ""
        rendered: list[str] = []
        for name, val in attrs:
            if val is None:
                rendered.append(name)
            else:
                rendered.append(f'{name}="{html.escape(val, quote=True)}"')
        return " " + " ".join(rendered)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
        self.parts.append(f"<{tag}{self._format_attrs(attrs)}>")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.parts.append(f"<{tag}{self._format_attrs(attrs)}>")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._VOID_TAGS:
            return
        if tag in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        self.parts.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0 or ("http://" not in data and "https://" not in data):
            self.parts.append(html.escape(data))
        else:
            self.parts.append(_linkify_plain_text_urls(data))


def _linkify_html_urls(rendered_html: str) -> str:
    if "http://" not in rendered_html and "https://" not in rendered_html:
        return rendered_html
    parser = _BareUrlLinkifier()
    parser.feed(rendered_html)
    parser.close()
    return "".join(parser.parts)


def _matrix_attribute_filter(tag: str, attribute: str, value: str) -> str | None:
    if tag == "code" and attribute == "class":
        return value if _CODE_LANG_CLASS_RE.match(value) else None
    if tag == "ol" and attribute == "start":
        return value if value.isdigit() else None
    return value


def sanitize_matrix_html(raw_html: str) -> str:
    """Restrict HTML strictly to the Matrix `org.matrix.custom.html` allowlist."""
    cleaned = nh3.clean(
        raw_html,
        tags=MATRIX_ALLOWED_TAGS,
        attributes=MATRIX_ALLOWED_ATTRIBUTES,
        url_schemes=MATRIX_ALLOWED_URL_SCHEMES,
        attribute_filter=_matrix_attribute_filter,
        link_rel=None,
        strip_comments=True,
    )
    # Unwrap `<a>` tags whose disallowed `href` (e.g. `file://` or `javascript:`) was stripped
    cleaned = _HREFLESS_ANCHOR_RE.sub(r"\1", cleaned)
    return cleaned.strip()


def markdown_to_matrix_html(text: str) -> str:
    """Convert Markdown text into sanitized Matrix `org.matrix.custom.html` block HTML."""
    rendered = _MD_PARSER.render(text)
    linked = _linkify_html_urls(rendered)
    cleaned = sanitize_matrix_html(linked)
    return cleaned or f"<p>{html.escape(text)}</p>"


def render_inline_markdown_to_matrix_html(text: str) -> str:
    """Convert single-line inline Markdown (code, bold, italics, links) into Matrix-safe HTML."""
    rendered = _MD_PARSER.renderInline(text)
    linked = _linkify_html_urls(rendered)
    return sanitize_matrix_html(linked)


def render_markdown_to_matrix(
    text: str, obsidian: ObsidianLinkConfig | None = None
) -> tuple[str, str]:
    """Render Markdown text (with optional Obsidian link rewriting) into `(plain_body, html_body)`."""
    plain_text, md_for_html = rewrite_obsidian_links(text, obsidian)
    html_body = markdown_to_matrix_html(md_for_html)
    return plain_text, html_body
