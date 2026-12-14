"""Check the standalone app and its actual offline SDK worker in a disposable profile."""
import os
import subprocess
import sys
import tempfile
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from contextbridge import antigravity_import as importer
from test_antigravity_import import INDEX_SQL

app = Path(sys.argv[1]).resolve()
with tempfile.TemporaryDirectory(prefix="ContextBridge test ") as folder:
    root = Path(folder).resolve()
    env = dict(os.environ, HOME=str(root), USERPROFILE=str(root), QT_QPA_PLATFORM="offscreen")
    for key in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "QT_PLUGIN_PATH"):
        env.pop(key, None)
    subprocess.run([str(app), "--codex-home", "codex", "--claude-home", "claude",
                    "--antigravity-home", "antigravity", "--app-home", "app",
                    "gui", "--smoke-test", "--screenshot", "window.png"],
                   env=env, cwd=root, check=True, timeout=45)
    if not (root / "app/lineage.db").is_file() or (root / "window.png").stat().st_size < 1000:
        raise RuntimeError("The installed app did not load the isolated profile")
    print("Packaged GUI started", flush=True)
    # A disposable Desktop profile and presence marker. The real packaged SDK
    # must create a database and the importer must publish it in the index.
    desktop = root / "Programs/antigravity/Antigravity.exe"
    desktop.parent.mkdir(parents=True)
    desktop.touch()
    home = root / "antigravity"
    (home / "conversations").mkdir(parents=True, exist_ok=True)
    index = home / "conversation_summaries.db"
    with closing(sqlite3.connect(index)) as db, db:
        db.execute(INDEX_SQL)
    history = (importer.Entry("user", "Sample question"), importer.Entry("assistant", "Sample answer"))
    with (patch.dict(os.environ, LOCALAPPDATA=str(root)),
          patch.object(sys, "frozen", True, create=True),
          patch.object(sys, "executable", str(app))):
        sid, path = importer.import_conversation(home, history, "Installer test", "")
    importer._validate(path, sid, list(importer._saved_steps(history, b"")))
    with closing(sqlite3.connect(index)) as db:
        rows = db.execute("SELECT conversation_id, step_count FROM conversation_summaries").fetchall()
        if rows != [(sid, 2)]:
            raise RuntimeError("Missing or incorrect conversation index entry")
    print("Bundled Antigravity worker created and registered verified offline history")
