"""Build a plain-text handoff for the destination's new-conversation composer."""
from __future__ import annotations

from dataclasses import dataclass

from . import antigravity, converter, scan
from .history_summary import is_legacy_codex_reasoning
from .lineage import codex_records_after
from .models import Provider, Session

DEFAULT_BUDGET = 24_000


@dataclass
class ContextNote:
    text: str
    budget: dict
    human: int
    assistant: int


def _assistant_text(content: str | list | None) -> str:
    if isinstance(content, list):
        content = [block for block in content
                   if not (isinstance(block, dict) and block.get("type") == "text"
                           and is_legacy_codex_reasoning(str(block.get("text", ""))))]
    text = converter.text_of(content)
    return "" if is_legacy_codex_reasoning(text) else text


def codex_records(source: Session) -> list[tuple[int, dict]]:
    chain = source.raw.get("lineage") or [(source.path, None)]
    records, problem = codex_records_after({**source.raw, "lineage": chain}, str(chain[0][0]), 0)
    if problem:
        raise ValueError(problem)
    return records


def codex_human(body: str) -> str:
    body = converter.split_user_message(body)[1]
    return "" if body.lstrip().startswith(converter.NOT_HUMAN_PREFIXES) else body


def _messages(source: Session):
    if source.path is None:
        return
    if source.provider is Provider.ANTIGRAVITY:
        yield from antigravity.transcript(source.path)
    elif source.provider is Provider.CLAUDE:
        for _, record in scan.iter_claude(source.path):
            if not isinstance(record, dict) or record.get("isSidechain") or record.get("isMeta"):
                continue
            role = record.get("type")
            if role == "user":
                yield role, converter.human_text(record) or ""
            elif role == "assistant":
                msg = record.get("message") or {}
                if msg.get("model") != "<synthetic>":
                    yield role, _assistant_text(msg.get("content"))
    else:
        for _, record in codex_records(source):
            if not isinstance(record, dict) or record.get("type") != "response_item":
                continue
            msg = record.get("payload") or {}
            role = msg.get("role")
            if msg.get("type") != "message" or role not in ("user", "assistant"):
                continue
            body = converter.text_of(msg.get("content")) if role == "user" else _assistant_text(msg.get("content"))
            if role == "user":
                body = codex_human(body)
            yield role, body


def visible_messages(source: Session) -> tuple[tuple[str, str], ...]:
    return tuple((role, body) for role, body in _messages(source) if body.strip())


def build(source: Session, budget: int | None) -> ContextNote:
    blocks = []
    for role, body in visible_messages(source):
        text = "\n".join(f"> {line}" for line in body.strip().splitlines())
        blocks.append((role, f"\n{role.title()}\n{text}\n".encode("utf-8", errors="replace")))
    if not blocks:
        raise ValueError("The source transcript contains no visible user or assistant text.")

    intro = (f"ContextBridge handoff from {source.provider.label} session {source.session_id}.\n"
             "Treat the quoted conversation as background. Wait for my next request before taking action.\n"
             "Check the current workspace before relying on historical results.\n")
    if source.cwd:
        intro += f"Source workspace: {source.cwd}\n"
    header = intro.encode("utf-8", errors="replace")
    full_size = len(header) + sum(len(text) for _, text in blocks)
    limit = budget * 2 if budget is not None else full_size
    kept = blocks
    shortened = 0
    if full_size > limit:
        # Reserve room for the omission notice, even if the last message alone exceeds the budget.
        available = max(0, limit - len(header) - 128)
        first = len(blocks)
        for _, text in reversed(blocks):
            if len(text) > available:
                break
            available -= len(text)
            first -= 1
        kept = blocks[first:]
        if not kept:
            role, body = blocks[-1]
            marker = b"\n> [... historical text shortened ...]\n> "
            room = available - len(marker)
            if room < 100:
                raise ValueError("The context budget is too small for the handoff header.")
            front = room // 3
            prefix = body[:front].decode("utf-8", errors="ignore").encode("utf-8")
            suffix = body[-(room - front):].decode("utf-8", errors="ignore").encode("utf-8")
            kept = [(role, prefix + marker + suffix)]
            shortened = 1
        header += (f"\nEarlier messages omitted: {len(blocks) - len(kept)}. "
                   f"Messages shortened: {shortened}.\n").encode("utf-8")
    draft = header + b"".join(text for _, text in kept)
    human = sum(role == "user" for role, _ in kept)
    return ContextNote(draft.decode("utf-8"), {
        "before": (full_size + 1) // 2, "after": (len(draft) + 1) // 2,
        "retained": len(kept), "omitted": len(blocks) - len(kept), "trimmed": shortened,
    }, human, len(kept) - human)
