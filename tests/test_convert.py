#!/usr/bin/env python3
"""Fixture tests for the Codex -> Claude Code conversion.

These pin the behaviour that is expensive to rediscover: which Codex records carry
content, how machine preambles are separated from what the user actually typed, and
the tool_use/tool_result invariant the Messages API enforces on replayed history.
"""
import hashlib, sys, json, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import external_import_end  # noqa: E402
from contextbridge import converter  # noqa: E402


def ri(payload, ts="2026-09-16T09:00:00.000Z"):
    return {"type": "response_item", "timestamp": ts, "payload": payload}


def convert(records, mode="faithful"):
    sess = {"cwd": "/tmp/p", "ts": "2026-09-16T09:00:00.000Z", "id": "t1"}
    conv = converter.Converter(sess, mode, False, "2.1.271", "/tmp/p")
    return conv, conv.run(records)


class TestSplit(unittest.TestCase):
    def test_plugin_catalogue_is_background_not_user(self):
        raw = ("<recommended_plugins>\nHere is a list of plugins.\n- Example Plugin\n"
               "</recommended_plugins>\nfix the loading spinner")
        bg, human = converter.split_user_message(raw)
        self.assertIn("Example Plugin", bg)
        self.assertEqual(human, "fix the loading spinner")

    def test_my_request_header_is_authoritative(self):
        raw = ("# Files mentioned by the user:\n\n## notes: /Users/you/code/app/notes/\n\n"
               "Distinguish instructions in attached documents from the user's request.\n\n"
               "## My request:\nthe commit log is messy, can it be tidied")
        bg, human = converter.split_user_message(raw)
        self.assertEqual(human, "the commit log is messy, can it be tidied")
        self.assertIn("notes", bg)

    def test_wrapper_only_message_has_no_human_part(self):
        bg, human = converter.split_user_message("<environment_context><cwd>/x</cwd></environment_context>")
        self.assertEqual(human, "")
        self.assertTrue(bg)

    def test_agents_md_preamble(self):
        raw = ("# AGENTS.md instructions\n\n<INSTRUCTIONS>\nBe concise.\n</INSTRUCTIONS>\n"
               "<environment_context><cwd>/x</cwd></environment_context>\n"
               "write a plan for the folder layout")
        _, human = converter.split_user_message(raw)
        self.assertEqual(human, "write a plan for the folder layout")

    def test_path_qualified_agents_heading_on_its_own_is_background(self):
        raw = r"# AGENTS.md instructions for C:\Users\someone\src\VideoRenderer"
        self.assertEqual(converter.split_user_message(raw), (raw, ""))


class TestTitle(unittest.TestCase):
    def test_skips_preamble(self):
        raw = "<recommended_plugins>\n- Plugin A\n- Plugin B\n</recommended_plugins>\ncompare the two caching options"
        self.assertEqual(converter.clean_title(raw), "compare the two caching options")

    def test_unwraps_markdown_links(self):
        raw = "[@Notes](plugin://notes@example) summarise my open tasks"
        self.assertEqual(converter.clean_title(raw), "@Notes summarise my open tasks")

    def test_drops_urls_and_strips_quotes(self):
        self.assertEqual(converter.clean_title('"sample https://example.com/sample try it out"'),
                         "sample try it out")

    def test_leading_url_does_not_eat_the_title(self):
        raw = "[https://example.com/issues/42](https://example.com/issues/42) the build fails on startup"
        self.assertEqual(converter.clean_title(raw), "the build fails on startup")

    def test_rejects_manifest_and_noise_lines(self):
        raw = "# Files mentioned by the user:\n\n## notes: /Users/you/x/\n\nPasted text contains the user's request."
        self.assertEqual(converter.clean_title(raw), "")


class TestConvert(unittest.TestCase):
    def test_roles_and_background_flag(self):
        _, out = convert([
            ri({"type": "message", "role": "user",
                "content": [{"type": "input_text",
                             "text": "<recommended_plugins>x</recommended_plugins>\nhello"}]}),
            ri({"type": "message", "role": "assistant",
                "content": [{"type": "output_text", "text": "hi"}]}),
        ])
        self.assertEqual([r["type"] for r in out], ["user", "user", "assistant"])
        self.assertTrue(out[0].get("isMeta"))          # the catalogue
        self.assertNotIn("isMeta", out[1])             # what the human typed
        self.assertEqual(out[1]["message"]["content"], "hello")

    def test_event_msg_records_are_ignored(self):
        _, out = convert([
            ri({"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hi there friend"}]}),
            {"type": "event_msg", "timestamp": "t", "payload": {"type": "agent_message", "message": "dupe"}},
            {"type": "token_count", "timestamp": "t", "payload": {"type": "token_count"}},
        ])
        self.assertEqual(len(out), 1)

    def test_tool_pairing_and_exec_mapping(self):
        conv, out = convert([
            ri({"type": "custom_tool_call", "call_id": "c1", "name": "exec", "input": "ls -la"}),
            ri({"type": "custom_tool_call_output", "call_id": "c1",
                "output": [{"type": "input_text", "text": json.dumps({"exit_code": 0, "output": "a\nb"})}]}),
        ])
        self.assertEqual(out[0]["message"]["content"][0]["name"], "Bash")
        self.assertEqual(out[0]["message"]["content"][0]["input"]["command"], "ls -la")
        self.assertEqual(out[1]["message"]["content"][0]["content"], "a\nb")
        self.assertEqual(converter.validate(out), [])

    def test_unanswered_tool_use_is_backfilled(self):
        conv, out = convert([
            ri({"type": "custom_tool_call", "call_id": "c1", "name": "exec", "input": "sleep 1"}),
        ])
        self.assertEqual(converter.validate(out), [])
        self.assertEqual(conv.stats["synthetic_results"], 1)

    def test_orphan_result_does_not_break_validation(self):
        conv, out = convert([
            ri({"type": "custom_tool_call_output", "call_id": "ghost",
                "output": [{"type": "input_text", "text": "stray"}]}),
        ])
        self.assertEqual(converter.validate(out), [])
        self.assertEqual(conv.stats["orphan_results"], 1)

    def test_reasoning_summaries_are_excluded_but_visible_replies_transfer(self):
        conv, out = convert([
            ri({"type": "reasoning", "encrypted_content": "gAAAA...", "summary": []}),
            ri({"type": "reasoning", "encrypted_content": "gAAAA...",
                "summary": [{"type": "summary_text", "text": "Checking the config."}]}),
            ri({"type": "message", "role": "assistant",
                "content": [{"type": "output_text", "text": "Config updated."}]}),
        ])
        blocks = [b for r in out for b in r["message"]["content"]]
        self.assertEqual(blocks, [{"type": "text", "text": "Config updated."}])
        self.assertEqual(conv.stats["reasoning_dropped"], 2)

    def test_archive_mode_emits_no_tool_blocks(self):
        _, out = convert([
            ri({"type": "custom_tool_call", "call_id": "c1", "name": "exec", "input": "ls"}),
            ri({"type": "custom_tool_call_output", "call_id": "c1",
                "output": [{"type": "input_text", "text": "a"}]}),
        ], mode="archive")
        kinds = {b["type"] for r in out for b in
                 (r["message"]["content"] if isinstance(r["message"]["content"], list) else [])}
        self.assertNotIn("tool_use", kinds)
        self.assertEqual(converter.validate(out), [])

    def test_parent_uuid_chain(self):
        _, out = convert([
            ri({"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hello there"}]}),
            ri({"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "hi"}]}),
        ])
        self.assertIsNone(out[0]["parentUuid"])
        self.assertEqual(out[1]["parentUuid"], out[0]["uuid"])


class TestProvenance(unittest.TestCase):
    def test_banner_is_background_not_a_user_turn(self):
        sess = {"id": "01a0", "ts": "2026-09-16T09:00:00Z", "originator": "Codex Desktop",
                "path": Path("/x/rollout.jsonl")}
        conv, _ = convert([])
        conv.emit_user(converter.provenance_banner(sess, "faithful"), sess["ts"], meta=True)
        rec = conv.out[-1]
        self.assertTrue(rec["isMeta"])
        self.assertIn("01a0", rec["message"]["content"])
        self.assertIn("rollout.jsonl", rec["message"]["content"])

    def test_ledger_lives_outside_the_checkout(self):
        # Deleting or moving the app must not orphan the imports it created.
        self.assertFalse(converter.LEDGER.is_relative_to(Path(__file__).resolve().parent.parent))
        self.assertTrue(str(converter.LEDGER).endswith("codex-imports.json"))


class TestPaths(unittest.TestCase):
    def test_slug_rule(self):
        self.assertEqual(converter.slug_for("/Users/you/code/app/.claude/worktrees/x-0a9"),
                         "-Users-you-code-app--claude-worktrees-x-0a9")

    def test_scratch_dirs_collapse_to_one_folder(self):
        self.assertEqual(converter.group_scratch("/Users/you/Documents/Codex/2026-09-17/thread-slug"),
                         "/Users/you/Documents/Codex")

    def test_real_projects_are_left_alone(self):
        for p in ("/Users/you/code/app", "/Users/you/Documents/Codex"):
            self.assertEqual(converter.group_scratch(p), p)


def ev(kind, **kw):
    return {"type": "event_msg", "timestamp": "2026-09-16T09:00:00.000Z",
            "payload": {"type": kind, **kw}}


def jsonl(recs):
    return ("\n".join(json.dumps(r) for r in recs) + "\n").encode()


class TestRolloutLineage(unittest.TestCase):
    """Thread/revert revisions rebuild one conversation; internal threads are identified."""

    def setUp(self):
        self.tmp_obj = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_obj.cleanup)
        self.tmp = Path(self.tmp_obj.name)

    def make_rollout(self, date, thread_id, *, rollout_id=None, source="cli",
                     base=None, user="Sample real prompt", assistant="Done"):
        name = f"rollout-{date}-{thread_id}"
        if rollout_id:
            name += f"_{rollout_id}"
        path = self.tmp / (name + ".jsonl")
        meta = {"id": thread_id, "timestamp": date[:11] + date[11:].replace("-", ":") + "Z",
                "cwd": "/test", "source": source}
        if base:
            meta["history_base"] = base
        rows = [{"type": "session_meta", "payload": meta}]
        if user:
            rows.append(ri({"type": "message", "role": "user",
                            "content": [{"type": "input_text", "text": user}]}))
        if assistant:
            rows.append(ri({"type": "message", "role": "assistant",
                            "content": [{"type": "output_text", "text": assistant}]}))
        path.write_bytes(jsonl(rows))
        return path

    def newest(self):
        """The newest rollout, with its ancestor chain resolved."""
        found = [converter.summarize(p) for p in sorted(self.tmp.glob("*.jsonl"))]
        converter.resolve_lineage(found[-1], {s["rollout_id"]: s for s in found if s["rollout_id"]})
        return found[-1]

    def test_latest_revision_keeps_only_retained_ancestor_prefix(self):
        tid = "01a1ab29-4f15-7150-ac01-306e71950872"
        rev = "01a1ab2a-6170-77c3-a956-655e435eed77"
        first = self.make_rollout("2026-11-05T05-02-58", tid, user="Original user prompt")
        data = first.read_bytes()
        # Drop the original assistant turn after a revert, keeping user+header.
        cutoff = len(jsonl([json.loads(line) for line in data.splitlines()[:2]]))
        self.make_rollout("2026-11-05T05-04-03", tid, rollout_id=rev,
                          base={"thread_id": tid, "end_byte_offset": cutoff,
                                "end_ordinal_exclusive": 2},
                          user="Revised real prompt", assistant="New answer")
        latest = self.newest()
        self.assertEqual(latest["rollout_id"], rev)
        rows = converter.read_lineage(latest)
        messages = [(r.get("payload") or {}).get("content") for r in rows
                    if r.get("type") == "response_item"]
        texts = [converter.text_of(m) for m in messages]
        self.assertEqual(texts, ["Original user prompt", "Revised real prompt", "New answer"])

    def test_missing_ancestor_never_silently_imports_partial_history(self):
        tid = "01a1ab29-4f15-7150-ac01-306e71950872"
        missing = "01a1ab2a-6170-77c3-a956-655e435eed77"
        self.make_rollout("2026-11-05T05-04-03", tid,
                          base={"thread_id": missing, "end_byte_offset": 10,
                                "end_ordinal_exclusive": 1})
        sess = self.newest()
        self.assertIn("missing", sess["lineage_error"])
        with self.assertRaises(ValueError):
            converter.read_lineage(sess)

    def test_subagents_and_guardian_are_marked_internal(self):
        ids = [
            "01a1ab29-4f15-7150-ac01-306e71950872",
            "01a1ab2a-6170-77c3-a956-655e435eed77",
            "01a1ab2b-2a5b-7dd1-a5a6-2afe01cb0c59",
        ]
        real = self.make_rollout("2026-11-05T05-02-58", ids[0])
        agent = self.make_rollout("2026-11-05T05-04-03", ids[1],
                          source={"subagent": {"thread_spawn": {"parent_thread_id": ids[0]}}})
        guardian = self.make_rollout("2026-11-05T05-04-55", ids[2],
                          source={"internal": "guardian"})
        self.assertFalse(converter.summarize(real)["internal"])
        self.assertTrue(converter.summarize(agent)["internal"])
        self.assertTrue(converter.summarize(guardian)["internal"])

    def test_generated_user_messages_do_not_become_human_prompts(self):
        for prompt in (
            '<external_codex_apps_open_page>{"page_id":null}</external_codex_apps_open_page>',
            "The following is the Codex agent history added since your last approval assessment."
        ):
            with self.subTest(prompt=prompt):
                bg, human = converter.split_user_message(prompt)
                self.assertTrue(bg)
                self.assertEqual(human, "")
                self.assertEqual(converter.clean_title(prompt), "")
                conv, _ = convert([
                    ri({"type": "message", "role": "user",
                        "content": [{"type": "input_text", "text": prompt}]})
                ])
                self.assertFalse(converter.has_conversation(conv.stats))


class TestContextBudget(unittest.TestCase):
    """Bounded imports preserve a useful tail without leaking huge tool logs."""

    def build(self, turns=24, tool_bytes=15000):
        records = []
        for i in range(turns):
            records.extend([
                ri({"type": "message", "role": "user",
                    "content": [{"type": "input_text",
                                 "text": f"Implement feature {i}; read its tests"}]}),
                ri({"type": "custom_tool_call", "call_id": f"call_{i}",
                    "name": "exec", "input": "cat README.md"}),
                ri({"type": "custom_tool_call_output", "call_id": f"call_{i}",
                    "output": [{"type": "input_text", "text": "x" * tool_bytes}]}),
                ri({"type": "message", "role": "assistant",
                    "content": [{"type": "output_text",
                                 "text": f"Implemented feature {i} and verified tests"}]}),
            ])
        _, out = convert(records)
        return out

    def test_preserves_recent_turn_pairs_and_under_budget(self):
        from contextbridge import context_budget as cb
        original = self.build()
        before = converter.validate(original)
        tail, stats = cb.fit_context(original, 16000, 900)
        self.assertEqual(before, [])
        self.assertEqual(converter.validate(tail), [])
        self.assertLessEqual(cb.estimate_tokens(tail), 16000)
        self.assertLess(stats["after"], stats["before"])
        self.assertGreater(stats["omitted"], 0)
        self.assertGreater(stats["trimmed"], 0)
        human = [r["message"]["content"] for r in tail
                 if r.get("type") == "user" and not r.get("isMeta")
                 and isinstance(r["message"]["content"], str)]
        self.assertIn("Implement feature 23; read its tests", human)
        self.assertNotIn("Implement feature 0; read its tests", human)
        self.assertEqual(len(original), 96)
        self.assertTrue(any("earlier codex turns" in str((r.get("message") or {}).get("content", "")).lower()
                            for r in tail if r.get("isMeta")))
        # The source converter transcript is NOT modified.
        self.assertEqual(len(original[2]["message"]["content"][0]["content"]), 15000)
        self.assertTrue(all("toolUseResult" not in r for r in tail))

    def test_pathological_single_turn_falls_back_to_prose(self):
        from contextbridge import context_budget as cb
        records = [
            ri({"type": "message", "role": "user",
                "content": [{"type": "input_text", "text": "Fix important component"}]})
        ]
        for i in range(100):
            records.extend([
                ri({"type": "custom_tool_call", "call_id": f"c{i}", "name": "exec",
                    "input": "echo check"}),
                ri({"type": "custom_tool_call_output", "call_id": f"c{i}",
                    "output": [{"type": "input_text", "text": "y" * 10000}]})
            ])
        records.append(ri({"type": "message", "role": "assistant",
                           "content": [{"type": "output_text",
                                        "text": "Critical conclusion: fixed the component."}]}))
        _, out = convert(records)
        tail, stats = cb.fit_context(out, 6000, 600)
        self.assertLessEqual(cb.estimate_tokens(tail), 6000)
        self.assertEqual(converter.validate(tail), [])
        self.assertTrue(any(r.get("type") == "assistant" for r in tail))
        self.assertTrue(any("Critical conclusion" in str((r.get("message") or {}).get("content"))
                            for r in tail))
        self.assertFalse(any(b.get("type") == "tool_use"
                             for r in tail for b in (r.get("message") or {}).get("content", [])
                             if isinstance(b, dict)))


class TestBoundedRebuild(unittest.TestCase):
    """A preview writes nothing, and rebuilding in place backs up exactly one transcript."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.orig_backups = converter.BACKUPS
        converter.BACKUPS = self.root / "claude" / "codex-import-backups"
        self.addCleanup(self.restore)
        tid = "01a1ab29-4f15-7150-ac01-306e71950872"
        path = self.root / f"rollout-2026-11-05T05-04-03-{tid}.jsonl"
        rows = [
            {"type": "session_meta", "payload": {
                "id": tid, "timestamp": "2026-11-05T05:04:03Z",
                "cwd": str(self.root), "source": "cli", "originator": "Codex Desktop"
            }},
        ]
        for idx in range(12):
            rows += [
                ri({"type": "message", "role": "user", "content": [{
                    "type": "input_text", "text": f"Implement change number {idx}"}]}),
                ri({"type": "custom_tool_call", "name": "exec",
                    "call_id": f"call{idx}", "input": "echo test"}),
                ri({"type": "custom_tool_call_output", "call_id": f"call{idx}",
                    "output": [{"type": "input_text", "text": "data" * 2000}]}),
                ri({"type": "message", "role": "assistant", "content": [{
                    "type": "output_text", "text": f"Change number {idx} complete"}]}),
            ]
        path.write_bytes(jsonl(rows))
        self.sess = converter.summarize(path)
        converter.resolve_lineage(self.sess, {})
        self.projects = self.root / "claude" / "projects"

    def restore(self):
        converter.BACKUPS = self.orig_backups

    def args(self, **kw):
        opts = dict(mode="faithful", keep_developer=False, context_budget=None,
                    max_tool_chars=700, summary_mode="index", summary_tokens=2000,
                    summary_model="sonnet", summary_max_usd=2.0, summary_max_calls=16,
                    summary_file=None, no_group_scratch=False, no_banner=False,
                    title_prefix="", dry_run=False)
        opts.update(kw)
        return SimpleNamespace(**opts)

    def build(self, entry=None, **kw):
        return converter.build_import(self.sess, self.args(**kw), "2.1.271", replace_entry=entry)

    def imported(self):
        built = self.build()
        target = self.projects / "project" / f"{built['conv'].session_id}.jsonl"
        target.parent.mkdir(parents=True)
        converter.write_import(target, built["lines"])
        return target, converter.ledger_entry(self.sess, built, target, None, self.args())

    def test_preview_writes_nothing_and_rebuild_backs_up(self):
        target, entry = self.imported()
        original = target.read_bytes()
        self.assertGreater(len(original), 100000)
        self.build(entry, context_budget=12000, dry_run=True)
        self.assertEqual(target.read_bytes(), original)
        self.assertFalse(converter.BACKUPS.exists())

        converter.verify_replace_target(target, entry, str(self.projects))
        built = self.build(entry, context_budget=12000)
        backup = converter.write_import(target, built["lines"], replace=True)
        self.assertLess(target.stat().st_size, len(original))
        self.assertEqual(backup.read_bytes(), original)
        self.assertLess(built["budget"]["after"], built["budget"]["before"])

        imported = [json.loads(line) for line in target.read_text().splitlines()]
        chain = [r for r in imported if r.get("type") in ("user", "assistant")]
        self.assertEqual(converter.validate(chain), [])
        self.assertEqual({r["sessionId"] for r in chain}, {entry["claudeSessionId"]})

    def test_ai_summary_not_called_in_preview_or_after_claude_continues(self):
        target, entry = self.imported()
        summary = ("AI-GENERATED CODEX HISTORY SUMMARY. Implemented changes and "
                   "verified tests [T0001].")
        with patch.object(converter, "claude_summary",
                          return_value=(summary, {"calls": 1, "cache_hits": 0})) as mock_ai:
            built = self.build(entry, context_budget=12000, summary_mode="claude", dry_run=True)
            mock_ai.assert_not_called()
            self.assertTrue(built["summary"]["dry_run_skipped_claude"])

            built = self.build(entry, context_budget=12000, summary_mode="claude")
            self.assertEqual(mock_ai.call_count, 1)
            self.assertEqual(built["summary"]["mode"], "claude")
            self.assertIn("AI-GENERATED", "\n".join(built["lines"]))

            # Claude has since continued this session, so a rebuild is refused before
            # anything would spend another billable call.
            with target.open("a") as file:
                file.write(json.dumps({"type": "assistant",
                                       "message": {"model": "claude-opus-4-8"}}) + "\n")
            with self.assertRaisesRegex(converter.ReplaceRefused, "Claude has continued"):
                converter.verify_replace_target(target, entry, str(self.projects))


class TestSafeReplace(unittest.TestCase):
    def setUp(self):
        self.tmp_obj = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_obj.cleanup)
        self.root = Path(self.tmp_obj.name) / "projects"
        self.root.mkdir()
        self.target = self.root / "project" / "old.jsonl"
        self.target.parent.mkdir()
        self.entry = {"claudeSessionId": "old", "kind": "import"}

    def write(self, model="codex-imported", marker="codex-import"):
        self.target.write_text("\n".join(json.dumps(r) for r in [
            {"type": "assistant", "message": {"model": model}},
            {"type": "custom-title", "importedFrom": marker},
        ]) + "\n")

    def test_owned_uncontinued_import_is_replacable(self):
        self.write()
        converter.verify_replace_target(self.target, self.entry, str(self.root))

    def test_native_claude_turn_is_never_overwritten(self):
        self.write("claude-opus-4-8")
        with self.assertRaises(converter.ReplaceRefused):
            converter.verify_replace_target(self.target, self.entry, str(self.root))

    def test_missing_provenance_is_rejected(self):
        self.write(marker="not-ours")
        with self.assertRaises(converter.ReplaceRefused):
            converter.verify_replace_target(self.target, self.entry, str(self.root))

    def test_outside_project_folder_is_rejected(self):
        self.write()
        with self.assertRaises(converter.ReplaceRefused):
            converter.verify_replace_target(self.target, self.entry, str(self.root / "other"))


class TestSync(unittest.TestCase):
    """A thread that moved on in Codex after it reached Claude."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        converter.BACKUPS = self.tmp / "backups"
        # A native Claude session: two chain records, then session metadata.
        self.transcript = self.tmp / "native.jsonl"
        self.transcript.write_text("\n".join(json.dumps(r) for r in [
            {"type": "user", "uuid": "u1", "parentUuid": None, "sessionId": "native",
             "cwd": "/p", "timestamp": "2026-09-15T10:00:00.000Z",
             "message": {"role": "user", "content": "run the tests"}},
            {"type": "assistant", "uuid": "a1", "parentUuid": "u1", "sessionId": "native",
             "cwd": "/p", "timestamp": "2026-09-15T10:00:01.000Z",
             "message": {"role": "assistant", "model": "claude-fable-5-1",
                         "content": [{"type": "text", "text": "passed"}]}},
            {"type": "custom-title", "customTitle": "Sample session", "sessionId": "native"},
        ]) + "\n")
        # Codex's copy of it (external-import turns), then work done in Codex.
        self.claude_part = [
            {"type": "session_meta", "payload": {"id": "t9", "cwd": "/p"}},
            ev("task_started", turn_id="external-import-turn-1"),
            ri({"type": "message", "role": "user",
                "content": [{"type": "input_text", "text": "run the tests"}]}),
            ri({"type": "message", "role": "assistant",
                "content": [{"type": "output_text", "text": "passed"}]}),
            ev("task_complete", turn_id="external-import-turn-1"),
        ]
        self.codex_turn = [
            ev("task_started", turn_id="n1"),
            ri({"type": "message", "role": "user", "content": [{"type": "input_text",
                "text": "now update the docs"}]}, "2026-09-17T08:00:00.000Z"),
            ri({"type": "message", "role": "assistant", "content": [{"type": "output_text",
                "text": "updated"}]}, "2026-09-17T08:00:05.000Z"),
            ev("task_complete", turn_id="n1"),
        ]
        self.sess = {"id": "t9", "path": self.tmp / "rollout.jsonl", "cwd": "/p",
                     "ts": "2026-09-16T09:00:00.000Z", "first_user": "x"}

    def append(self, data, start):
        return converter.append_codex_records(self.sess, converter.records_from(data, start), start,
                                              self.transcript, mode="archive", keep_developer=False,
                                              version="2.1.271", native=True)

    def records(self):
        return [json.loads(l) for l in self.transcript.read_text().splitlines()]

    def test_round_trip_appends_only_the_codex_side_turns(self):
        data = jsonl(self.claude_part + self.codex_turn)
        start = external_import_end(converter.records_from(data))
        res = self.append(data, start)
        self.assertEqual(res["errs"], [])
        new = self.records()[3:]
        said = [r["message"]["content"] for r in new
                if r.get("type") == "user" and not r.get("isMeta")]
        self.assertEqual(said, ["now update the docs"])     # Claude history not replayed
        self.assertEqual(new[0]["parentUuid"], "a1")           # continues the conversation
        self.assertTrue(new[0]["isMeta"])                       # the sync banner
        self.assertEqual({r["sessionId"] for r in new}, {"native"})
        self.assertEqual(new[-1]["type"], "last-prompt")
        self.assertEqual(new[-1]["leafUuid"], new[-2]["uuid"])
        # A native session gets no import title stamped over its own.
        self.assertFalse(any(r.get("importedFrom") for r in new))
        self.assertTrue(res["backup"].exists())

    def test_second_run_brings_only_what_is_newer(self):
        data = jsonl(self.claude_part + self.codex_turn)
        first = self.append(data, external_import_end(converter.records_from(data)))
        self.assertEqual(self.append(data, first["end"])["out"], [])
        more = [dict(r) for r in self.codex_turn]
        more[1] = ri({"type": "message", "role": "user", "content": [{"type": "input_text",
                      "text": "and fix the typo"}]}, "2026-09-18T08:00:00.000Z")
        res = self.append(data + jsonl(more), first["end"])
        self.assertEqual(res["out"][0]["parentUuid"], first["out"][-1]["uuid"])
        said = [r["message"]["content"] for r in self.records()
                if r.get("type") == "user" and not r.get("isMeta")]
        self.assertEqual(said, ["run the tests", "now update the docs", "and fix the typo"])

    def test_line_still_being_written_is_left_for_next_time(self):
        data = jsonl(self.claude_part) + b'{"type": "response_item", "payl'
        self.assertEqual(converter.records_from(data)[-1][0], len(jsonl(self.claude_part)))

    def test_ledger_offset_recovered_from_sha(self):
        old = jsonl(self.claude_part)
        digest = hashlib.sha256(old).hexdigest()
        self.assertEqual(converter.prefix_offset(old + jsonl(self.codex_turn), digest), len(old))
        self.assertIsNone(converter.prefix_offset(b"rewritten\n" + old, digest))


if __name__ == "__main__":
    unittest.main(verbosity=2)
