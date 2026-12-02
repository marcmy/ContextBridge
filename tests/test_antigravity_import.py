"""Native registration with an isolated index and a stand-in for the SDK worker."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from contextbridge import antigravity_import as imports

HISTORY = (imports.Entry("user", "First question"), imports.Entry("assistant", "Checking"),
           imports.Entry("tool_call", '{"key":"value"}', "cb_history_1", "fixture"),
           imports.Entry("tool_result", "Tool output", "cb_history_1", "fixture"),
           imports.Entry("assistant", "First answer"))
INDEX_SQL = """CREATE TABLE conversation_summaries(
    conversation_id TEXT PRIMARY KEY, title TEXT, preview TEXT, step_count INTEGER,
    last_modified_time TEXT, workspace_uris TEXT, status TEXT, last_user_input_time TEXT,
    last_user_input_step_index INTEGER, app_data_dir TEXT, raw_summary BLOB)"""


class TestNativeRegistration(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.conversations = self.home / "conversations"
        self.conversations.mkdir()
        self.index = self.home / "conversation_summaries.db"
        with closing(sqlite3.connect(self.index)) as conn, conn:
            conn.execute(INDEX_SQL)

    def _seed(self, sdk, stage, sid, trajectory, workspace):
        self.assertIn(b"First question", trajectory)
        self.assertIn(b"First answer", trajectory)
        self.assertIn(b"Tool output", trajectory)
        path = stage / "seed.db"
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("CREATE TABLE trajectory_meta(cascade_id)")
            conn.execute("INSERT INTO trajectory_meta VALUES (?)", (sid,))
            conn.execute("CREATE TABLE steps(idx, step_type, status, step_payload)")
            conn.executemany("INSERT INTO steps VALUES (?,?,3,?)",
                             [(i, kind, payload) for i, (kind, payload, _)
                              in enumerate(imports._saved_steps(HISTORY, b""))])
        return path

    def test_registers_only_after_verification(self):
        with patch.object(imports, "unavailable", return_value=""), patch.object(imports, "_closed"), \
                patch.object(imports, "_check_version"), patch.object(imports, "_seed", side_effect=self._seed):
            sid, path = imports.import_conversation(self.home, HISTORY, "Native history", str(self.home))
        self.assertEqual(path, self.conversations / f"{sid}.db")
        imports._validate(path, sid, list(imports._saved_steps(HISTORY, b"")))
        with closing(sqlite3.connect(self.index)) as conn:
            self.assertEqual(conn.execute("SELECT conversation_id,title,step_count "
                                          "FROM conversation_summaries").fetchall(),
                             [(sid, "Native history", 5)])

    def test_failed_publish_rolls_back_the_index(self):
        with patch.object(imports, "unavailable", return_value=""), patch.object(imports, "_closed"), \
                patch.object(imports, "_check_version"), patch.object(imports, "_seed", side_effect=self._seed), \
                patch.object(imports.os, "link", side_effect=OSError("publish failed")):
            with self.assertRaisesRegex(OSError, "publish failed"):
                imports.import_conversation(self.home, HISTORY, "Native history", "")
        with closing(sqlite3.connect(self.index)) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM conversation_summaries").fetchone()[0], 0)
        self.assertEqual(list(self.conversations.iterdir()), [])
