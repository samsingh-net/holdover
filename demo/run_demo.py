#!/usr/bin/env python3
"""Replay two Claude Code sessions through Holdover' real hooks and CLI.

Claude Code runs each hook as `python3 hooks/run.py <event>` with a JSON
payload on stdin. This script does exactly that, in a throwaway project,
so you can watch what the agent and the person would see without
spending any model usage.

    python3 demo/run_demo.py
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# The proof command the demo's Claude runs: the usual Python launcher on each system.
PY = "python" if os.name == "nt" else "python3"
TESTS = f"{PY} -m unittest -q"
RUN = [sys.executable, str(ROOT / "hooks" / "run.py")]
CLI = [sys.executable, str(ROOT / "bin" / "holdover")]


def banner(text: str) -> None:
    print(f"\n=== {text} ===")


def hook(project: Path, event: str, payload: dict) -> None:
    payload = {"cwd": str(project), **payload}
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(project), "CLAUDE_PLUGIN_ROOT": str(ROOT)}
    done = subprocess.run(RUN + [event], input=json.dumps(payload), capture_output=True, encoding="utf-8",
                          errors="replace", env=env)
    out = done.stdout.strip()
    if not out:
        print(f"[{event} hook] (no output: the session carries on normally)")
        return
    data = json.loads(out)
    if data.get("decision") == "block":
        print(f"[{event} hook] BLOCKED the stop. Claude is told:")
        print(textwrap.indent(data["reason"], "    "))
    elif "systemMessage" in data:
        print(f"[{event} hook] let the session stop, and warned the person:")
        print(textwrap.indent(data["systemMessage"], "    "))
    elif "hookSpecificOutput" in data:
        spec = data["hookSpecificOutput"]
        if "additionalContext" in spec:
            print(f"[{event} hook] added this to Claude's context:")
            print(textwrap.indent(spec["additionalContext"], "    "))
        else:
            print(f"[{event} hook] {spec.get('permissionDecision')}: {spec.get('permissionDecisionReason')}")


def cli(project: Path, session: str, *args: str) -> str:
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(project), "CLAUDE_CODE_SESSION_ID": session}
    print(f"$ holdover {shlex.join(args)}")
    done = subprocess.run(CLI + list(args), capture_output=True, encoding="utf-8", errors="replace", env=env,
                          cwd=project)
    print(textwrap.indent((done.stdout + done.stderr).rstrip(), "    "))
    return done.stdout


def day(when: str) -> None:
    """Pin Holdover's clock so the demo shows ages and stale asks the same way every run."""
    os.environ["HOLDOVER_NOW"] = when
    os.environ["HOLDOVER_TEST_CLOCK"] = "1"


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        # Keep the cross-project list inside the demo's temp folder, not in your real settings folder.
        os.environ["HOLDOVER_HOME"] = str(Path(tmp) / "holdover-home")
        day("2026-12-01T09:00:00Z")
        project = Path(tmp) / "slugify-lib"
        project.mkdir()
        subprocess.run(["git", "init", "-q", str(project)], check=True)
        (project / "slugify.py").write_text("def slugify(text):\n    return text.lower().replace(' ', '-')\n")
        (project / "test_slugify.py").write_text(textwrap.dedent("""\
            import unittest
            from slugify import slugify

            class T(unittest.TestCase):
                def test_spaces(self):
                    self.assertEqual(slugify("Hello World"), "hello-world")
                def test_punctuation(self):
                    self.assertEqual(slugify("Hi, there!"), "hi-there")
            """))

        banner("Session 1 starts")
        hook(project, "session-start", {"session_id": "s1", "source": "startup"})

        banner("The person asks for two things and a question")
        hook(project, "prompt", {"session_id": "s1", "prompt": "Make slugify strip punctuation so the tests pass"})
        hook(project, "prompt", {"session_id": "s1", "prompt": "Also add a README section on slugify"})
        hook(project, "prompt", {"session_id": "s1", "prompt": "does slugify handle unicode?"})
        hook(project, "prompt", {"session_id": "s1", "prompt": "thanks"})

        banner("The request named the tests, so Claude writes that down as A-1's checklist")
        cli(project, "s1", "expect", "A-1", "--cmd", TESTS)

        banner("Claude says it's done without proof and tries to stop")
        hook(project, "stop", {"session_id": "s1", "last_assistant_message":
                               "Not yet for unicode. Both changes are done and all tests pass!"})

        banner("Claude tries to close A-1 with a note instead; the checklist refuses")
        cli(project, "s1", "close", "A-1", "--note", "fixed it", "--unverified")

        banner("Claude tries to close A-1 with the tests, but they still fail")
        cli(project, "s1", "close", "A-1", "--cmd", TESTS)

        banner("Claude actually fixes the code, and the same proof now passes")
        (project / "slugify.py").write_text(
            "import re\n\ndef slugify(text):\n    return re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')\n")
        cli(project, "s1", "close", "A-1", "--cmd", TESTS)

        banner("Claude tries to edit the ledger directly")
        hook(project, "pre-tool", {"session_id": "s1", "tool_name": "Bash",
                                   "tool_input": {"command": "sed -i 's/open/done/' .holdover/ledger.jsonl"}})

        banner("Claude stops again with the README still undone")
        hook(project, "stop", {"session_id": "s1", "last_assistant_message": "Slugify is fixed and tested."})
        cli(project, "s1", "wait", "A-2", "--reason", "the person wants to pick the README tone first")
        hook(project, "stop", {"session_id": "s1", "last_assistant_message": "Fixed slugify; README waits on you."})

        banner("Next day: session 2 starts fresh")
        day("2026-12-02T09:00:00Z")
        cli(project, "s2", "reopen", "A-2", "--reason", "tone picked: short and plain")
        hook(project, "session-start", {"session_id": "s2", "source": "startup"})
        cli(project, "s2", "claim", "A-2")
        (project / "README.md").write_text("# slugify-lib\n\n## slugify\nTurns text into URL-safe slugs.\n")
        cli(project, "s2", "close", "A-2", "--file", "README.md")

        banner("The person asks for one more thing, and then the project goes quiet")
        hook(project, "prompt", {"session_id": "s2", "prompt": "Add a max-length option to slugify"})
        cli(project, "s2", "wait", "A-4", "--reason", "the person is deciding the default length")

        banner("A week later: session 3 starts and is told about the stale ask")
        day("2026-12-09T09:00:00Z")
        hook(project, "session-start", {"session_id": "s3", "source": "startup"})

        banner("What the person sees")
        cli(project, "s3", "status")
        cli(project, "s3", "digest", "--since", "14d")
        cli(project, "s3", "projects")
        cli(project, "s3", "stats")
        preview = cli(project, "s3", "verify", "--rerun")
        code = re.search(r"--yes ([0-9a-f]{8})", preview)
        if code:
            cli(project, "s3", "verify", "--rerun", "--yes", code.group(1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
