#!/usr/bin/env python3
"""The `contextbridge` command line."""
import contextlib
import io
import json
import runpy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import SandboxCase  # noqa: E402
from contextbridge import __main__ as cli  # noqa: E402


class BridgeCli(SandboxCase):
    def run_cli(self, *argv) -> str:
        args = cli.build_parser().parse_args(
            ["--codex-home", str(self.box.codex_home), "--claude-home", str(self.box.claude_home),
             "--app-home", str(self.box.app_home), *argv])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.run_cli(args), 0)
        return out.getvalue()

    def test_launcher_preserves_isolated_paths_and_smoke_result(self):
        launcher = Path(__file__).resolve().parents[1] / "run_contextbridge.pyw"
        args = ["--app-home", "test profile", "--claude-home", "test claude", "gui", "--smoke-test"]
        with patch.object(sys, "argv", [str(launcher), *args]), patch.object(Path, "is_file", return_value=True), \
                patch.object(sys, "executable", str(self.box.root / "other-python")), \
                patch("subprocess.Popen") as start, self.assertRaises(SystemExit) as exit_code:
            start.return_value.wait.return_value = 7
            runpy.run_path(str(launcher), run_name="__main__")
        self.assertEqual(start.call_args.args[0][1:], ["-m", "contextbridge", *args])
        self.assertIsNone(start.call_args.kwargs["cwd"])
        self.assertEqual(exit_code.exception.code, 7)

    def test_sessions_plan_and_send(self):
        thread = self.box.codex_rollout()
        self.box.codex_turn(thread, "from the new command line", "yes")
        rows = json.loads(self.run_cli("sessions", "--json"))
        self.assertEqual(rows[0]["id"], thread)
        self.assertEqual(rows[0]["state"], "not_transferred")
        self.assertIn("new_session", self.run_cli("plan", thread[:13]))
        self.assertFalse(list(self.box.claude_home.glob("projects/*/*.jsonl")))
        self.assertIn("Add --yes", self.run_cli("send", thread[:13]))
        self.assertFalse(list(self.box.claude_home.glob("projects/*/*.jsonl")))
        self.assertIn("committed", self.run_cli("send", thread[:13], "--yes"))
        self.assertEqual(len(list(self.box.claude_home.glob("projects/*/*.jsonl"))), 1)
        self.assertIn("Up to date", self.run_cli("sessions"))
        self.assertEqual({s["state"] for s in json.loads(self.run_cli("sessions", "--json"))}, {"unchanged"})
        self.assertIn("new_session", self.run_cli("transfers"))
        self.assertIn(thread[:13], self.run_cli("show", thread[:13]))


if __name__ == "__main__":
    unittest.main()
