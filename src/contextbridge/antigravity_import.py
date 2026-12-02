"""Register verified native history in a closed Antigravity Desktop profile."""
from __future__ import annotations

import csv
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from . import converter

_INDEX = "conversation_summaries.db"
_DESKTOP_VERSION = "2.37.0"
_ROLE_TYPES = {"user": 14, "assistant": 15}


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


def _trajectory(sid: str, messages: tuple[tuple[str, str], ...], stamp: bytes, workspace: str) -> bytes:
    # Desktop 2.37.0 uses gemini_coder.Trajectory, with separate Cortex step payloads.
    metadata = _bytes(2, stamp) + _bytes(6, sid)
    if workspace:
        metadata += _bytes(7, workspace)
    steps = bytearray()
    for role, text in messages:
        content = (_bytes(19, _bytes(1, text) + _bytes(2, text))
                   if role == "user" else _bytes(20, _bytes(1, text)))
        step = _int(1, _ROLE_TYPES[role]) + _int(4, 3) + _bytes(5, _bytes(1, stamp)) + content
        steps.extend(_bytes(2, step))
    return _bytes(1, sid) + _bytes(6, sid) + _int(4, 4) + _int(8, 1) + _bytes(7, metadata) + steps


def _seed(sdk: Path, stage: Path, sid: str, trajectory: bytes) -> Path:
    private = stage / "home"
    private.mkdir()
    try:
        result = subprocess.run(
            [str(sdk), "-I", str(Path(__file__).with_name("_antigravity_harness.py")), str(stage), sid],
            input=converter._zstd().compress(trajectory), capture_output=True, timeout=35,
            env={**os.environ, "HOME": str(private), "USERPROFILE": str(private)},
            cwd=stage, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as err:
        raise RuntimeError("The Antigravity SDK did not finish creating the local conversation.") from err
    if result.returncode:
        lines = result.stderr.decode("utf-8", errors="replace").strip().splitlines()
        raise RuntimeError(f"Antigravity SDK could not create the conversation. "
                           f"{lines[-1] if lines else ''}".rstrip())
    return stage / "store" / f"{sid}.db"


def _validate(path: Path, sid: str, messages: tuple[tuple[str, str], ...]) -> None:
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("SELECT cascade_id FROM trajectory_meta").fetchall() != [(sid,)]:
            raise RuntimeError("The SDK wrote an unexpected conversation ID.")
        rows = db.execute("SELECT step_type, status, step_payload FROM steps ORDER BY idx").fetchall()
        if len(rows) != len(messages):
            raise RuntimeError("The SDK did not persist every imported message.")
        for (kind, status, payload), (role, text) in zip(rows, messages, strict=True):
            if kind != _ROLE_TYPES[role] or status != 3 or text.encode("utf-8", errors="replace") not in (payload or b""):
                raise RuntimeError("A native step did not match the reviewed conversation.")


def import_conversation(home: Path, messages: tuple[tuple[str, str], ...],
                        title: str, cwd: str) -> tuple[str, Path]:
    problem = unavailable(home)
    if problem:
        raise RuntimeError(problem)
    if not any(role == "user" for role, _ in messages):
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
    workspace = Path(cwd).resolve().as_uri() if cwd and Path(cwd).is_dir() else ""
    preview = next(text for role, text in messages if role == "user")
    title = " ".join((title or preview).split())[:160]
    last_user = max(i for i, (role, _) in enumerate(messages) if role == "user")
    summary = (_bytes(1, title) + _int(2, len(messages)) + _bytes(3, stamp) + _bytes(4, sid)
               + _bytes(7, stamp) + _bytes(10, stamp) + _int(16, last_user)
               + _int(20, 1) + _int(22, 4) + _int(26, 1))
    if workspace:
        summary += _bytes(17, _bytes(7, workspace))
    dest = home / "conversations" / f"{sid}.db"
    index = home / _INDEX
    try:
        with tempfile.TemporaryDirectory(prefix=".contextbridge-", dir=dest.parent) as tmp:
            stage = Path(tmp)
            generated = _seed(sdk, stage, sid, _trajectory(sid, messages, stamp, workspace))
            pending = stage / "verified.db"
            # Publish a standalone snapshot, so the SDK database's WAL isn't needed.
            with closing(sqlite3.connect(generated.resolve().as_uri() + "?mode=ro", uri=True)) as source, \
                    closing(sqlite3.connect(pending)) as target:
                source.backup(target)
            _validate(pending, sid, messages)
            with closing(sqlite3.connect(index.resolve().as_uri() + "?mode=rw", uri=True, timeout=2)) as db:
                db.execute("BEGIN IMMEDIATE")
                _closed()
                linked = False
                try:
                    db.execute(
                        "INSERT INTO conversation_summaries (conversation_id,title,preview,step_count,"
                        "last_modified_time,workspace_uris,status,last_user_input_time,"
                        "last_user_input_step_index,app_data_dir,raw_summary) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (sid, title, preview[:240], len(messages), now.isoformat(),
                         json.dumps([workspace]) if workspace else "[]", "CASCADE_RUN_STATUS_IDLE",
                         now.isoformat(), last_user, "antigravity", summary),
                    )
                    os.link(pending, dest)
                    linked = True
                    db.commit()
                except BaseException:
                    db.rollback()
                    if linked:
                        dest.unlink(missing_ok=True)
                    raise
    except (sqlite3.Error, subprocess.SubprocessError) as err:
        raise RuntimeError(f"Could not register the Antigravity conversation: {err}") from err
    return sid, dest
