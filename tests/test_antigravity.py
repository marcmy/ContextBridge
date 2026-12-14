"""Antigravity Desktop discovery and handoffs with isolated provider data."""
import json
import sqlite3
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from helpers import CLAUDE, CODEX, SandboxCase
from contextbridge import antigravity, antigravity_history, converter, text_cleanup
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
                plan = self.app.plan(source, target, self.options(), "context_note")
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

    @unittest.skipUnless(sys.platform == "win32", "Antigravity Windows project URI")
    def test_decodes_antigravity_encoded_drive_root(self):
        uri = "file:///c%3A/Users/someone/Video%20Renderer"
        self.assertEqual(Path(antigravity._workspace(uri)), Path(r"C:\Users\someone\Video Renderer"))

    @patch("contextbridge.antigravity_import.unavailable", return_value="")
    def test_native_imports_use_full_history_without_creating_sync_links(self, _available):
        thread = self.box.codex_rollout()
        answer = "長" * 8000
        self.box.codex_turn(thread, "Locate this renderer", answer, tool=True)
        claude = self.box.claude_session(("Inspect these changes", "Reviewed"))
        for provider, sid, answer_part in ((CODEX, thread, "長長"), (CLAUDE, claude, "Reviewed")):
            with self.subTest(provider=provider):
                plan = self.app.plan(self.get(provider, sid), ANTIGRAVITY,
                                     replace(self.options(), context_budget=5000))
                self.assertTrue(plan.can_execute, plan.blocked)
                self.assertEqual(plan.strategy, "native_antigravity")
                self.assertIsNone(plan.options.context_budget)
                self.assertIn(answer_part, plan.context_note)
                if provider is CODEX:
                    self.assertEqual(plan.stats, {"tool_call": 1, "tool_result": 1})
                self.assertIn(answer_part, plan.native_history[-1].text)
                dest = self.workspace / "native.db"
                with patch("contextbridge.antigravity_import.import_conversation",
                           return_value=(SESSION_ID, dest)) as create:
                    report = self.app.execute(plan)
                create.assert_called_once_with(self.app.engine.roots.antigravity_home,
                                               plan.native_history, plan.dest_title, plan.source.cwd,
                                               git_root=plan.workspace.root, branch=plan.workspace.branch,
                                               source_project=plan.source.project)
                self.assertEqual(report.status, "native_imported")
                self.assertEqual(report.dest_id, SESSION_ID)
                self.assertFalse(report.delta_path)
                self.assertEqual(report.new_checkpoint, {})
                self.assertEqual(self.app.store.links(), [])

    def test_native_copy_both_directions_preserves_history_and_does_not_link_stage(self):
        with self.transcript.open("a", encoding="utf-8") as f:
            f.write("\n" + json.dumps({"type": "USER_INPUT", "source": "USER_EXPLICIT",
                                        "content": "<USER_REQUEST>Next 日本語</USER_REQUEST>",
                                        "created_at": "2026-12-01T00:00:00Z"}) + "\n")
        before = self.transcript.read_bytes()
        source = self.get(ANTIGRAVITY, SESSION_ID)
        for target in (CODEX, CLAUDE):
            with self.subTest(target=target):
                plan = self.app.plan(source, target, self.options())
                self.assertTrue(plan.can_execute, plan.blocked)
                self.assertEqual(plan.strategy, "from_antigravity")
                self.assertNotIn("private", plan.context_note)
                self.assertEqual((plan.new_human, plan.new_assistant), (2, 1))
                self.assertEqual(plan.dest_cwd, str(self.workspace))
                self.assertFalse(list(self.app.roots.antigravity_stage.glob("*")))
                report = self.app.execute(plan)
                self.assertEqual(report.status, "native_imported")
                self.assertIn(target.label, report.to_markdown())
                self.assertEqual(report.new_checkpoint, {})
                self.assertTrue(report.dest_id)
                read = self.box.codex_humans if target is CODEX else self.box.claude_humans
                self.assertEqual(read(report.dest_id), ["Inspect the renderer", "Next 日本語"])
                self.assertIn(b"Found the render loop.", Path(report.dest_path).read_bytes())
                if target is CLAUDE:
                    copy = self.get(target, report.dest_id)
                    self.assertEqual(copy.title, "Renderer")
                    self.assertTrue(copy.imported)
                    self.assertEqual(copy.origin_provider, ANTIGRAVITY)
                    self.assertIn(b"2026-12-01T00:00:00Z", copy.path.read_bytes())
                self.assertFalse(list(self.app.roots.antigravity_stage.glob("*")))
                snapshot = self.app.refresh()
                self.assertEqual(snapshot.links, [])
                self.assertEqual(snapshot.by_key[source.key].state.value, "copied")
                self.assertEqual(self.app.plan(source, target, self.options()).assessment.state.value, "copied")
        self.assertEqual(self.transcript.read_bytes(), before)

    def test_unavailable_codex_does_not_leave_a_phantom_claude_session(self):
        plan = self.app.plan(self.get(ANTIGRAVITY, SESSION_ID), CODEX, self.options())
        self.box.bridge.unavailable = True
        with self.assertRaisesRegex(HandoffError, "Could not reach Codex"):
            self.app.execute(plan)
        self.assertFalse(list(self.app.roots.claude_projects.glob("*/*.jsonl")))
        self.assertEqual(self.app.store.transfers()[0]["status"], "failed")

    def test_can_choose_project_and_add_desktop_card(self):
        self.box.desktop_card("user", "workspace", "existing")
        dest = self.box.project
        options = replace(self.options(), destination_cwd=str(dest), register_desktop=True)
        source = replace(self.get(ANTIGRAVITY, SESSION_ID), cwd="")
        plan = self.app.plan(source, CLAUDE, options)
        report = self.app.execute(plan)
        self.assertEqual(Path(self.get(CLAUDE, report.dest_id).cwd), dest)
        cards = [json.loads(p.read_text(encoding="utf-8"))
                 for p in self.box.desktop_support.rglob("local_*.json")]
        card = next(row for row in cards if row["cliSessionId"] == report.dest_id)
        self.assertEqual((card["title"], card["cwd"]), ("Renderer", str(dest)))

    def test_new_desktop_account_never_registers_in_an_old_workspace(self):
        old_card = self.box.desktop_card("previous", "workspace", "existing")
        self.box.set_active_account("current")
        source = self.get(ANTIGRAVITY, SESSION_ID)
        report = self.app.execute(self.app.plan(source, CLAUDE, self.options(register_desktop=True)))
        self.assertEqual(report.status, "native_imported")
        self.assertTrue(Path(report.dest_path).is_file())
        self.assertEqual(list(self.box.desktop_support.rglob("local_*.json")), [old_card])
        self.assertIn("active account", report.follow_up[0])

    def test_missing_user_text_is_blocked(self):
        self.transcript.write_text(json.dumps({"type": "USER_INPUT", "source": "USER_EXPLICIT",
                                               "content": "private<USER_REQUEST>incomplete"}), encoding="utf-8")
        plan = self.app.plan(self.get(ANTIGRAVITY, SESSION_ID), CLAUDE, self.options())
        self.assertFalse(plan.can_execute)
        self.assertIn("visible user", plan.blocked)

    def test_refuses_a_native_copy_from_a_stale_preview(self):
        plan = self.app.plan(self.get(ANTIGRAVITY, SESSION_ID), CODEX, self.options())
        with self.transcript.open("ab") as output:
            output.write(b"\n")
        with self.assertRaisesRegex(HandoffError, "source session changed"):
            self.app.execute(plan)
        self.assertFalse(self.app.store.transfers())

    def test_normalizes_transported_prose_but_preserves_literal_code(self):
        raw = (r'<pasted_content id="2fdb">Fix \*\*this\*\* and \~~that\~~.&#x20;'
               r'</pasted_content id="2fdb">' "\n"
               r'Keep `C:\x\_\_y &#x20;` and \`&#x20;\`.' "\n"
               "```text\n" r'<pasted_content id="2fdb"> \*\* &#x20;' "\n```")
        normalized = text_cleanup.clean_user_text(raw)
        self.assertIn("Fix **this**", normalized)
        self.assertNotIn("</pasted_content", normalized)
        self.assertIn(r"Keep `C:\x\_\_y &#x20;` and `&#x20;`.", normalized)
        self.assertIn("\n```text\n" + r'<pasted_content id="2fdb"> \*\* &#x20;', normalized)

    @patch("contextbridge.antigravity_import.unavailable", return_value="")
    def test_import_skips_machine_heading_and_uses_clean_title(self, _available):
        boilerplate = r"# AGENTS.md instructions for C:\Users\someone\src\VideoRenderer"
        sid = self.box.claude_session((boilerplate, ""), (
            r'<pasted_content id="2fdb">Review the \*\*renderer\*\*&#x20;</pasted_content>', "Reviewed"))
        source = self.get(CLAUDE, sid)
        source = replace(source, title=boilerplate)
        plan = self.app.plan(source, ANTIGRAVITY, self.options())
        self.assertTrue(plan.can_execute, plan.blocked)
        self.assertEqual(plan.dest_title, "Review the renderer")
        self.assertEqual(plan.new_human, 1)
        self.assertNotIn("AGENTS.md", plan.context_note)

    @patch("contextbridge.antigravity_import.unavailable", return_value="")
    def test_older_claude_imports_keep_visible_replies_and_drop_reasoning(self, _available):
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
        self.assertEqual([(step.kind, step.text) for step in plan.native_history],
                         [("user", "Keep this request"),
                          ("assistant", "Keep this reply Additional visible reply")])
