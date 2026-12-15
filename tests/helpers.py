import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from holdover import config  # noqa: E402


def install_ht(folder: Path) -> Path:
    """Put an ``ht`` launcher for tests/cmdtool.py in ``folder`` and return the folder.

    On Windows proof commands run in Git Bash when it's installed and in cmd.exe
    otherwise, so both an ``ht`` shell script and an ``ht.cmd`` are written there.
    """
    folder.mkdir(parents=True, exist_ok=True)
    tool = ROOT / "tests" / "cmdtool.py"
    python = Path(sys.executable)
    shim = folder / "ht"
    shim.write_bytes(f'#!/bin/sh\nexec "{python.as_posix()}" "{tool.as_posix()}" "$@"\n'.encode("utf-8"))
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    if os.name == "nt":
        (folder / "ht.cmd").write_bytes(f'@"{python}" "{tool}" %*\r\n'.encode("utf-8"))
    return folder


class ProjectCase(unittest.TestCase):
    """Each test gets a throwaway project folder with a .git marker."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.project = Path(self._tmp.name).resolve()
        (self.project / ".git").mkdir()
        self._env = {k: os.environ.get(k) for k in ("CLAUDE_PROJECT_DIR", "HOLDOVER_LEDGER", "HOLDOVER_DISABLE",
                                                    "CLAUDE_PLUGIN_ROOT", "CLAUDE_CODE_SESSION_ID", "HOLDOVER_HOME",
                                                    "HOLDOVER_NOW", "HOLDOVER_TEST_CLOCK", "HOLDOVER_NO_REGISTRY",
                                                    "XDG_CONFIG_HOME")}
        for key in self._env:
            os.environ.pop(key, None)
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.project)
        # Keep the cross-project registry inside the test's temp folder.
        self.home = self.project / "_holdover_home"
        os.environ["HOLDOVER_HOME"] = str(self.home)
        # Tests pin the clock with HOLDOVER_NOW; this lets the pin stamp new events too.
        os.environ["HOLDOVER_TEST_CLOCK"] = "1"
        # Proof commands call ``ht`` (tests/cmdtool.py) so they run the same in sh and cmd.exe.
        self._path = os.environ.get("PATH", "")
        shims = install_ht(Path(self._tmp.name) / "_bin")
        os.environ["PATH"] = str(shims) + os.pathsep + self._path

    def tearDown(self):
        os.environ["PATH"] = self._path
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()

    def settings(self):
        return config.load(self.project)

    def env(self, **extra):
        env = {k: v for k, v in os.environ.items() if k not in self._env}
        env["CLAUDE_PROJECT_DIR"] = str(self.project)
        env["HOLDOVER_HOME"] = str(self.home)
        env["HOLDOVER_TEST_CLOCK"] = "1"
        env.update(extra)
        return env

    def hook(self, event, payload, **env):
        payload = dict(payload)
        payload.setdefault("cwd", str(self.project))
        done = subprocess.run([sys.executable, str(ROOT / "hooks" / "run.py"), event],
                              input=json.dumps(payload), capture_output=True, encoding="utf-8", errors="replace",
                              env=self.env(**env), timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        out = done.stdout.strip()
        return json.loads(out) if out else None

    def cli(self, *args, ok=True, **env):
        # The CLI always writes UTF-8; read it that way whatever the console code page is.
        done = subprocess.run([sys.executable, str(ROOT / "bin" / "holdover"), *args], capture_output=True,
                              encoding="utf-8", errors="replace", cwd=str(self.project), env=self.env(**env), timeout=60)
        if ok is not None:
            self.assertEqual(done.returncode == 0, ok, f"{args}: {done.stdout}{done.stderr}")
        return done
