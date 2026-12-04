"""Undo a chat client's rich-text transport, and pick a title worth showing.

Shared by every destination that receives human turns: Antigravity's native history and
the cleaned transcript Codex's importer reads. Code spans, fenced and indented code, and
paths keep their literal text.
"""
from __future__ import annotations

import re

from . import converter

_PASTE_TAG = re.compile(
    r'</?pasted_content(?:[ \t]+id=(?:"[\w-]+"|\'[\w-]+\'))?[ \t]*>', re.I)
_SPACE_ENTITY = re.compile(r"&#(?:x0*(?:20|a0)|0*(?:32|160));|&nbsp;", re.I)
_CODE_SPAN = re.compile(r"(?<![\\`])(`+)(?!`).+?(?<!`)\1(?!`)|\\`.+?\\`")
_FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})")
_ESCAPED_FORMAT = re.compile(r"(?<![\\\w])(\\\*\\\*|\\_\\_|\\~\\~)([^\r\n]+?)\1(?!\w)")


def clean_user_text(text: str) -> str:
    """Undo the chat client's rich-text transport around prose, preserving code."""
    lines = []
    fence = ""
    for line in text.splitlines(keepends=True):
        # Removing paste delimiters can expose an opening or closing code fence.
        unfenced = _PASTE_TAG.sub("", line) if not fence else line
        match = _FENCE.match(unfenced)
        if fence or match:
            if match and not fence:
                fence = match.group(1)
            elif match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence):
                fence = ""
                unfenced = _PASTE_TAG.sub("", unfenced)
            lines.append(unfenced)
            continue
        if line.startswith(("    ", "\t")):
            lines.append(line)
            continue
        parts = []
        start = 0
        for span in _CODE_SPAN.finditer(line):
            code = span[0] if span[1] else "`" + span[0][2:-2] + "`"
            parts.extend((_normalize_prose(line[start:span.start()]), code))
            start = span.end()
        parts.append(_normalize_prose(line[start:]))
        lines.append("".join(parts))
    return "".join(lines).strip()


def _normalize_prose(text: str) -> str:
    text = _PASTE_TAG.sub("", text)
    text = _SPACE_ENTITY.sub(" ", text)

    def unescape(match: re.Match) -> str:
        delimiter, body = match.groups()
        marker = delimiter.replace("\\", "")
        if body.startswith(" ") or body.endswith(" "):
            return match[0]
        return marker + body + marker

    return _ESCAPED_FORMAT.sub(unescape, text)


def human_prompt(raw: str) -> str:
    """What a person typed in a user turn: background removed, transport undone."""
    return clean_user_text(converter.split_user_message(raw or "")[1])


def conversation_title(title: str, user_text: str) -> str:
    """The source's own title unless it is generated boilerplate, else the first prompt."""
    title = clean_user_text(title or "").strip()
    if (not title or converter.NOISE_RE.match(title.lstrip("# ")) or title.startswith("(untitled")
            or title.startswith("[ContextBridge handoff]")):
        title = converter.clean_title(user_text) or (user_text.splitlines() or [""])[0]
    title = converter.MD_LINK_RE.sub(r"\1", title)
    title = re.sub(r"(\*\*|__|~~|`)(?=\S)(.+?)(?<=\S)\1", r"\2", title)
    return " ".join(title.split())[:160]
