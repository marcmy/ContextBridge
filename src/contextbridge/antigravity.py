"""Read Antigravity Desktop's local conversation index and visible transcript."""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

from . import scan
from .models import Provider, Session

log = logging.getLogger(__name__)
_SESSION_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
_USER_REQUEST = re.compile(r"<USER_REQUEST>(.*?)</USER_REQUEST>", re.S)
_TRANSCRIPT = Path(".system_generated", "logs", "transcript_full.jsonl")


def _metadata(home: Path) -> dict[str, dict]:
    db = home / "conversation_summaries.db"
    if not db.is_file():
        return {}
    rows = {}
    try:
        with closing(sqlite3.connect(db.absolute().as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
            conn.row_factory = sqlite3.Row
            for row in conn.execute("SELECT conversation_id, title, workspace_uris, last_modified_time, "
                                    "parent_conversation_id, nesting_depth, not_fully_idle "
                                    "FROM conversation_summaries"):
                rows[row["conversation_id"]] = dict(row)
            try:
                for sid, in conn.execute("SELECT conversation_id FROM conversations_fts "
                                         "WHERE chunk_index = -1 AND archived = 1"):
                    rows.setdefault(sid, {})["archived"] = True
            except sqlite3.Error:
                pass  # Builds without the search index still have conversation metadata.
    except sqlite3.Error as err:
        log.warning("Antigravity conversation index unavailable: %s", err)
    return rows


def _workspace(value: str) -> str:
    try:
        uris = json.loads(value)
    except ValueError:
        uris = value.splitlines()
    if isinstance(uris, str):
        uris = [uris]
    if not isinstance(uris, list):
        return ""
    for uri in uris:
        if not isinstance(uri, str) or not uri:
            continue
        uri = uri.strip()
        if not uri.lower().startswith("file:"):
            if Path(uri).is_absolute():
                return uri
            continue
        try:
            parsed = urlsplit(uri)
            host = f"//{parsed.netloc}" if parsed.netloc not in ("", "localhost") else ""
            path = parsed.path
            if sys.platform == "win32" and not host:
                # Antigravity project JSON encodes the colon in Windows drive roots.
                path = re.sub(r"^/([a-zA-Z])%3[aA](?=/|$)", r"/\1:", path)
            return url2pathname(host + path)
        except (OSError, ValueError):
            continue
    return ""


def discover(home: Path | None) -> list[Session]:
    if home is None or not home.is_dir():
        return []
    rows = _metadata(home)
    brain = home / "brain"
    try:
        for path in brain.glob(f"*/{_TRANSCRIPT.as_posix()}"):
            rows.setdefault(path.parents[2].name, {})
    except OSError as err:
        log.warning("Antigravity transcript directory unavailable: %s", err)
    sessions = []
    for sid, row in rows.items():
        if not isinstance(sid, str) or not _SESSION_ID.fullmatch(sid):
            continue
        path = brain / sid / _TRANSCRIPT
        try:
            stat = path.stat()
        except OSError:
            stat = None
        s = Session(
            Provider.ANTIGRAVITY, sid, title=row.get("title") or "Untitled Antigravity conversation",
            cwd=_workspace(row.get("workspace_uris") or ""), path=path if stat else None,
            updated_ms=scan.ms_of_iso(row.get("last_modified_time")) or
            (int(stat.st_mtime * 1000) if stat else 0), size_bytes=stat.st_size if stat else 0,
            source="Antigravity Desktop", archived=bool(row.get("archived")),
            internal=bool(row.get("parent_conversation_id") or row.get("nesting_depth")),
            active=bool(row.get("not_fully_idle")), active_reason="Antigravity reports active work",
        )
        if not stat:
            s.warnings.append("Antigravity has indexed this conversation but its text transcript is unavailable.")
        sessions.append(s)
    return sessions


def visible_steps(path: Path):
    """Read only public turns, preserving order even when timestamps are identical."""
    with path.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            try:
                step = json.loads(line)
            except ValueError:
                continue
            if not isinstance(step, dict) or not isinstance(body := step.get("content"), str):
                continue
            stamp = step.get("created_at")
            timestamp = stamp if isinstance(stamp, str) and scan.ms_of_iso(stamp) else ""
            kind = (step.get("type"), step.get("source"))
            if kind == ("USER_INPUT", "USER_EXPLICIT"):
                requests = _USER_REQUEST.findall(body)
                if not requests and "<USER_REQUEST>" in body:
                    continue  # Never pass on a partial wrapper with its private context.
                yield "user", "\n\n".join(requests) if requests else body, timestamp
            elif kind == ("PLANNER_RESPONSE", "MODEL"):
                yield "assistant", body, timestamp


def transcript(path: Path):
    for role, text, _stamp in visible_steps(path):
        yield role, text


def open_desktop() -> None:
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        app = Path(local) / "Programs" / "antigravity" / "Antigravity.exe" if local else None
        if app and app.is_file():
            subprocess.Popen([str(app)])
            return
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-a", "Antigravity"])
        return
    executable = shutil.which("antigravity")
    if executable:
        subprocess.Popen([executable])
        return
    raise OSError("Antigravity Desktop was not found. Open it from your app launcher.")
