"""Antigravity Desktop discovery and handoffs with isolated provider data."""
import json
import sqlite3
from dataclasses import replace
from pathlib import Path

from helpers import CLAUDE, CODEX, SandboxCase
from contextbridge import converter
from contextbridge.handoff import HandoffError
from contextbridge.models import Provider

ANTIGRAVITY = Provider.ANTIGRAVITY
SESSION_ID = "3699463f-a4ab-47da-89e2-6d990d64550c"


class TestAntigravity(SandboxCase):
    def setUp(self):
        super().setUp()
        home = self.app.roots.app_home / "antigravity-test"
        self.app.roots = replace(self.app.roots, antigravity_home=home)
        self.workspace = self.box.root / "Test Workspace"
        self.workspace.mkdir()
        self.transcript = home / "brain" / SESSION_ID / ".system_generated" / "logs" / "transcript_full.jsonl"
        self.transcript.parent.mkdir(parents=True)
        rows = [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT",
             "content": "private wrapper\n<USER_REQUEST>Inspect the renderer</USER_REQUEST>"},
            {"type": "PLANNER_RESPONSE", "source": "MODEL", "content": "Found the render loop.",
             "thinking": "private model reasoning"},
            {"type": "RUN_COMMAND", "source": "MODEL", "content": "private tool command"},
        ]
        self.transcript.write_text("\n".join(map(json.dumps, rows)) + "\n{partial", encoding="utf-8")
        db = home / "conversation_summaries.db"
        conn = sqlite3.connect(db)
        try:
            with conn:
                conn.execute("CREATE TABLE conversation_summaries (conversation_id, title, workspace_uris, "
                             "last_modified_time, parent_conversation_id, nesting_depth, not_fully_idle)")
                conn.execute("INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, '', 0, 0)",
                             (SESSION_ID, "Renderer", json.dumps([self.workspace.as_uri()]),
                              "2026-12-01T12:00:00Z"))
                conn.execute("CREATE TABLE conversations_fts (conversation_id, chunk_index, archived)")
                conn.execute("INSERT INTO conversations_fts VALUES (?, -1, 1)", (SESSION_ID,))
        finally:
            conn.close()

    def test_discovery_and_drafts_to_codex_and_claude(self):
        source = self.get(ANTIGRAVITY, SESSION_ID)
        self.assertEqual(source.title, "Renderer")
        self.assertEqual(Path(source.cwd), self.workspace)
        self.assertTrue(source.archived)
        source_data = self.transcript.read_bytes()
        for target in (CODEX, CLAUDE):
            with self.subTest(target=target):
                count = len(self.app.store.transfers())
                plan = self.app.plan(source, target, self.options())
                self.assertTrue(plan.can_execute, plan.blocked)
                self.assertEqual(len(self.app.store.transfers()), count)
                self.assertIn("> Inspect the renderer", plan.context_note)
                self.assertIn("> Found the render loop.", plan.context_note)
                self.assertNotIn("private", plan.context_note)
                report = self.app.execute(plan)
                self.assertEqual(report.status, "draft_ready")
                self.assertEqual(Path(report.delta_path).read_text(encoding="utf-8"), plan.context_note)
                self.assertEqual(report.new_checkpoint, {})
                self.assertFalse(report.dest_id)
        self.assertEqual(self.app.store.links(), [])
        self.assertEqual(self.transcript.read_bytes(), source_data)

    def test_drafts_from_codex_and_claude(self):
        thread = self.box.codex_rollout()
        answer = "長" * 8000
        self.box.codex_turn(thread, "Locate this renderer", answer, tool=True)
        claude = self.box.claude_session(("Inspect these changes", "Reviewed"))
        for provider, sid, answer_part in ((CODEX, thread, "長長"), (CLAUDE, claude, "Reviewed")):
            with self.subTest(provider=provider):
                plan = self.app.plan(self.get(provider, sid), ANTIGRAVITY,
                                     replace(self.options(), context_budget=5000))
                self.assertTrue(plan.can_execute, plan.blocked)
                self.assertLessEqual(plan.estimated_after, 5000)
                self.assertIn(answer_part, plan.context_note)
                self.assertEqual(self.app.execute(plan).status, "draft_ready")

    def test_refuses_a_draft_from_a_stale_preview(self):
        plan = self.app.plan(self.get(ANTIGRAVITY, SESSION_ID), CODEX, self.options())
        with self.transcript.open("ab") as output:
            output.write(b"\n")
        with self.assertRaisesRegex(HandoffError, "source session changed"):
            self.app.execute(plan)
        self.assertFalse(self.app.store.transfers())

    def test_older_claude_imports_keep_visible_replies_and_drop_reasoning(self):
        sid = self.box.claude_session(("Keep this request", "Keep this reply"))
        path = self.box.find_claude(sid)
        records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        reply = records[-1]
        reply["message"]["model"] = converter.IMPORT_MODEL
        reply["message"]["content"] += [
            {"type": "text", "text": "  _(codex reasoning)_ Private summary"},
            {"type": "thinking", "thinking": "Private Claude thinking"},
            {"type": "text", "text": " Additional visible reply"},
        ]
        records.append({**reply, "message": {**reply["message"],
                        "content": "_(codex reasoning)_ Private standalone summary"}})
        path.write_text("\n".join(map(json.dumps, records)) + "\n", encoding="utf-8")
        plan = self.app.plan(self.get(CLAUDE, sid), ANTIGRAVITY, self.options())
        self.assertTrue(plan.can_execute, plan.blocked)
        self.assertEqual(plan.new_assistant, 1)
        self.assertIn("Keep this reply Additional visible reply", plan.context_note)
        self.assertNotIn("Private", plan.context_note)
        result = self.app.execute(plan)
        self.assertEqual(Path(result.delta_path).read_text(encoding="utf-8"), plan.context_note)
