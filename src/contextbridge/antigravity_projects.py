"""Match an Antigravity project by its local folder rather than by display name."""
from __future__ import annotations

import json
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

from . import converter
from .antigravity import _workspace


@dataclass(frozen=True)
class Project:
    id: str
    name: str
    uri: str = ""
    git_uri: str = ""
    branch: str = ""
    create: Path | None = None
    folder_uri: str = ""

    def json_bytes(self) -> bytes:
        if self.git_uri:
            git = {"folderUri": self.git_uri}
            if self.branch and self.branch != "HEAD":
                git["defaultBranch"] = self.branch
            resource = {"gitFolder": git}
        else:
            resource = {"folderUri": self.folder_uri}
        value = {
            "id": self.id,
            "name": self.name,
            "projectResources": {"resources": [resource]},
            "permissionGrants": {"v2Migrated": True},
            "settings": {},
            "isWorkspaceOnly": True,
        }
        return json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"


def _path(value: str) -> Path | None:
    if not value:
        return None
    try:
        path = Path(value)
        return path.resolve() if path.is_dir() else None
    except (OSError, ValueError):
        return None


def _resource_paths(data: dict):
    resources = (data.get("projectResources") or {}).get("resources", [])
    for resource in resources:
        uri = resource.get("folderUri") or (resource.get("gitFolder") or {}).get("folderUri")
        if isinstance(uri, str):
            path = _path(_workspace(uri))
            if path:
                yield path


def select(home: Path | None, cwd: str, git_root: str = "", branch: str = "",
           *, source_project: str = "") -> Project:
    directory = _path(cwd)
    repo = _path(git_root)
    uri = directory.as_uri() if directory else ""
    git_uri = repo.as_uri() if repo else ""
    if home is None:
        return Project("outside-of-project", "Conversations", uri, git_uri, branch)
    config = home.parent / "config" / "projects"
    matches = []
    if directory:
        for path in sorted(config.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(data.get("id"), str) or not data["id"] or data.get("archived"):
                    continue
                # Most specific local match wins when a repository contains multiple projects.
                for folder in _resource_paths(data):
                    if directory.is_relative_to(folder) or folder == repo:
                        matches.append((len(folder.parts), data))
            except (OSError, ValueError, AttributeError, TypeError):
                continue
    if matches:
        data = max(matches, key=lambda pair: pair[0])[1]
        return Project(data["id"], data.get("name") or data["id"], uri, git_uri, branch)
    folder = repo or _path(source_project)
    if (not repo and folder and
            (folder == Path.home().resolve()
             or folder.is_relative_to(Path(tempfile.gettempdir()).resolve())
             or converter.group_scratch(cwd) != cwd)):
        folder = None
    if folder and directory and directory.is_relative_to(folder):
        sid = str(uuid.uuid4())
        return Project(sid, folder.name, uri, git_uri, branch, config / f"{sid}.json", folder.as_uri())
    return Project("outside-of-project", "Conversations", uri, git_uri, branch)
