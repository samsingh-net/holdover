import json
import threading
import unittest

from helpers import ProjectCase
from holdover import ops
from holdover.ledger import Ledger, LedgerError, normalize_id
from holdover import evidence as ev


class LedgerTests(ProjectCase):
    def test_ids_and_replay(self):
        s = self.settings()
        a = ops.open_ask(s, "Add retries", session="s1")
        b = ops.open_ask(s, "what is X?", kind="question", session="s1")
        self.assertEqual((a.id, b.id), ("A-1", "A-2"))
        state = ops.ledger_for(s).state()
        self.assertEqual(state["A-1"].status, "open")
        self.assertEqual(state["A-2"].kind, "question")

    def test_normalize_id(self):
        for raw in ("3", "a3", "A-3", " a-3 "):
            self.assertEqual(normalize_id(raw), "A-3")

    def test_chain_detects_edits_and_deletions(self):
        s = self.settings()
        for text in ("one", "two", "three"):
            ops.open_ask(s, text, session="s1")
        ledger = ops.ledger_for(s)
        self.assertEqual(ledger.verify_chain(), [])
        lines = ledger.path.read_text().splitlines()
        edited = json.loads(lines[1]); edited["text"] = "TWO (edited)"
        ledger.path.write_text("\n".join([lines[0], json.dumps(edited), lines[2]]) + "\n")
        self.assertTrue(ledger.verify_chain())
        ledger.path.write_text("\n".join([lines[0], lines[2]]) + "\n")
        self.assertTrue(ledger.verify_chain())

    def test_bad_lines_are_reported_not_fatal(self):
        s = self.settings()
        ops.open_ask(s, "one", session="s1")
        ledger = ops.ledger_for(s)
        with ledger.path.open("a") as fh:
            fh.write("{not json\n")
        result = ledger.read()
        self.assertEqual(len(result.events), 1)
        self.assertEqual(len(result.bad_lines), 1)

    def test_concurrent_writers_keep_chain_intact(self):
        s = self.settings()
        errors = []

        def worker(n):
            try:
                for i in range(15):
                    ops.open_ask(s, f"w{n} ask {i}", session=f"s{n}")
            except Exception as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        ledger = ops.ledger_for(s)
        self.assertEqual(ledger.verify_chain(), [])
        state = ledger.state()
        self.assertEqual(len(state), 60)
        self.assertEqual(sorted(state, key=lambda i: int(i[2:]))[-1], "A-60")

    def test_secrets_are_redacted_and_long_text_clipped(self):
        s = self.settings()
        ask = ops.open_ask(s, "deploy with token ghp_" + "x" * 36 + " " + "y" * 3000, session="s1")
        self.assertNotIn("ghp_", ask.text)
        self.assertLessEqual(len(ask.text), int(s["max_ask_chars"]) + 5)
        self.assertNotIn("ghp_", ops.ledger_for(s).path.read_text())


class RobustnessTests(ProjectCase):
    def test_partial_last_line_does_not_swallow_next_event(self):
        s = self.settings()
        ops.open_ask(s, "one", session="s1")
        ledger = ops.ledger_for(s)
        with ledger.path.open("a") as fh:
            fh.write('{"event":"op')  # hook killed mid-write
        ops.open_ask(s, "two", session="s1")
        self.assertEqual(sorted(ledger.state()), ["A-1", "A-2"])
        self.assertEqual(len(ledger.read().bad_lines), 1)

    def test_holdover_folder_is_gitignored_once(self):
        s = self.settings()
        ops.open_ask(s, "one")
        ignore = self.project / ".holdover" / ".gitignore"
        self.assertIn("*", ignore.read_text())
        ignore.unlink()  # person opts in to committing the ledger
        ops.open_ask(s, "two")
        self.assertFalse(ignore.exists())

    def test_bad_url_is_a_failed_proof_not_a_crash(self):
        for url in ("http://exa mple.com/", "http://[::1"):
            proof = ev.check_url(url, fetch=True, timeout=2)
            self.assertFalse(proof["ok"])

    def test_timeout_kills_child_processes(self):
        proof = ev.run_command("ht sleep 30 & ht sleep 30", self.project, 1)
        self.assertTrue(proof["timed_out"])
        self.assertLess(proof["seconds"], 10)


class CloseTests(ProjectCase):
    def test_passing_command_verifies(self):
        s = self.settings()
        ops.open_ask(s, "make tests pass", session="s1")
        ask = ops.close_ask(s, "A-1", ops.build_proofs(s, cmds=["ht ok"]), session="s1")
        self.assertEqual(ask.status, "done")
        self.assertTrue(ask.verified)

    def test_failing_command_keeps_ask_open_and_records_attempt(self):
        s = self.settings()
        ops.open_ask(s, "make tests pass", session="s1")
        with self.assertRaises(LedgerError) as caught:
            ops.close_ask(s, "A-1", ops.build_proofs(s, cmds=["ht exit 3"]), session="s1")
        self.assertIn("exit 3", str(caught.exception))
        ask = ops.ledger_for(s).state()["A-1"]
        self.assertEqual(ask.status, "open")
        self.assertEqual(len(ask.evidence), 1)
        self.assertFalse(ask.evidence[0]["ok"])

    def test_any_failing_proof_blocks_close(self):
        s = self.settings()
        ops.open_ask(s, "x", session="s1")
        with self.assertRaises(LedgerError):
            ops.close_ask(s, "A-1", ops.build_proofs(s, cmds=["ht ok", "ht fail"]), session="s1")

    def test_note_needs_unverified_flag(self):
        s = self.settings()
        ops.open_ask(s, "talk to legal", session="s1")
        with self.assertRaises(LedgerError):
            ops.close_ask(s, "A-1", ops.build_proofs(s, notes=["emailed them"]), session="s1")
        ask = ops.close_ask(s, "A-1", [], session="s1", allow_unverified=True, reason="emailed them")
        self.assertEqual(ask.status, "done")
        self.assertFalse(ask.verified)

    def test_unverified_can_be_switched_off(self):
        (self.project / ".holdover").mkdir()
        (self.project / ".holdover" / "config.json").write_text('{"allow_unverified": false}')
        s = self.settings()
        ops.open_ask(s, "x", session="s1")
        ops.add_proofs(s, "A-1", ops.build_proofs(s, notes=["did it"]), session="s1")
        with self.assertRaises(LedgerError):
            ops.close_ask(s, "A-1", [], session="s1", allow_unverified=True)

    def test_file_proof(self):
        s = self.settings()
        (self.project / "out.txt").write_text("hello")
        (self.project / "empty").mkdir()
        ops.open_ask(s, "write out.txt", session="s1")
        self.assertFalse(ev.check_file("missing.txt", self.project)["ok"])
        self.assertFalse(ev.check_file("empty", self.project)["ok"])
        folder = ev.check_file(".", self.project)
        self.assertTrue(folder["ok"])
        self.assertFalse(folder["verified"])  # a folder is cited, never verified
        ask = ops.close_ask(s, "A-1", ops.build_proofs(s, files=["out.txt"]), session="s1")
        self.assertTrue(ask.verified)
        self.assertEqual(len(ask.evidence[0]["sha256"]), 64)

    def test_url_without_fetch_is_only_cited(self):
        proof = ev.check_url("https://example.com/pr/1", fetch=False)
        self.assertTrue(proof["ok"])
        self.assertFalse(proof["verified"])
        self.assertFalse(ev.check_url("ftp://nope", fetch=False)["ok"])

    def test_command_output_is_redacted(self):
        proof = ev.run_command("echo token=supersecretvalue123", self.project, 30)
        self.assertNotIn("supersecretvalue123", json.dumps(proof))

    def test_command_timeout(self):
        proof = ev.run_command("ht sleep 5", self.project, 1)
        self.assertTrue(proof["timed_out"])
        self.assertFalse(proof["ok"])

    def test_closed_ask_cannot_close_again(self):
        s = self.settings()
        ops.open_ask(s, "x", session="s1")
        ops.close_ask(s, "A-1", ops.build_proofs(s, cmds=["ht ok"]), session="s1")
        with self.assertRaises(LedgerError):
            ops.close_ask(s, "A-1", ops.build_proofs(s, cmds=["ht ok"]), session="s1")


class TransitionTests(ProjectCase):
    def test_wait_drop_reopen_need_reasons(self):
        s = self.settings()
        ops.open_ask(s, "x", session="s1")
        with self.assertRaises(LedgerError):
            ops.wait_ask(s, "A-1", "")
        self.assertEqual(ops.wait_ask(s, "A-1", "needs the person's key").status, "waiting")
        self.assertEqual(ops.drop_ask(s, "A-1", "no longer needed").status, "dropped")
        self.assertEqual(ops.reopen_ask(s, "A-1", "needed after all").status, "open")
        history = [h["event"] for h in ops.ledger_for(s).state()["A-1"].history]
        self.assertEqual(history[-3:], ["wait", "drop", "reopen"])

    def test_claim_moves_ownership(self):
        s = self.settings()
        ops.open_ask(s, "x", session="s1")
        ask = ops.claim_ask(s, "A-1", "s2")
        self.assertTrue(ask.belongs_to("s2"))
        with self.assertRaises(LedgerError):
            ops.claim_ask(s, "A-1", None)

    def test_retype_and_answer(self):
        s = self.settings()
        ops.open_ask(s, "is it fast?", kind="question", session="s1")
        ops.retype_ask(s, "A-1", "task")
        self.assertEqual(ops.ledger_for(s).state()["A-1"].kind, "task")
        with self.assertRaises(LedgerError):
            ops.retype_ask(s, "A-1", "question")  # would let the next reply close a task
        ops.retype_ask(s, "A-1", "question", reason="it really was just a question")
        ask = ops.answer_question(s, "A-1", "Yes, p95 is 40 ms.", session="s1")
        self.assertEqual(ask.status, "done")
        self.assertEqual(ask.evidence[-1]["type"], "reply")

    def test_parent_must_exist(self):
        s = self.settings()
        with self.assertRaises(LedgerError):
            ops.open_ask(s, "child", parent="A-9")
        ops.open_ask(s, "parent")
        self.assertEqual(ops.open_ask(s, "child", parent="1").parent, "A-1")


class GateCountTests(ProjectCase):
    def test_streak_resets_on_other_activity(self):
        s = self.settings()
        ops.open_ask(s, "x", session="s1")
        ops.record_gate(s, "s1", "block", ["A-1"], False)
        ops.record_gate(s, "s1", "block", ["A-1"], False)
        ops.record_gate(s, "s2", "block", ["A-9"], False)
        events = ops.ledger_for(s).events()
        self.assertEqual(ops.gate_streak(events, "s1"), 2)
        ops.add_proofs(s, "A-1", ops.build_proofs(s, notes=["progress"]), session="s1")
        self.assertEqual(ops.gate_streak(ops.ledger_for(s).events(), "s1"), 0)
        self.assertEqual(ops.blocks_since_prompt(ops.ledger_for(s).events(), "s1"), 2)
        ops.open_ask(s, "new ask", session="s1")
        self.assertEqual(ops.blocks_since_prompt(ops.ledger_for(s).events(), "s1"), 0)


if __name__ == "__main__":
    unittest.main()
