"""Check the standalone app and its actual offline SDK worker in a disposable profile."""
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from contextbridge import antigravity_import as importer, antigravity_projects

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
    with patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", str(app)):
        _, worker = importer._programs()
    sid = str(uuid.uuid4())
    history = (importer.Entry("user", "Sample question"), importer.Entry("assistant", "Sample answer"))
    stamp = importer._int(1, 1767225600)
    steps = list(importer._saved_steps(history, stamp))
    project = antigravity_projects.Project("outside-of-project", "")
    metadata = importer._trajectory_metadata(sid, stamp, project)
    trajectory = importer._trajectory(sid, steps, metadata)
    path = importer._seed(worker, root, sid, trajectory, "")
    importer._validate(path, sid, steps)
    print("Bundled Antigravity worker created verified offline history")
