import json
import re
import unittest

from helpers import ProjectCase
from holdover import ops


class HookTests(ProjectCase):
    def prompt(self, text, session="s1"):
        return self.hook("prompt", {"hook_event_name": "UserPromptSubmit", "session_id": session, "prompt": text})

    def stop(self, message="", session="s1", **extra):
        payload = {"hook_event_name": "Stop", "session_id": session, "stop_hook_active": False,
                   "last_assistant_message": message}
        payload.update(extra)
        return self.hook("stop", payload)

    def test_prompt_logs_task_and_injects_context(self):
        out = self.prompt("Add a --json flag to the export command")
        ctx = out["hookSpecificOutput"]
        self.assertEqual(ctx["hookEventName"], "UserPromptSubmit")
        self.assertIn("A-1", ctx["additionalContext"])
        ask = ops.ledger_for(self.settings()).state()["A-1"]
        self.assertEqual((ask.kind, ask.session, ask.status), ("task", "s1", "open"))

    def test_acks_and_machine_messages_are_ignored(self):
        self.assertIsNone(self.prompt("thanks!"))
        self.assertIsNone(self.prompt("<task-notification><status>completed</status></task-notification>"))
        self.assertEqual(ops.ledger_for(self.settings()).state(), {})

    def test_stop_blocks_then_lets_go(self):
        self.prompt("Fix the flaky upload test")
        first = self.stop("All done, the test is fixed.")
        self.assertEqual(first["decision"], "block")
        self.assertIn("A-1", first["reason"])
        self.assertIn("said this is done", first["reason"])
        second = self.stop("Done.")
        self.assertEqual(second["decision"], "block")
        third = self.stop("Done.")
        self.assertNotIn("decision", third)
        self.assertIn("still open", third["systemMessage"])
        numbers = __import__("holdover.report", fromlist=["stats"]).stats(
            ops.ledger_for(self.settings()).state(), ops.ledger_for(self.settings()).events())
        self.assertEqual(numbers["stops_blocked"], 2)
        self.assertEqual(numbers["gate_overrides"], 1)
        self.assertGreaterEqual(numbers["done_claims_caught"], 1)

    def test_hard_cap_per_prompt(self):
        self.prompt("Fix the flaky upload test")
        s = self.settings()
        # Agent keeps adding notes (resets the streak) but never closes.
        decisions = []
        for _ in range(8):
            out = self.stop("still working")
            decisions.append("block" if out and out.get("decision") == "block" else "let-go")
            if decisions[-1] == "let-go":
                break
            ops.add_proofs(s, "A-1", ops.build_proofs(s, notes=["progress"]), session="s1")
        self.assertEqual(decisions[-1], "let-go")
        self.assertLessEqual(decisions.count("block"), 3 * int(s["max_blocks"]))

    def test_stop_allows_after_real_close(self):
        self.prompt("Make the tests pass")
        ops.close_ask(self.settings(), "A-1", ops.build_proofs(self.settings(), cmds=["ht ok"]), session="s1")
        self.assertIsNone(self.stop("Done, tests pass."))

    def test_stop_ignores_other_sessions_asks(self):
        self.prompt("Fix the flaky upload test", session="other")
        self.assertIsNone(self.stop("bye", session="s1"))

    def test_stop_waits_for_background_work(self):
        self.prompt("Run the long migration")
        out = self.stop("Started it in the background.",
                        background_tasks=[{"id": "b1", "type": "shell", "status": "running"}])
        self.assertIsNone(out)
        self.assertIsNone(self.stop("Checking back later.", session_crons=[{"id": "c1"}]))

    def test_questions_are_answered_by_the_reply(self):
        self.prompt("what does the retry helper do?")
        self.assertIsNone(self.stop("It retries three times with backoff."))
        ask = ops.ledger_for(self.settings()).state()["A-1"]
        self.assertEqual(ask.status, "done")
        self.assertEqual(ask.reason, "answered")

    def test_session_start_lists_open_asks(self):
        self.prompt("Fix the flaky upload test", session="old")
        out = self.hook("session-start", {"hook_event_name": "SessionStart", "session_id": "new",
                                          "source": "startup"})
        text = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn("A-1", text)
        self.assertIn("flaky upload", text)

    def test_session_start_quiet_when_nothing_open(self):
        self.assertIsNone(self.hook("session-start", {"session_id": "new", "source": "startup"}))

    def test_pre_tool_guards_the_ledger(self):
        ledger = str(self.project / ".holdover" / "ledger.jsonl")
        denied = self.hook("pre-tool", {"tool_name": "Edit", "tool_input": {"file_path": ledger}})
        self.assertEqual(denied["hookSpecificOutput"]["permissionDecision"], "deny")
        denied = self.hook("pre-tool", {"tool_name": "Bash",
                                        "tool_input": {"command": "echo {} >> .holdover/ledger.jsonl"}})
        self.assertEqual(denied["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIsNone(self.hook("pre-tool", {"tool_name": "Bash",
                                                 "tool_input": {"command": "cat .holdover/ledger.jsonl 2>/dev/null"}}))
        self.assertIsNone(self.hook("pre-tool", {"tool_name": "Edit",
                                                 "tool_input": {"file_path": str(self.project / "app.py")}}))
        self.assertIsNone(self.hook("pre-tool", {"tool_name": "Bash", "tool_input": {"command": "rm -rf build"}}))
        for command in ("python3 -c \"open('.holdover/ledger.jsonl','a').write('x')\"",
                        "git checkout -- .holdover/ledger.jsonl",
                        "cp /tmp/x .holdover/ledger.jsonl"):
            with self.subTest(command=command):
                out = self.hook("pre-tool", {"tool_name": "Bash", "tool_input": {"command": command}})
                self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIsNone(self.hook("pre-tool", {"tool_name": "Bash",
                                                 "tool_input": {"command": "cat .holdover/ledger.jsonl | jq . > /tmp/x"}}))

    def test_custom_ledger_path_only_guards_its_files(self):
        custom = str(self.project / "asks.jsonl")
        out = self.hook("pre-tool", {"tool_name": "Write", "tool_input": {"file_path": str(self.project / "app.py")}},
                        HOLDOVER_LEDGER=custom)
        self.assertIsNone(out)
        out = self.hook("pre-tool", {"tool_name": "Write", "tool_input": {"file_path": custom}},
                        HOLDOVER_LEDGER=custom)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_non_ascii_prompt_is_logged(self):
        self.hook("prompt", {"session_id": "s1", "prompt": "Árbol: añade soporte 🌳"}, PYTHONIOENCODING="cp1252")
        self.assertIn("Árbol", ops.ledger_for(self.settings()).state()["A-1"].text)

    def test_disabled_and_broken_input_fail_open(self):
        out = self.hook("prompt", {"session_id": "s1", "prompt": "Add a feature"}, HOLDOVER_DISABLE="1")
        self.assertIsNone(out)
        import subprocess, sys
        from helpers import ROOT
        done = subprocess.run([sys.executable, str(ROOT / "hooks" / "run.py"), "stop"], input="not json",
                              capture_output=True, text=True, env=self.env())
        self.assertEqual(done.returncode, 0)
        self.assertEqual(done.stdout.strip(), "")


class CliTests(ProjectCase):
    def test_full_flow(self):
        self.cli("init")
        self.assertIn("A-1", self.cli("add", "Write the changelog").stdout)
        self.cli("add", "--kind", "question", "Which Python versions do we support?")
        closed = self.cli("close", "A-1", "--cmd", "ht ok")
        self.assertIn("A-1", closed.stdout)
        failing = self.cli("close", "2", "--cmd", "ht fail", ok=False)
        self.assertNotEqual(failing.returncode, 0)
        self.cli("drop", "A-2", "--reason", "answered in chat")
        listing = self.cli("list", "--all", "--json")
        rows = json.loads(listing.stdout)
        self.assertEqual({r["id"]: r["status"] for r in rows}, {"A-1": "done", "A-2": "dropped"})
        shown = self.cli("show", "A-1").stdout
        self.assertIn("ht ok", shown)
        stats = json.loads(self.cli("stats", "--json").stdout)
        self.assertEqual(stats["done_verified"], 1)
        preview = self.cli("verify", "--rerun", ok=False)
        self.assertIn('A-1: "ht ok"', preview.stdout)
        code = re.search(r"--yes ([0-9a-f]{8})", preview.stdout).group(1)
        wrong = self.cli("verify", "--rerun", "--yes", "00000000", ok=False)
        self.assertIn("doesn't match", wrong.stdout)
        verified = self.cli("verify", "--rerun", "--yes", code).stdout
        self.assertIn("intact", verified)
        export = self.cli("export").stdout
        self.assertIn("| A-1 |", export)

    def test_close_refuses_closed_ask_without_running_command(self):
        self.cli("add", "x")
        self.cli("close", "A-1", "--cmd", "ht ok")
        marker = self.project / "ran.txt"
        out = self.cli("close", "A-1", "--cmd", f'ht touch "{marker}"', ok=False)
        self.assertFalse(marker.exists())
        self.assertIn("already", out.stdout + out.stderr)

    def test_verify_flags_tampering(self):
        self.cli("add", "one")
        self.cli("add", "two")
        ledger = self.project / ".holdover" / "ledger.jsonl"
        lines = ledger.read_text().splitlines()
        ledger.write_text(lines[1] + "\n")
        out = self.cli("verify", ok=False)
        self.assertNotEqual(out.returncode, 0)

    def test_rerun_never_runs_without_yes(self):
        self.cli("add", "x")
        marker = self.project / "planted.txt"
        self.cli("close", "A-1", "--cmd", f'ht touch "{marker}"')
        marker.unlink()
        self.cli("verify", "--rerun", ok=False)
        self.assertFalse(marker.exists())

    def test_list_owner_filter(self):
        self.cli("add", "mine", HOLDOVER_SESSION="s1")
        self.cli("add", "theirs", HOLDOVER_SESSION="s2")
        rows = json.loads(self.cli("list", "--json", "--owner", "s1").stdout)
        self.assertEqual([r["id"] for r in rows], ["A-1"])

    def test_unicode_ask_round_trips(self):
        self.cli("add", "Árbol 🌳 ünïcode", PYTHONIOENCODING="ascii")
        self.assertIn("Árbol", self.cli("show", "A-1").stdout)

    def test_unknown_id(self):
        out = self.cli("close", "A-42", "--cmd", "ht ok", ok=False)
        self.assertIn("A-42", out.stdout + out.stderr)


if __name__ == "__main__":
    unittest.main()
