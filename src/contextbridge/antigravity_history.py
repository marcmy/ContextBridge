"""Normalize visible messages and historical tool activity for Desktop import."""
from __future__ import annotations

import json
from collections import defaultdict, deque
from dataclasses import dataclass, replace
from itertools import groupby

from . import antigravity, context_note, converter, scan
from .history_summary import is_legacy_codex_reasoning
from .text_cleanup import clean_user_text
from .models import Provider, Session

@dataclass(frozen=True)
class Entry:
    kind: str
    text: str
    tool_id: str = ""
    name: str = ""
    timestamp: str = ""
    error: bool = False


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _arguments(value) -> str:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            value = {"input": value}
    return _json(value if isinstance(value, dict) else {"input": value})


def _output(value) -> str:
    if isinstance(value, dict):
        return _json(value)
    return converter.text_of(value)


def _codex(source: Session):
    for _, record in context_note.codex_records(source):
        if not isinstance(record, dict) or record.get("type") != "response_item":
            continue
        msg = record.get("payload") or {}
        kind, role = msg.get("type"), msg.get("role")
        timestamp = record.get("timestamp", "")
        if kind == "message" and role in ("user", "assistant"):
            text = (context_note.codex_human(converter.text_of(msg.get("content"))) if role == "user"
                    else context_note._assistant_text(msg.get("content")))
            if text.strip():
                yield Entry(role, text, timestamp=timestamp)
        elif kind in ("function_call", "custom_tool_call"):
            name = "__".join(str(x) for x in (msg.get("namespace"), msg.get("name")) if x) or "tool"
            yield Entry("tool_call", _arguments(msg.get("arguments", msg.get("input", {}))),
                        msg.get("call_id") or msg.get("id") or "", name, timestamp)
        elif kind in ("function_call_output", "custom_tool_call_output"):
            yield Entry("tool_result", converter.unwrap_exec(_output(msg.get("output"))),
                        msg.get("call_id") or "", timestamp=timestamp)


def _claude(source: Session):
    for _, record in scan.iter_claude(source.path):
        if not isinstance(record, dict) or record.get("isSidechain"):
            continue
        role = record.get("type")
        msg = record.get("message") or {}
        content = msg.get("content")
        timestamp = record.get("timestamp", "")
        if role == "assistant" and not record.get("isMeta") and msg.get("model") != "<synthetic>":
            if isinstance(content, str):
                if content.strip() and not is_legacy_codex_reasoning(content):
                    yield Entry("assistant", content, timestamp=timestamp)
                continue
            blocks = (block for block in content or [] if isinstance(block, dict)
                      and block.get("type") in ("text", "tool_use"))
            for kind, group in groupby(blocks, key=lambda block: block["type"]):
                if kind == "text":
                    text = context_note._assistant_text(list(group))
                    if text.strip():
                        yield Entry("assistant", text, timestamp=timestamp)
                else:
                    for block in group:
                        yield Entry("tool_call", _arguments(block.get("input") or {}), block.get("id") or "",
                                    block.get("name") or "tool", timestamp)
        elif role == "user":
            if not isinstance(content, list):
                text = converter.human_text(record)
                if text:
                    yield Entry("user", text, timestamp=timestamp)
                continue
            # A Claude user record can interleave actual text and tool results.
            blocks = (block for block in content if isinstance(block, dict)
                      and block.get("type") in ("text", "tool_result"))
            for kind, group in groupby(blocks, key=lambda block: block["type"]):
                if kind == "tool_result":
                    for block in group:
                        yield Entry("tool_result", _output(block.get("content")), block.get("tool_use_id") or "",
                                    timestamp=timestamp, error=bool(block.get("is_error")))
                else:
                    text = converter.human_text({**record, "message": {**msg, "content": list(group)}})
                    if text:
                        yield Entry("user", text, timestamp=timestamp)


def from_desktop(source: Session) -> tuple[Entry, ...]:
    """One visible turn per entry. Tool logs and thinking never become chat text."""
    out = []
    for role, body, stamp in antigravity.visible_steps(source.path):
        if role == "user":
            body = clean_user_text(body)
        if body.strip():
            out.append(Entry(role, body, timestamp=stamp))
    return tuple(out)


def as_transcript(history: tuple[Entry, ...], cwd: str, version: str, title: str) -> tuple[str, list[str]]:
    """Use the same validated message chain for Claude Code and Codex's native importer."""
    conv = converter.Converter({}, "faithful", False, version, cwd)
    for entry in history:
        if entry.kind == "user":
            conv.emit_user(entry.text, entry.timestamp)
        elif entry.kind == "assistant":
            conv.emit_assistant([{"type": "text", "text": entry.text}], entry.timestamp)
        else:
            raise ValueError("Unexpected record in the Antigravity conversation.")
    errors = converter.validate(conv.out)
    if errors:
        raise ValueError(f"Invalid conversation structure: {errors[:3]}")
    lines = [_json(record) for record in conv.out]
    lines.append(_json({"type": "custom-title", "customTitle": title, "sessionId": conv.session_id}))
    return conv.session_id, lines


def read(source: Session) -> tuple[Entry, ...]:
    """Give calls local IDs and keep a complete call/result pair for model context."""
    out: list[Entry] = []
    pending: dict[str, deque[Entry]] = defaultdict(deque)
    calls = 0
    for step in (_codex(source) if source.provider is Provider.CODEX else _claude(source)):
        if step.kind == "user":
            text = clean_user_text(step.text)
            if not text:
                continue
            step = replace(step, text=text)
            for waiting in pending.values():
                for call in waiting:
                    out.append(Entry("tool_result", "No tool result was recorded before the next user turn.",
                                     call.tool_id, call.name, call.timestamp))
            pending.clear()
        if step.kind == "tool_call":
            calls += 1
            mapped = replace(step, tool_id=f"cb_history_{calls}")
            pending[step.tool_id].append(mapped)
            out.append(mapped)
        elif step.kind == "tool_result":
            queue = pending.get(step.tool_id)
            if queue:
                call = queue.popleft()
            else:
                calls += 1
                call = Entry("tool_call", "{}", f"cb_history_{calls}", "unmatched_tool_result", step.timestamp)
                out.append(call)
            out.append(replace(step, tool_id=call.tool_id, name=call.name))
        else:
            out.append(step)
    for waiting in pending.values():
        for call in waiting:
            out.append(Entry("tool_result", "No tool result was recorded in the source transcript.",
                             call.tool_id, call.name, call.timestamp))
    return tuple(out)


def preview(history: tuple[Entry, ...]) -> str:
    parts = []
    for step in history:
        heading = step.kind.replace("_", " ").title()
        text = step.text
        if step.name:
            heading += f" · {step.name}"
            if len(text) > 1500:
                text = text[:1500] + "\n[Full text will be imported.]"
        parts.append(f"{heading}\n{text}")
    return "\n\n".join(parts)
