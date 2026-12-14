"""Regenerate docs/screenshots from synthetic sessions. Real titles never reach the repo."""
import json
import os
import sqlite3
from dataclasses import replace
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
os.environ["QT_QPA_PLATFORM"] = "offscreen"
if sys.platform == "win32":
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

from helpers import CLAUDE, Sandbox  # noqa: E402
from contextbridge.handoff import HandoffOptions  # noqa: E402
from PySide6.QtCore import QCoreApplication, Qt, QThreadPool  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
from contextbridge.models import Provider  # noqa: E402
from contextbridge.ui.handoff_dialog import HandoffDialog  # noqa: E402
from contextbridge.ui.main_window import MainWindow  # noqa: E402
from contextbridge.ui.theme import apply_theme  # noqa: E402

OUT = ROOT / "docs" / "screenshots"


def pump(until, timeout=60):
    import time
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if until():
            QTest.qWait(150)    # let layouts settle before a capture
            return
        QTest.qWait(20)
    raise TimeoutError


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    box = Sandbox()
    app = box.app()
    qt = QApplication(sys.argv[:1])
    apply_theme(qt)

    origin = box.codex_rollout()
    for i, text in enumerate(("Add an offline render queue", "Stream frames to the encoder",
                              "Fix the stutter on 60 fps sources", "Write the benchmark harness",
                              "Tune the worker pool")):
        box.codex_turn(origin, text, f"Implemented step {i}. " + "Details. " * 300, tool=True)
    app.refresh()
    claude_id = app.execute(app.plan(app.session("codex", origin), CLAUDE,
                                     HandoffOptions(context_budget=None))).dest_id
    box.claude_turn(claude_id, "Profile the encoder path", "Profiled; two hot spots remain.")
    box.claude_turn(claude_id, "Remove the first hot spot", "Removed, with a regression test.")
    app.refresh()
    app.execute(app.plan(app.session("claude", claude_id), Provider.CODEX,
                         HandoffOptions(context_budget=None)))
    separate = box.codex_rollout()
    box.codex_turn(separate, "Add a settings dialog", "Added.")
    native = box.claude_session(("Write the installer script", "Written."),
                                ("Sign the installer", "Signed."))
    both = box.codex_rollout()
    box.codex_turn(both, "Migrate the storage layer", "Migrated.")
    app.refresh()
    other = app.execute(app.plan(app.session("codex", both), CLAUDE,
                                 HandoffOptions(context_budget=None))).dest_id
    box.codex_turn(both, "Handle the old schema too", "Handled.")
    box.claude_turn(other, "Add a rollback path", "Added.")
    _ = native

    home = box.root / "antigravity"
    ag_id = "318a1e2c-32a3-49d1-a63c-ff1516d5482b"
    log = home / "brain" / ag_id / ".system_generated" / "logs" / "transcript_full.jsonl"
    log.parent.mkdir(parents=True)
    messages = [
        ("user", "Can we show progress while frames are rendering?"),
        ("assistant", "The queue already tracks completed frames. I can use that count for the progress bar."),
        ("user", "Yes, and keep the controls responsive during export."),
        ("assistant", "The worker now reports progress every 100 ms. I added a test for cancelling an export."),
    ]
    log.write_bytes(b"".join((json.dumps({"type": "USER_INPUT" if role == "user" else "PLANNER_RESPONSE",
                                          "source": "USER_EXPLICIT" if role == "user" else "MODEL",
                                          "content": text}) + "\n").encode() for role, text in messages))
    db = sqlite3.connect(home / "conversation_summaries.db")
    with db:
        db.execute("CREATE TABLE conversation_summaries (conversation_id, title, workspace_uris, "
                   "last_modified_time, parent_conversation_id, nesting_depth, not_fully_idle)")
        db.execute("INSERT INTO conversation_summaries VALUES (?, ?, ?, '', '', 0, 0)",
                   (ag_id, "Show progress during export", json.dumps([box.project.as_uri()])))
    db.close()
    app.roots = replace(app.roots, antigravity_home=home)
    win = MainWindow(app)
    win.show()
    pump(lambda: not win._refreshing and win.snapshot.sessions)
    win.tree.select(("antigravity", ag_id))
    pump(lambda: "100 ms" in win.details.preview.toPlainText())
    win.grab().save(str(OUT / "sessions.png"))

    dialog = HandoffDialog(app, app.session("antigravity", ag_id), Provider.CLAUDE, win)
    dialog.show()
    pump(lambda: dialog.plan is not None and not dialog._busy)
    dialog.folder.setText("Project folder   C:/Projects/Renderer")
    dialog.grab().save(str(OUT / "antigravity.png"))
    dialog.close()
    box.codex_turn(origin, "Add frame pacing", "Added frame pacing.", tool=True)
    app.refresh()
    dialog = HandoffDialog(app, app.session("codex", both), Provider.CLAUDE, win)
    dialog.show()
    pump(lambda: dialog.plan is not None and not dialog._busy)
    dialog.grab().save(str(OUT / "review-diverged.png"))
    dialog.close()
    dialog = HandoffDialog(app, app.session("codex", origin), Provider.CLAUDE, win)
    dialog.show()
    pump(lambda: dialog.plan is not None and not dialog._busy)
    QTest.mouseClick(dialog.customize, Qt.LeftButton)
    pump(lambda: dialog.pages.currentIndex() == 1)
    dialog.grab().save(str(OUT / "context.png"))
    dialog.close()
    QThreadPool.globalInstance().waitForDone(5000)
    app.store.close()
    win.close()
    box.close()


if __name__ == "__main__":
    main()
