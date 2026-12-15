"""Tests for 0.2.0: status, stale asks, checklists, digest, cross-project list, reopen proof."""
import json
import os

from helpers import ProjectCase
from holdover import clock, ops, registry, report
from holdover.ledger import LedgerError

T0 = "2026-12-01T10:00:00Z"
LATER = "2026-12-06T10:00:00Z"  # five days on


class PinnedClock:
    def __init__(self, when):
        self.when = when

    def __enter__(self):
        self.old = os.environ.get("HOLDOVER_NOW")
        os.environ["HOLDOVER_NOW"] = self.when

    def __exit__(self, *exc):
        if self.old is None:
            os.environ.pop("HOLDOVER_NOW", None)
        else:
            os.environ["HOLDOVER_NOW"] = self.old


class ClockTests(ProjectCase):
    def test_since_and_age(self):
        current = clock.parse("2026-12-15T12:00:00.000000Z")
        self.assertEqual(clock.since("7d", current), clock.parse("2026-12-08T12:00:00Z"))
        self.assertEqual(clock.since("24h", current), clock.parse("2026-12-14T12:00:00Z"))
        self.assertEqual(clock.since("2026-12-01", current), clock.parse("2026-12-01T00:00:00Z"))
        with self.assertRaises(ValueError):
            clock.since("last tuesday", current)
        self.assertEqual(clock.age_text("2026-12-15T11:20:00Z", current), "40m")
        self.assertEqual(clock.age_text("2026-12-15T07:00:00Z", current), "5h")
        self.assertEqual(clock.age_text("2026-12-10T12:00:00Z", current), "5d")
        self.assertEqual(clock.age_text("bad", current), "?")

    def test_pinned_clock_stamps_events(self):
        with PinnedClock(T0):
            ask = ops.open_ask(self.settings(), "Pin me")
        self.assertTrue(ask.opened_at.startswith("2026-12-01T10:00:00"))

    def test_pin_alone_cannot_backdate_events(self):
        os.environ.pop("HOLDOVER_TEST_CLOCK", None)
        with PinnedClock("2020-01-01T00:00:00Z"):
            ask = ops.open_ask(self.settings(), "Not backdated")
        self.assertFalse(ask.opened_at.startswith("2020"))

    def test_since_rejects_absurd_and_future_windows(self):
        current = clock.parse("2026-12-15T12:00:00Z")
        for text in ("99999999999d", "2027-01-01"):
            with self.assertRaises(ValueError):
                clock.since(text, current)

    def test_verify_flags_backwards_timestamps(self):
        s = self.settings()
        with PinnedClock("2026-12-10T10:00:00Z"):
            ops.open_ask(s, "later")
        with PinnedClock("2026-12-01T10:00:00Z"):
            ops.open_ask(s, "backdated")
        done = self.cli("verify", ok=False)
        self.assertIn("earlier", done.stdout)


class ChecklistTests(ProjectCase):
    def setUp(self):
        super().setUp()
        self.s = self.settings()
        self.ask = ops.open_ask(self.s, "Build the report")
        
    def expect(self, *args):
        return self.cli("expect", "A-1", *args)

    def test_close_held_to_every_item(self):
        self.expect("--cmd", "ht exists out.txt", "--file", "out.txt")
        # Cited proof can't satisfy a checklist, even with --unverified.
        done = self.cli("close", "A-1", "--note", "trust me", "--unverified", ok=False)
        self.assertIn("checklist still needs", done.stderr)
        # A different passing command doesn't meet the cmd item.
        done = self.cli("close", "A-1", "--cmd", "ht ok", ok=False)
        self.assertIn("cmd: ht exists out.txt", done.stderr)
        (self.project / "out.txt").write_text("ok")
        # Meeting only one item still isn't enough.
        done = self.cli("close", "A-1", "--file", "out.txt", ok=False)
        self.assertIn("cmd: ht exists out.txt", done.stderr)
        self.cli("close", "A-1", "--cmd", "ht exists out.txt")
        ask = ops.ledger_for(self.s).state()["A-1"]
        self.assertEqual((ask.status, ask.verified), ("done", True))

    def test_newer_failure_beats_older_pass(self):
        self.expect("--cmd", "ht exists out.txt")
        (self.project / "out.txt").write_text("ok")
        self.cli("evidence", "A-1", "--cmd", "ht exists out.txt")
        (self.project / "out.txt").unlink()
        self.cli("evidence", "A-1", "--cmd", "ht exists out.txt", ok=None)
        done = self.cli("close", "A-1", ok=False)
        self.assertIn("latest check failed", done.stderr)

    def test_trailing_space_still_matches(self):
        self.expect("--cmd", "ht ok ")
        self.cli("close", "A-1", "--cmd", "ht ok")

    def test_redacted_lookalikes_do_not_meet_each_other(self):
        self.expect("--cmd", "deploy --token sk-ant-aaaaaaaaaaaaaaaaaaaaaaaaaaaa1")
        done = self.cli("close", "A-1", "--cmd", "deploy --token sk-ant-bbbbbbbbbbbbbbbbbbbbbbbbbbbb2 || ht ok",
                        ok=False)
        self.assertIn("checklist still needs", done.stderr)

    def test_checks_that_could_never_pass_are_refused(self):
        self.assertIn("folder", self.cli("expect", "A-1", "--file", ".", ok=False).stderr)
        self.assertIn("http", self.cli("expect", "A-1", "--url", "file:///etc/passwd", ok=False).stderr)

    def test_url_check_is_redacted(self):
        self.expect("--url", "https://example.com/hook?token=sk-ant-abcdefghijklmnopqrstuvwxyz0123")
        ask = ops.ledger_for(self.s).state()["A-1"]
        self.assertNotIn("sk-ant-abcdefghijklmnopqrstuvwxyz0123", json.dumps(ask.expects))

    def test_retype_to_question_cannot_skip_checklist(self):
        self.expect("--cmd", "pytest -q")
        done = self.cli("retype", "A-1", "question", "--reason", "it was only a question", ok=False)
        self.assertIn("checklist", done.stderr)

    def test_failed_item_keeps_it_open(self):
        self.expect("--cmd", "ht exists out.txt")
        done = self.cli("close", "A-1", "--cmd", "ht exists out.txt", ok=False)
        self.assertIn("exited 1", done.stderr)
        self.assertEqual(ops.ledger_for(self.s).state()["A-1"].status, "open")

    def test_unfetched_link_does_not_meet_link_item(self):
        self.expect("--url", "https://example.com/pr/1")
        done = self.cli("close", "A-1", "--url", "https://example.com/pr/1", "--unverified", ok=False)
        self.assertIn("link (fetched)", done.stderr)

    def test_replace_needs_reason_and_is_recorded(self):
        self.expect("--cmd", "pytest -q")
        done = self.cli("expect", "A-1", "--replace", "--cmd", "ht ok", ok=False)
        self.assertIn("needs --reason", done.stderr)
        self.cli("expect", "A-1", "--replace", "--reason", "the person dropped the tests", "--cmd", "ht ok")
        ask = ops.ledger_for(self.s).state()["A-1"]
        self.assertEqual([c["command"] for c in ask.expects], ["ht ok"])
        events = [e for e in ops.ledger_for(self.s).events() if e.get("event") == "expect"]
        self.assertEqual(events[-1]["reason"], "the person dropped the tests")
        self.assertIn("checklist replaced", self.cli("show", "A-1").stdout)
        self.assertIn("the person dropped the tests", self.cli("show", "A-1").stdout)
        self.assertIn("Checklists replaced:    1", self.cli("stats").stdout)

    def test_adding_twice_does_not_duplicate(self):
        self.expect("--cmd", "pytest -q")
        self.expect("--cmd", "pytest -q", "--cmd", "ruff check")
        self.assertEqual(len(ops.ledger_for(self.s).state()["A-1"].expects), 2)

    def test_expect_refuses_closed_asks_and_questions(self):
        ops.open_ask(self.s, "what is x?", kind="question")
        self.cli("expect", "A-2", "--cmd", "ht ok", ok=False)
        self.cli("close", "A-1", "--cmd", "ht ok")
        self.cli("expect", "A-1", "--cmd", "ht ok", ok=False)
        self.cli("expect", "A-1", ok=False)

    def test_expect_never_runs_the_command(self):
        marker = self.project / "ran.txt"
        self.expect("--cmd", f'ht touch "{marker}"')
        self.assertFalse(marker.exists())

    def test_show_and_status_print_checklist(self):
        self.expect("--cmd", "pytest -q")
        self.assertIn("[ ] cmd: pytest -q", self.cli("show", "A-1").stdout)
        self.assertIn("[ ] cmd: pytest -q", self.cli("status").stdout)

    def test_stop_reason_names_unmet_items(self):
        self.hook("prompt", {"hook_event_name": "UserPromptSubmit", "session_id": "s1",
                             "prompt": "Make the export page pass its tests"})
        self.cli("expect", "A-2", "--cmd", "pytest -q")
        out = self.hook("stop", {"hook_event_name": "Stop", "session_id": "s1", "stop_hook_active": False,
                                 "last_assistant_message": "All done."})
        self.assertEqual(out["decision"], "block")
        self.assertIn("A-2 also has a done-when checklist that isn't met yet", out["reason"])
        # The ledger's commands are not handed to the agent as something to paste and run.
        self.assertNotIn("pytest -q", out["reason"])

    def test_secrets_in_checks_are_redacted(self):
        self.expect("--cmd", "deploy --token sk-ant-abcdefghijklmnopqrstuvwxyz0123")
        ask = ops.ledger_for(self.s).state()["A-1"]
        self.assertNotIn("sk-ant-abcdefghijklmnopqrstuvwxyz0123", json.dumps(ask.expects))


class ReopenTests(ProjectCase):
    def test_old_proof_does_not_close_a_reopened_ask(self):
        s = self.settings()
        ops.open_ask(s, "Fix it")
        self.cli("close", "A-1", "--cmd", "ht ok")
        self.cli("reopen", "A-1", "--reason", "still broken")
        done = self.cli("close", "A-1", ok=False)
        self.assertIn("no proof yet", done.stderr)
        self.cli("close", "A-1", "--cmd", "ht ok")

    def test_reopen_with_checklist_needs_fresh_pass(self):
        s = self.settings()
        ops.open_ask(s, "Fix it")
        self.cli("expect", "A-1", "--cmd", "ht ok")
        self.cli("close", "A-1", "--cmd", "ht ok")
        self.cli("reopen", "A-1", "--reason", "regressed")
        self.cli("close", "A-1", "--note", "same as before", "--unverified", ok=False)
        self.cli("close", "A-1", "--cmd", "ht ok")

    def test_verify_checks_only_current_proof(self):
        s = self.settings()
        ops.open_ask(s, "Fix it")
        (self.project / "gone.txt").write_text("x")
        self.cli("close", "A-1", "--file", "gone.txt")
        self.cli("reopen", "A-1", "--reason", "redo")
        (self.project / "gone.txt").unlink()
        self.cli("close", "A-1", "--cmd", "ht ok")
        self.assertIn("still hold", self.cli("verify").stdout)


class NewestProofTests(ProjectCase):
    def test_pass_then_fail_without_checklist_stays_open(self):
        ops.open_ask(self.settings(), "Make out.txt")
        (self.project / "out.txt").write_text("ok")
        self.cli("evidence", "A-1", "--cmd", "ht exists out.txt")
        (self.project / "out.txt").unlink()
        self.cli("evidence", "A-1", "--cmd", "ht exists out.txt", ok=None)
        done = self.cli("close", "A-1", "--note", "it worked earlier", "--unverified", ok=False)
        self.assertIn("latest check failed", done.stderr)
        (self.project / "out.txt").write_text("ok")
        self.cli("close", "A-1", "--cmd", "ht exists out.txt")


class TamperTests(ProjectCase):
    def test_pinned_events_are_flagged_outside_tests(self):
        with PinnedClock("2026-12-01T10:00:00Z"):
            ops.open_ask(self.settings(), "pinned")
        self.assertIn("still hold", self.cli("verify").stdout)
        done = self.cli("verify", HOLDOVER_TEST_CLOCK="", ok=False)
        self.assertIn("pinned test clock", done.stdout)

    def test_future_timestamps_are_flagged(self):
        with PinnedClock("2031-01-01T00:00:00Z"):
            ops.open_ask(self.settings(), "from the future")
        self.assertIn("in the future", self.cli("verify", ok=False).stdout)

    def test_rerun_preview_reports_a_broken_chain_first(self):
        ops.open_ask(self.settings(), "x")
        self.cli("close", "A-1", "--cmd", "ht ok")
        ledger = self.project / ".holdover" / "ledger.jsonl"
        lines = ledger.read_text().splitlines()
        lines[0] = lines[0].replace('"x"', '"y"')
        ledger.write_text("\n".join(lines) + "\n")
        done = self.cli("verify", "--rerun", ok=False)
        self.assertIn("nothing was re-run", done.stdout)

    def test_control_characters_are_shown_escaped(self):
        ops.open_ask(self.settings(), "x")
        self.cli("close", "A-1", "--cmd", "ht ok \rspoofed")
        self.assertNotIn("\r", self.cli("show", "A-1").stdout)
        self.assertIn("\\r", self.cli("verify", "--rerun", ok=None).stdout + self.cli("show", "A-1").stdout)

    def test_hook_refuses_the_test_clock(self):
        out = self.hook("pre-tool", {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                                     "tool_input": {"command": "HOLDOVER_TEST_CLOCK=1 HOLDOVER_NOW=2030-01-01 holdover drop A-1"}})
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")


class StaleTests(ProjectCase):
    def setUp(self):
        super().setUp()
        with PinnedClock(T0):
            ops.open_ask(self.settings(), "Old ask", session="s0")
            ops.open_ask(self.settings(), "Parked ask", session="s0")
            ops.wait_ask(self.settings(), "A-2", "need a key")
        with PinnedClock("2026-12-05T10:00:00Z"):
            ops.open_ask(self.settings(), "Fresh ask", session="s0")

    def test_stale_list_and_days_flag(self):
        out = self.cli("stale", HOLDOVER_NOW=LATER).stdout
        self.assertIn("A-1", out)
        self.assertIn("A-2", out)
        self.assertNotIn("A-3", out)
        self.assertIn("No asks", self.cli("stale", "--days", "10", HOLDOVER_NOW=LATER).stdout)

    def test_activity_resets_staleness(self):
        with PinnedClock("2026-12-05T12:00:00Z"):
            ops.add_proofs(self.settings(), "A-1", [{"type": "note", "text": "progress", "ok": True}])
        ids = [a.id for a in report.stale_asks(self.settings_state(), 3, clock.parse(LATER))]
        self.assertEqual(ids, ["A-2"])

    def settings_state(self):
        return ops.ledger_for(self.settings()).state()

    def test_stale_days_zero_turns_it_off(self):
        (self.project / ".holdover" / "config.json").write_text(json.dumps({"stale_days": 0}))
        self.assertIn("off", self.cli("stale", HOLDOVER_NOW=LATER).stdout)
        out = self.hook("session-start", {"hook_event_name": "SessionStart", "session_id": "s9",
                                          "source": "startup"}, HOLDOVER_NOW=LATER)
        self.assertNotIn("no activity", out["hookSpecificOutput"]["additionalContext"])

    def start(self, when):
        out = self.hook("session-start", {"hook_event_name": "SessionStart", "session_id": "s9",
                                          "source": "startup"}, HOLDOVER_NOW=when)
        return out["hookSpecificOutput"]["additionalContext"]

    def test_session_start_nudges_once_with_ages(self):
        text = self.start(LATER)
        self.assertIn("(5d old, stale)", text)
        self.assertIn("(1d old)", text)
        self.assertIn("A-1, A-2 have had no activity for 3+ days", text)
        self.assertIn("Don't start work on them", text)
        # The next session the same day lists them but doesn't ask again.
        again = self.start("2026-12-06T15:00:00Z")
        self.assertIn("stale)", again)
        self.assertNotIn("no activity for", again)
        # A nudge isn't activity: the asks stay stale.
        self.assertIn("A-1", self.cli("stale", HOLDOVER_NOW="2026-12-06T15:00:00Z").stdout)
        # One stale period later it comes back.
        self.assertIn("have had no activity", self.start("2026-12-09T11:00:00Z"))

    def test_nudges_are_capped_per_session(self):
        with PinnedClock(T0):
            for n in range(8):
                ops.open_ask(self.settings(), f"old {n}")
        text = self.start(LATER)
        named = text.split(" have had no activity")[0].splitlines()[-1]
        self.assertEqual(len(named.split(", ")), 5)
        self.assertIn("have had no activity", self.start("2026-12-06T12:00:00Z"))

    def test_nudged_asks_are_listed_even_past_the_limit(self):
        (self.project / ".holdover" / "config.json").write_text(json.dumps({"inject_limit": 1}))
        text = self.start(LATER)
        self.assertIn("A-1", text.split("have had")[0])
        self.assertIn("- A-1", text)

    def test_nudge_can_be_turned_off(self):
        (self.project / ".holdover" / "config.json").write_text(json.dumps({"nudge_stale": False}))
        out = self.hook("session-start", {"hook_event_name": "SessionStart", "session_id": "s9",
                                          "source": "startup"}, HOLDOVER_NOW=LATER)
        text = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn("stale)", text)
        self.assertNotIn("no activity for", text)

    def test_status_screen(self):
        out = self.cli("status", HOLDOVER_NOW=LATER).stdout
        self.assertIn("Open 2 · Waiting 1 · Stale 2", out)
        self.assertIn("Stale (no activity for 3+ days):", out)
        self.assertIn("A-3", out.split("Open:")[1])
        # status is the default command
        self.assertEqual(self.cli(HOLDOVER_NOW=LATER).stdout, out)
        data = json.loads(self.cli("status", "--json", HOLDOVER_NOW=LATER).stdout)
        self.assertEqual(data["stale"], ["A-1", "A-2"])
        self.assertEqual([a["id"] for a in data["open"]], ["A-1", "A-3"])
        self.assertEqual([a["id"] for a in data["waiting"]], ["A-2"])

    def test_stale_json_and_zero_days(self):
        self.assertEqual(json.loads(self.cli("stale", "--json", "--days", "0").stdout), [])
        self.assertIn("--days 0", self.cli("stale", "--days", "0").stdout)
        self.cli("stale", "--days", "-1", ok=False)


class EmptyStatusTests(ProjectCase):
    def test_status_on_empty_project(self):
        self.assertIn("Nothing logged yet", self.cli("status").stdout)
        self.assertIn("No projects listed", self.cli("projects").stdout)


class DigestTests(ProjectCase):
    def test_digest_window(self):
        s = self.settings()
        with PinnedClock("2026-11-01T10:00:00Z"):
            ops.open_ask(s, "Ancient ask")
            ops.close_ask(s, "A-1", ops.build_proofs(s, cmds=["ht ok"]))
        with PinnedClock("2026-12-10T10:00:00Z"):
            ops.open_ask(s, "Proved ask")
            ops.close_ask(s, "A-2", ops.build_proofs(s, cmds=["ht ok"]))
            ops.open_ask(s, "Cited ask")
            ops.close_ask(s, "A-3", ops.build_proofs(s, notes=["did it"]), allow_unverified=True)
            ops.open_ask(s, "Dropped ask")
            ops.drop_ask(s, "A-4", "not needed")
            ops.open_ask(s, "Open ask")
            ops.open_ask(s, "what is it?", kind="question")
            ops.answer_question(s, "A-6", "it is a thing")
        out = self.cli("digest", "--since", "7d", HOLDOVER_NOW="2026-12-12T10:00:00Z").stdout
        self.assertIn("4 asked, 2 done (50% with proof), 1 dropped, 1 open", out)
        self.assertIn("**A-2** Proved ask (`ht ok` passed)", out)
        self.assertIn("## Done without verified proof", out)
        self.assertIn("**A-4** Dropped ask (not needed)", out)
        self.assertIn("Questions answered: 1", out)
        self.assertNotIn("Ancient", out)
        data = json.loads(self.cli("digest", "--since", "2026-12-01", "--json",
                                   HOLDOVER_NOW="2026-12-12T10:00:00Z").stdout)
        self.assertEqual([a["id"] for a in data["done_verified"]], ["A-2"])
        self.cli("digest", "--since", "someday", ok=False)


class ProjectsTests(ProjectCase):
    def test_first_ask_registers_project_once(self):
        s = self.settings()
        ops.open_ask(s, "one")
        ops.open_ask(s, "two")
        entries = registry.load()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["project"], str(self.project))

    def test_register_off(self):
        (self.project / ".holdover").mkdir()
        (self.project / ".holdover" / "config.json").write_text(json.dumps({"register": False}))
        ops.open_ask(self.settings(), "one")
        self.assertEqual(registry.load(), [])

    def test_summary_across_projects_and_prune(self):
        ops.open_ask(self.settings(), "here")
        other = self.project / "other"
        (other / ".holdover").mkdir(parents=True)
        from holdover.ledger import Ledger
        with Ledger(other / ".holdover" / "ledger.jsonl").transaction() as txn:
            txn.append({"event": "open", "id": "A-1", "text": "there", "kind": "task"})
            txn.append({"event": "open", "id": "A-2", "text": "there too", "kind": "task"})
        out = self.cli("projects", "--scan", str(self.project)).stdout
        self.assertIn("1 new", out)
        json.loads(self.cli("projects", "--scan", str(self.project), "--json").stdout)
        self.cli("projects", "--scan", str(self.project / "nope"), ok=False)
        rows = {r["name"]: r for r in json.loads(self.cli("projects", "--json").stdout)}
        self.assertEqual(rows["other"]["open"], 2)
        self.assertEqual(rows[self.project.name]["open"], 1)
        (other / ".holdover" / "ledger.jsonl").unlink()
        self.assertIn("ledger missing", self.cli("projects").stdout)
        self.assertIn("Forgot 1", self.cli("projects", "--prune").stdout)
        self.assertEqual(len(registry.load()), 1)

    def test_broken_registry_file_is_set_aside(self):
        self.home.mkdir(parents=True)
        (self.home / "projects.json").write_text("{not json")
        self.assertEqual(registry.load(), [])
        self.assertIn("can't be read", self.cli("projects", ok=False).stderr)
        ops.open_ask(self.settings(), "still works")
        self.assertEqual(len(registry.load()), 1)
        self.assertEqual(len(list(self.home.glob("projects.json.bad-*"))), 1)

    def test_wrong_shape_registry_is_reported(self):
        self.home.mkdir(parents=True)
        (self.home / "projects.json").write_text(json.dumps({"ledgers": 5}))
        self.assertIn("isn't a Holdover project list", self.cli("projects", ok=False).stderr)

    def test_registry_opt_out_everywhere(self):
        os.environ["HOLDOVER_NO_REGISTRY"] = "1"
        ops.open_ask(self.settings(), "one")
        self.assertFalse((self.home / "projects.json").exists())

    def test_add_reports_listed(self):
        ops.open_ask(self.settings(), "one")
        self.assertIn("Already listed", self.cli("projects", "--add").stdout)

    def test_broken_neighbour_does_not_hide_others(self):
        ops.open_ask(self.settings(), "here")
        other = self.project / "other" / ".holdover"
        other.mkdir(parents=True)
        (other / "ledger.jsonl").write_bytes(b"\xff\xfe not a ledger\n")
        (other / "config.json").write_text(json.dumps({"stale_days": "three"}))
        self.cli("projects", "--scan", str(self.project))
        out = self.cli("projects").stdout
        self.assertIn(self.project.name, out)

    def test_default_home_is_not_a_project_marker(self):
        fake_home = self.project / "fakehome"
        fake_home.mkdir()
        os.environ.pop("HOLDOVER_HOME")
        os.environ["XDG_CONFIG_HOME"] = str(fake_home / ".config")
        old_appdata = os.environ.get("APPDATA")
        self.addCleanup(lambda: os.environ.__setitem__("APPDATA", old_appdata) if old_appdata is not None
                        else os.environ.pop("APPDATA", None))
        os.environ["APPDATA"] = str(fake_home / "AppData")
        expected = fake_home / ("AppData" if os.name == "nt" else ".config") / "holdover"
        self.assertEqual(registry.home(), expected)
        # An empty .holdover folder (say, an old registry in a home folder) doesn't make a project.
        (fake_home / ".holdover").mkdir()
        sub = fake_home / "newproj"
        sub.mkdir()
        from holdover import config as cfg
        self.assertNotEqual(cfg.find_project_dir(sub), fake_home)

    def test_scan_skips_dependency_folders(self):
        hidden = self.project / "node_modules" / "pkg" / ".holdover"
        hidden.mkdir(parents=True)
        (hidden / "ledger.jsonl").write_text("")
        self.assertEqual(registry.scan(self.project), [])

    def test_scan_skips_linked_ledgers(self):
        real = self.project / "real" / ".holdover"
        real.mkdir(parents=True)
        (real / "ledger.jsonl").write_text("")
        link = self.project / "linked" / ".holdover"
        link.mkdir(parents=True)
        try:
            (link / "ledger.jsonl").symlink_to(real / "ledger.jsonl")
        except (OSError, NotImplementedError):
            self.skipTest("this system can't make symlinks (Windows without Developer Mode)")
        self.assertEqual([str(p) for _, p in registry.scan(self.project)], [str(self.project / "real")])


class RobustnessTests(ProjectCase):
    def test_out_of_range_numbers_fall_back(self):
        (self.project / ".holdover").mkdir()
        (self.project / ".holdover" / "config.json").write_text(
            '{"stale_days": 1e400, "max_blocks": 0, "inject_limit": 0, "cmd_timeout": 2.5}')
        s = self.settings()
        self.assertEqual((s["stale_days"], s["max_blocks"], s["inject_limit"], s["cmd_timeout"]), (3, 2, 15, 300))
        self.assertIn("Nothing logged", self.cli("status").stdout)

    def test_fractional_stale_days_allowed(self):
        (self.project / ".holdover").mkdir()
        (self.project / ".holdover" / "config.json").write_text(json.dumps({"stale_days": 1.5}))
        self.assertEqual(self.settings()["stale_days"], 1.5)

    def test_deeply_nested_line_is_skipped(self):
        ops.open_ask(self.settings(), "fine")
        with open(self.project / ".holdover" / "ledger.jsonl", "a") as fh:
            fh.write("[" * 100000 + "]" * 100000 + "\n")
        self.assertIn("A-1", self.cli("list").stdout)
        self.assertIn("RecursionError", self.cli("verify", ok=False).stdout)

    def test_stray_ledger_above_the_repo_is_ignored(self):
        from holdover import config as cfg
        os.environ.pop("CLAUDE_PROJECT_DIR")
        (self.project / ".holdover").mkdir()
        (self.project / ".holdover" / "ledger.jsonl").write_text("")
        repo = self.project / "repo"
        (repo / ".git").mkdir(parents=True)
        self.assertEqual(cfg.find_project_dir(repo), repo)

    def test_bad_config_types_fall_back(self):
        (self.project / ".holdover").mkdir()
        (self.project / ".holdover" / "config.json").write_text(
            json.dumps({"stale_days": "3 days", "inject_limit": None, "gate": "yes", "skip_patterns": 4}))
        s = self.settings()
        self.assertEqual((s["stale_days"], s["inject_limit"], s["gate"]), (3, 15, True))
        ops.open_ask(s, "still works")
        self.assertIn("Open 1", self.cli("status").stdout)

    def test_hooks_fail_open_on_garbage_ledger_values(self):
        from holdover.ledger import Ledger
        with Ledger(self.project / ".holdover" / "ledger.jsonl").transaction() as txn:
            txn.append({"event": "open", "id": "A-1", "text": 5, "kind": "task"})
            txn.append({"event": "evidence", "id": "A-1", "proof": "not a dict"})
            txn.append({"event": "expect", "id": "A-1", "checks": [{"type": "cmd"}, 7]})
            txn.append({"event": "open", "id": ["x"], "text": "bad id"})
        out = self.hook("session-start", {"hook_event_name": "SessionStart", "session_id": "s", "source": "startup"})
        self.assertIn("A-1", out["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(ops.ledger_for(self.settings()).state()["A-1"].expects, [])
