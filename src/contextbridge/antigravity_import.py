"""Register verified native history in a closed Antigravity Desktop profile."""
from __future__ import annotations

import csv
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from contextlib import closing
from datetime import datetime, timezone
from itertools import groupby
from pathlib import Path

from . import antigravity_projects, converter, scan
from .antigravity_history import Entry, clean_user_text

_INDEX = "conversation_summaries.db"
_DESKTOP_VERSION = "2.37.0"
_USER = 14
_MODEL = 15
_GENERIC = 132


def _programs() -> tuple[Path, Path]:
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return (local / "Programs" / "antigravity" / "Antigravity.exe",
            local / "AntigravitySDK" / ".venv" / "Scripts" / "python.exe")


def unavailable(home: Path | None) -> str:
    if sys.platform != "win32":
        return "Native Antigravity import is available on Windows."
    desktop, sdk = _programs()
    if not desktop.is_file():
        return "Install Antigravity Desktop before importing."
    if not sdk.is_file():
        return "Install Antigravity SDK 0.1.24 in %LOCALAPPDATA%\\AntigravitySDK\\.venv."
    if home is None or not (home / _INDEX).is_file() or not (home / "conversations").is_dir():
        return "Open Antigravity Desktop once to initialize its local conversation store."
    return ""


def _closed() -> None:
    output = subprocess.check_output(
        ["tasklist.exe", "/fi", "IMAGENAME eq Antigravity.exe", "/fo", "csv", "/nh"],
        text=True, errors="replace", timeout=10, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if any(row and row[0].casefold() == "antigravity.exe" for row in csv.reader(output.splitlines())):
        raise RuntimeError("Close all Antigravity Desktop windows and quit it before importing.")


def _check_version(desktop: Path) -> None:
    version = subprocess.check_output(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
         "(Get-Item -LiteralPath $env:CONTEXTBRIDGE_DESKTOP_EXE).VersionInfo.FileVersion"],
        env={**os.environ, "CONTEXTBRIDGE_DESKTOP_EXE": str(desktop)},
        text=True, errors="replace", timeout=10, creationflags=subprocess.CREATE_NO_WINDOW,
    ).strip()
    if version != _DESKTOP_VERSION:
        raise RuntimeError(f"Native import was verified on Antigravity Desktop {_DESKTOP_VERSION}. "
                           f"This installation reports {version or 'an unknown version'}.")


def _varint(value: int) -> bytes:
    out = bytearray()
    while value > 127:
        out.append((value & 127) | 128)
        value >>= 7
    out.append(value)
    return bytes(out)


def _int(field: int, value: int) -> bytes:
    return _varint(field << 3) + _varint(value)


def _bytes(field: int, value: bytes | str) -> bytes:
    if isinstance(value, str):
        value = value.encode("utf-8", errors="replace")
    return _varint((field << 3) | 2) + _varint(len(value)) + value


def _chat_tool_call(entry: Entry) -> bytes:
    # Keep foreign tool names valid in the destination's model-facing history.
    name = re.sub(r"[^a-zA-Z0-9_]", "_", entry.name)
    if not name or name[0].isdigit():
        name = "tool_" + name
    return _bytes(1, entry.tool_id) + _bytes(2, name[:64]) + _bytes(3, entry.text)


def _saved_steps(history: tuple[Entry, ...], stamp: bytes):
    """Encode completed Cortex steps with the same render fields as local steps."""
    calls: dict[str, Entry] = {}
    for kind, group in groupby(history, key=lambda entry: entry.kind):
        if kind == "tool_call":
            entries = tuple(group)
            calls.update((entry.tool_id, entry) for entry in entries)
            content = _bytes(6, "msg_" + uuid.uuid4().hex)
            content += b"".join(_bytes(7, _chat_tool_call(entry)) for entry in entries)
            yield (_MODEL, _step(_MODEL, stamp, 2, 20, content),
                   tuple(entry.tool_id.encode() for entry in entries))
            continue
        for entry in group:
            when = scan.ms_of_iso(entry.timestamp)
            original_stamp = (_int(1, when // 1000) + _int(2, (when % 1000) * 1_000_000)) if when > 0 else stamp
            text = entry.text.encode("utf-8", errors="replace")
            if kind == "user":
                # Desktop renders the TextOrScopeItem; user_response preserves the model input.
                content = _bytes(2, text) + _bytes(3, _bytes(1, text))
                yield _USER, _step(_USER, original_stamp, 4, 19, content), (text,)
            elif kind == "assistant":
                content = _bytes(1, text) + _bytes(8, text) + _bytes(6, "msg_" + uuid.uuid4().hex)
                yield _MODEL, _step(_MODEL, original_stamp, 2, 20, content), (text,)
            else:
                call = calls.pop(entry.tool_id)
                title = f"Historical tool: {call.name}" + (" (failed)" if entry.error else "")
                arguments = "\n".join(f"    {line}" for line in call.text.splitlines())
                output = "\n".join(f"    {line}" for line in entry.text.splitlines())
                render = _bytes(1, title) + _bytes(2, f"Arguments\n\n{arguments}\n\nResult\n\n{output}")
                content = _bytes(2, _bytes(1, text) + _bytes(3, render))
                yield (_GENERIC, _step(_GENERIC, original_stamp, 2, 140, content, _chat_tool_call(call)),
                       (entry.tool_id.encode(), text))


def _step(kind: int, stamp: bytes, source: int, field: int, content: bytes, tool: bytes = b"") -> bytes:
    metadata = _bytes(1, stamp) + _int(3, source)
    if tool:
        metadata += _bytes(4, tool)
    return _int(1, kind) + _int(4, 3) + _bytes(5, metadata) + _bytes(field, content)


def _workspace_metadata(project: antigravity_projects.Project) -> bytes:
    return (_bytes(1, project.uri) + _bytes(2, project.git_uri) + _bytes(4, project.branch)
            if project.uri else b"")


def _trajectory_metadata(sid: str, stamp: bytes, project: antigravity_projects.Project) -> bytes:
    metadata = _bytes(2, stamp) + _bytes(6, sid) + _bytes(18, project.id)
    if project.uri:
        metadata += _bytes(1, _workspace_metadata(project)) + _bytes(7, project.uri)
    return metadata


def _trajectory(sid: str, steps: list[tuple[int, bytes, tuple[bytes, ...]]], metadata: bytes) -> bytes:
    encoded = b"".join(_bytes(2, payload) for _, payload, _ in steps)
    return _bytes(1, sid) + _bytes(6, sid) + _int(4, 4) + _int(8, 1) + _bytes(7, metadata) + encoded


def _assign_project(db: sqlite3.Connection, project_id: str) -> None:
    # The SDK reconstructs metadata during seeding and discards the incoming project ID.
    # Desktop rebuilds its index from this row on startup. Proto singular fields use
    # the last value, so writing the ID preserves all other SDK-generated metadata.
    row = db.execute("SELECT data FROM trajectory_metadata_blob WHERE id='main'").fetchone()
    if not row or not isinstance(row[0], bytes):
        raise RuntimeError("The SDK did not persist native conversation metadata.")
    with db:
        db.execute("UPDATE trajectory_metadata_blob SET data=? WHERE id='main'",
                   (row[0] + _bytes(18, project_id),))


def _seed(sdk: Path, stage: Path, sid: str, trajectory: bytes, workspace: str) -> Path:
    private = stage / "home"
    private.mkdir()
    try:
        result = subprocess.run(
            [str(sdk), "-I", str(Path(__file__).with_name("_antigravity_harness.py")), str(stage), sid, workspace],
            input=converter._zstd().compress(trajectory), capture_output=True, timeout=35,
            env={**os.environ, "HOME": str(private), "USERPROFILE": str(private)},
            cwd=workspace or stage, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as err:
        raise RuntimeError("The Antigravity SDK did not finish creating the local conversation.") from err
    if result.returncode:
        lines = result.stderr.decode("utf-8", errors="replace").strip().splitlines()
        raise RuntimeError(f"Antigravity SDK could not create the conversation. "
                           f"{lines[-1] if lines else ''}".rstrip())
    return stage / "store" / f"{sid}.db"


def _validate(path: Path, sid: str, steps: list[tuple[int, bytes, tuple[bytes, ...]]]) -> None:
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("SELECT cascade_id FROM trajectory_meta").fetchall() != [(sid,)]:
            raise RuntimeError("The SDK wrote an unexpected conversation ID.")
        rows = db.execute("SELECT step_type, status, step_payload FROM steps ORDER BY idx").fetchall()
        if len(rows) != len(steps):
            raise RuntimeError("The SDK did not persist every imported step.")
        for (kind, status, payload), (expected, _, fragments) in zip(rows, steps, strict=True):
            if kind != expected or status != 3 or any(value not in (payload or b"") for value in fragments):
                raise RuntimeError("A native step did not match the reviewed conversation.")


def conversation_title(title: str, user_text: str) -> str:
    title = clean_user_text(title).strip()
    if not title or converter.NOISE_RE.match(title.lstrip("# ")) or title.startswith("(untitled"):
        title = converter.clean_title(user_text) or user_text.splitlines()[0]
    title = converter.MD_LINK_RE.sub(r"\1", title)
    title = re.sub(r"(\*\*|__|~~|`)(?=\S)(.+?)(?<=\S)\1", r"\2", title)
    return " ".join(title.split())[:160]


def import_conversation(home: Path, history: tuple[Entry, ...],
                        title: str, cwd: str, *, git_root: str = "", branch: str = "",
                        source_project: str = "") -> tuple[str, Path]:
    problem = unavailable(home)
    if problem:
        raise RuntimeError(problem)
    if not any(entry.kind == "user" for entry in history):
        raise RuntimeError("A native conversation needs at least one visible user message.")
    try:
        _closed()
        desktop, sdk = _programs()
        _check_version(desktop)
    except subprocess.SubprocessError as err:
        raise RuntimeError("Could not verify that the supported Antigravity Desktop is closed.") from err
    sid = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    stamp = _int(1, int(now.timestamp())) + _int(2, now.microsecond * 1000)
    directory = Path(cwd).resolve() if cwd and Path(cwd).is_dir() else None
    steps = list(_saved_steps(history, stamp))
    preview = next(entry.text for entry in history if entry.kind == "user")
    title = conversation_title(title, preview)
    last_user = max(i for i, (kind, _, _) in enumerate(steps) if kind == _USER)
    dest = home / "conversations" / f"{sid}.db"
    annotations = home / "annotations" / f"{sid}.pbtxt"
    index = home / _INDEX
    try:
        with (tempfile.TemporaryDirectory(prefix=".contextbridge-", dir=dest.parent) as tmp,
              closing(sqlite3.connect(index.resolve().as_uri() + "?mode=rw", uri=True, timeout=2)) as db):
            stage = Path(tmp)
            db.execute("BEGIN IMMEDIATE")
            project = antigravity_projects.select(home, cwd, git_root, branch, source_project=source_project)
            metadata = _trajectory_metadata(sid, stamp, project)
            summary = (_bytes(1, title) + _int(2, len(steps)) + _bytes(3, stamp) + _bytes(4, sid)
                       + _bytes(7, stamp) + _bytes(10, stamp) + _bytes(15, _bytes(1, title))
                       + _int(16, last_user) + _bytes(17, metadata)
                       + _int(20, 1) + _int(22, 4) + _int(26, 1))
            if project.uri:
                summary += _bytes(9, _workspace_metadata(project))
            generated = _seed(sdk, stage, sid, _trajectory(sid, steps, metadata),
                              str(directory) if directory else "")
            pending = stage / "verified.db"
            # Publish a standalone snapshot, so the SDK database's WAL isn't needed.
            with closing(sqlite3.connect(generated.resolve().as_uri() + "?mode=ro", uri=True)) as source, \
                    closing(sqlite3.connect(pending)) as target:
                source.backup(target)
                _assign_project(target, project.id)
            _validate(pending, sid, steps)
            title_file = stage / "title.pbtxt"
            title_file.write_text("title:" + json.dumps(title, ensure_ascii=False) + "\n", encoding="utf-8")
            publish = [(pending, dest), (title_file, annotations)]
            if project.create:
                project_file = stage / "project.json"
                project_file.write_bytes(project.json_bytes())
                publish.append((project_file, project.create))
            _closed()
            linked = []
            try:
                db.execute(
                    "INSERT INTO conversation_summaries (conversation_id,title,preview,step_count,"
                    "last_modified_time,workspace_uris,status,last_user_input_time,"
                    "last_user_input_step_index,app_data_dir,project_id,raw_summary) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (sid, title, preview[:240], len(steps), now.isoformat(),
                     json.dumps([project.uri]) if project.uri else "[]", "CASCADE_RUN_STATUS_IDLE",
                     now.isoformat(), last_user, "antigravity", project.id, summary),
                )
                for private, public in publish:
                    public.parent.mkdir(parents=True, exist_ok=True)
                    os.link(private, public)
                    linked.append(public)
                db.commit()
            except BaseException:
                db.rollback()
                for path in reversed(linked):
                    path.unlink(missing_ok=True)
                raise
    except (sqlite3.Error, subprocess.SubprocessError) as err:
        raise RuntimeError(f"Could not register the Antigravity conversation: {err}") from err
    return sid, dest
