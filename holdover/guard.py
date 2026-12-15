"""Decide whether a tool call or a proof command would change Holdover's own files.

Used by the PreToolUse hook (Claude's Write/Edit/Bash/PowerShell/MCP tools) and
by ``close``/``evidence``/``expect`` before Holdover runs a ``--cmd`` proof, so a
proof command can't be used to get around the hook.

Shell commands are split the way the shell splits them: quotes, escapes,
``$(...)``, backticks, here-documents, pipes and redirects. The rule is an
allowlist: when a command names the ledger, its folder or its config (directly,
through a glob or brace expansion, or in a command it runs inside itself), every
part of it must be a known read-only program (``cat``, ``grep``,
``Get-Content``, ``git log``, the ``holdover`` CLI...) and nothing may be
redirected into those files. Deleting or moving a folder that holds the ledger,
``git clean -x`` and ``find -delete`` over it are refused even when the ledger
isn't named.

This is a guard against mistakes and casual edits, not a sandbox: it reads the
command's text, so a script, or a path built while the command runs, is out of
its sight.
"""
from __future__ import annotations

import base64
import functools
import os
import re
import shutil
import string
from pathlib import Path

WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
SHELL_TOOLS = {"Bash", "PowerShell"}
# MCP tools whose name says they change files (a filesystem server's write_file, move_file...).
_MCP_WRITE = re.compile(r"write|edit|create|move|rename|delete|remove|append|patch|copy|replace|upload|save", re.I)

# Programs that only read. Anything else is refused when the command names the ledger.
_READ_ONLY = {
    "cat", "head", "tail", "less", "more", "grep", "egrep", "fgrep", "ag", "wc", "ls", "dir", "type",
    "stat", "file", "du", "jq", "cut", "nl", "od", "hexdump", "sha256sum", "sha1sum", "md5sum", "shasum",
    "cd", "pushd", "popd", "pwd", "echo", "printf", "true", "false", "test", "[", "[[", "realpath", "readlink",
    "basename", "dirname", "diff", "cmp", "fi", "for", "done", "esac", "case", "in", "}",
    "uniq", "tac", "tr", "read", "date", "sleep", "column", "rev", "export", "declare", "local", "readonly",
    "typeset", "unset", "shopt", "setopt", "set",
    # PowerShell and cmd.exe
    "get-content", "gc", "select-string", "sls", "get-childitem", "gci", "test-path", "get-item", "gi",
    "get-filehash", "resolve-path", "write-output", "write-host", "findstr", "set-location", "sl",
    "push-location", "pop-location", "chdir", "measure-object", "select-object", "where-object",
    "convertfrom-json", "format-list", "format-table", "sort-object", "get-date", "out-null", "out-host",
}
# Read-only unless an option makes them run a program.
_READ_UNLESS = {"rg": re.compile(r"^--pre(?:=.*)?$")}
# git subcommands that can't change Holdover's files in the working tree (pull, checkout, clean... can).
_GIT_READ = {"status", "diff", "log", "show", "ls-files", "check-ignore", "blame", "grep", "add", "commit",
             "push", "fetch", "rev-parse", "shortlog", "describe"}
_GIT_RUNS_OR_WRITES = re.compile(r"^(?:--output(?:=.*)?|-O.*|--open-files-in-pager(?:=.*)?|--ext-diff)$")
_GIT_GLOBAL_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix",
                          "--config-env", "--exec-path"}
# Words that run the next word as the command.
_PREFIX_WORDS = {"builtin", "if", "then", "else", "elif", "do", "while", "until", "!", "{", "."}
# Programs that run the rest of the line as a command, with the options that take a value and the
# number of plain words they read before it (`timeout 60 rm ...`).
_WRAPPERS = {
    "sudo": ({"-u", "-g", "-C", "-D", "-h", "-p", "-R", "-T", "-U", "--user", "--group", "--chdir",
              "--prompt", "--close-from", "--other-user", "--host", "--role", "--type"}, 0),
    "doas": ({"-u", "-C"}, 0), "nohup": (set(), 0), "setsid": (set(), 0), "exec": ({"-a"}, 0),
    "command": (set(), 0), "time": ({"-f", "-o", "--format", "--output"}, 0), "nice": ({"-n", "--adjustment"}, 0),
    "ionice": ({"-c", "-n", "-p", "--class", "--classdata"}, 0), "stdbuf": ({"-i", "-o", "-e"}, 0),
    "timeout": ({"-s", "-k", "--signal", "--kill-after"}, 1), "env": ({"-u", "--unset", "-C", "--chdir"}, 0),
    "npx": ({"-p", "--package"}, 0), "pnpx": ({"-p", "--package"}, 0), "bunx": ({"-p", "--package"}, 0),
    "busybox": (set(), 0), "chronic": (set(), 0), "unbuffer": (set(), 0), "caffeinate": (set(), 0),
}
# Programs that run a command on each line they're fed (`... | xargs rm`), and their options with a value.
_FEEDERS = {"xargs": {"-I", "-L", "-n", "-P", "-s", "-d", "-E", "-a", "--arg-file", "--delimiter",
                      "--max-args", "--max-procs", "--max-lines", "--replace"},
            "parallel": {"-j", "-S", "--jobs", "-a", "--arg-file", "-I", "--colsep"}}
_BLOCK_RUNNERS = {"foreach-object", "%", "foreach"}  # PowerShell: `... | ForEach-Object { Remove-Item $_ }`
# Programs that print paths, so what follows them in a pipe (or reads their output) may be handed the ledger.
_LISTERS = {"find", "ls", "dir", "gci", "get-childitem", "grep", "egrep", "fgrep", "rg", "ag", "fd", "fdfind"}
# Options whose value is a message, not a path (`git commit -m "..."`, `gh pr create --body "..."`).
_MESSAGE_OPTIONS = {"-m", "--message", "--body", "-b", "--title", "--notes", "--subject", "--description"}
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_CD = {"cd", "pushd", "set-location", "sl", "push-location", "chdir"}
# Programs that delete or move what they're given, folders and all.
_DELETERS = {"rm", "rmdir", "rd", "del", "erase", "remove-item", "ri", "rimraf", "trash", "shred", "srm", "unlink"}
_MOVERS = {"mv", "move", "move-item", "mi", "ren", "rename", "rename-item", "rni"}
_COPIERS = {"cp", "copy", "copy-item", "cpi", "xcopy", "robocopy", "zip", "scp"}
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "ash", "fish"}
_SCRIPT_RUNNERS = {"cmd", "eval", "trap", "iex", "invoke-expression"}
_IN_PLACE = {"sed", "perl", "ruby"}  # write their file arguments with -i
_POWERSHELLS = {"powershell", "pwsh"}
_FIND_WRITES = {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"}
_HARMLESS_TARGETS = {"/dev/null", "/dev/stdout", "/dev/stderr", "nul", "$null", "-"}
# Options whose value names something to leave alone, not to touch.
_EXCLUDE_OPTION = re.compile(r"^(?:--(?:exclude|exclude-dir|exclude-from|ignore|ignore-dir|skip)|-exclude)(=.*)?$",
                             re.I)  # -Exclude: PowerShell
_GLOB = re.compile(r"[*?\[]")
_OUR_CLI = Path(__file__).resolve().parent.parent / "bin" / "holdover"


def _flatten(command: str) -> str:
    """The command with quoting removed, so ``HOLDOVER_TEST_CL''OCK`` reads as one word."""
    return re.sub(r"['\"`\\^]", "", command)


def protected(ledger_path: Path, dir_name: str, config_name: str) -> tuple[list, list]:
    """Paths no tool may write, and the names that flag a command as touching them."""
    ledger = Path(ledger_path)
    paths = [ledger, ledger.with_suffix(".lock"), ledger.parent / config_name]
    names = [ledger.name]
    if ledger.parent.name == dir_name:
        paths = [ledger.parent] + paths  # the whole .holdover/ folder is Holdover's (files listed for hard links)
        names.append(dir_name)
    return paths, names


def _windows_path(text: str) -> str:
    """Undo the spellings Windows accepts for the same file (Git Bash /c/..., ::$DATA, trailing dots)."""
    match = re.match(r"^/([a-zA-Z])(/.*)?$", text)
    if match:
        text = f"{match.group(1)}:{match.group(2) or '/'}"
    text = re.sub(r"::\$DATA$", "", text, flags=re.I)
    text = re.sub(r":[^:/\\]*:\$DATA$", "", text, flags=re.I)
    parts = re.split(r"[\\/]", text)
    return "\\".join(part.rstrip(" .") if part not in (".", "..") else part for part in parts)


def same_or_inside(path: Path, target: Path) -> bool:
    try:
        if os.path.exists(path) and os.path.exists(target) and os.path.samefile(path, target):
            return True  # also catches a hard link to the ledger
    except OSError:
        pass
    a = os.path.normcase(os.path.abspath(os.path.realpath(path)))
    b = os.path.normcase(os.path.abspath(os.path.realpath(target)))
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)


def path_is_protected(target: str, base: Path, paths: list) -> bool:
    if not target:
        return False
    try:
        text = _windows_path(target) if os.name == "nt" else target
        path = Path(text).expanduser()
        if not path.is_absolute():
            path = Path(base) / path
        return any(same_or_inside(path, p) for p in paths)
    except (OSError, RuntimeError, ValueError):
        return False  # a path the system can't even spell (~nosuchuser, a NUL) isn't the ledger


# ---- splitting a command the way the shell does ---------------------------------------------------------

class _Word:
    """A word after quote removal. ``dynamic``: part of it is a ``$(...)`` result, unknown until it runs."""
    __slots__ = ("text", "glob", "dynamic", "raw")

    def __init__(self, text: str, glob: bool = False, dynamic: bool = False, raw: str = ""):
        self.text, self.glob, self.dynamic, self.raw = text, glob, dynamic, raw  # raw: as typed


class _Segment:
    """One simple command: its words, where its output goes, what it reads, and any here-document or
    here-string it is fed. ``piped``: its input is the output of the command before it."""

    def __init__(self):
        self.words, self.writes, self.reads, self.bodies = [], [], [], []
        self.piped = False
        self.fed_text, self.fed_named = [], False  # set by _analyze: what earlier stages of a pipe print

    def empty(self) -> bool:
        return not (self.words or self.writes or self.reads or self.bodies)


class _Tree:
    """A parsed command: its simple commands, and the commands it runs inside itself ($(...), `...`)."""

    def __init__(self):
        self.segments, self.subs = [_Segment()], []


_MAX_NESTING = 64


def _lex(command: str, ps: bool, i: int = 0, closing: str = "", depth: int = 0) -> tuple:
    """Split ``command`` from ``i`` like bash (or PowerShell when ``ps``), stopping at ``closing``."""
    if depth > _MAX_NESTING:
        raise RecursionError("command nested too deeply")
    tree = _Tree()
    buf: list = []
    word = {"have": False, "glob": False, "dynamic": False, "pending": None, "start": i, "pos": i}
    heredocs: list = []
    n = len(command)

    def flush():
        if word["have"]:
            w = _Word("".join(buf), word["glob"], word["dynamic"], command[word["start"]:word["pos"]])
            kind = word["pending"]
            if kind == "out":
                tree.segments[-1].writes.append(w)
            elif kind == "in":
                tree.segments[-1].reads.append(w)
            elif kind == "here":
                tree.segments[-1].bodies.append(w.text)
            elif isinstance(kind, tuple):
                heredocs.append((w.text, kind[1], tree.segments[-1]))
            else:
                tree.segments[-1].words.append(w)
            word["pending"] = None
        buf.clear()
        word["have"] = word["glob"] = word["dynamic"] = False

    def next_segment():
        flush()
        if not tree.segments[-1].empty():
            tree.segments.append(_Segment())

    def sub(start: int, close: str) -> int:
        inner, end = _lex(command, ps, start, close, depth + 1)
        tree.subs.append(inner)
        word["have"] = word["dynamic"] = True
        return end

    while i < n:
        c = command[i]
        nxt = command[i + 1] if i + 1 < n else ""
        word["pos"] = i
        if not word["have"] and not buf:
            word["start"] = i
        if closing and c == closing:
            flush()
            return tree, i + 1
        if c == "'":
            word["have"] = True
            i += 1
            while i < n:
                if command[i] == "'":
                    if ps and command[i + 1:i + 2] == "'":
                        buf.append("'")
                        i += 2
                        continue
                    break
                if ps and command[i] in "*?[":
                    word["glob"] = True  # PowerShell cmdlets expand wildcards in quoted paths too
                buf.append(command[i])
                i += 1
            i += 1
            continue
        if c == '"':
            word["have"] = True
            i += 1
            while i < n:
                d = command[i]
                if d == '"':
                    if ps and command[i + 1:i + 2] == '"':
                        buf.append('"')
                        i += 2
                        continue
                    break
                if not ps and d == "\\" and command[i + 1:i + 2] in ('"', "\\", "$", "`", "\n"):
                    buf.append(command[i + 1] if command[i + 1] != "\n" else "")
                    i += 2
                elif ps and d == "`" and i + 1 < n:
                    buf.append(command[i + 1])
                    i += 2
                elif d == "$" and command[i + 1:i + 2] == "(":
                    i = sub(i + 2, ")")
                elif not ps and d == "`":
                    i = sub(i + 1, "`")
                else:
                    if ps and d in "*?[":
                        word["glob"] = True
                    buf.append(d)
                    i += 1
            i += 1
            continue
        if c == "\\" and not ps:
            if nxt == "\n":
                i += 2
                continue
            buf.append(nxt)
            word["have"] = True
            i += 2
            continue
        if c == "`":
            if ps:
                buf.append(nxt)
                word["have"] = True
                i += 2
            else:
                i = sub(i + 1, "`")
            continue
        if c == "$" and nxt == "(" and command[i + 2:i + 3] == "(" and not ps:
            level, j = 0, i + 1  # $(( arithmetic )): numbers, nothing runs
            while j < n:
                if command[j] == "(":
                    level += 1
                elif command[j] == ")":
                    level -= 1
                    if level == 0:
                        break
                j += 1
            buf.append("0")
            word["have"] = True
            i = j + 1
            continue
        if c == "$" and nxt == "(":
            i = sub(i + 2, ")")
            continue
        if c == "$" and nxt == "'" and not ps:
            word["have"] = True  # $'...': backslash escapes count inside
            i += 2
            while i < n and command[i] != "'":
                if command[i] == "\\" and i + 1 < n:
                    buf.append(command[i + 1])
                    i += 2
                    continue
                buf.append(command[i])
                i += 1
            i += 1
            continue
        if c in "<>" and nxt == "(" and not ps:
            i = sub(i + 2, ")")  # process substitution: <(cmd) >(cmd)
            continue
        if c == "(":
            flush()
            i = sub(i + 1, ")")  # a subshell in bash, an expression in PowerShell
            continue
        if c == ")":
            next_segment()
            i += 1
            continue
        if c == "#" and not word["have"]:
            end = command.find("\n", i)
            i = n if end < 0 else end
            continue
        if c == "\n":
            next_segment()
            i += 1
            while heredocs:
                delim, strip, seg = heredocs.pop(0)
                body = []
                while i < n:
                    end = command.find("\n", i)
                    end = n if end < 0 else end
                    line = command[i:end]
                    i = end + 1
                    if (line.lstrip("\t") if strip else line) == delim:
                        break
                    body.append(line)
                seg.bodies.append("\n".join(body))
            continue
        if c in " \t\r":
            flush()
            i += 1
            continue
        if c == ">" or (c == "&" and nxt == ">" and not ps):
            if c == "&":
                i += 1
            elif "".join(buf).isdigit() or "".join(buf) == "*":
                buf.clear()  # a stream number: 2>, or PowerShell's *>
                word["have"] = word["glob"] = False
            flush()
            i += 1
            while i < n and command[i] in ">|":
                i += 1
            if command[i:i + 1] == "&":
                dup = re.match(r"\d+|-", command[i + 1:])
                if dup:
                    i += 1 + dup.end()  # >&2 copies a stream; nothing is written
                    continue
                i += 1
            word["pending"] = "out"
            continue
        if c == "<":
            if ps and nxt == "#":
                end = command.find("#>", i + 2)
                i = n if end < 0 else end + 2
                continue
            if "".join(buf).isdigit():
                buf.clear()
                word["have"] = word["glob"] = False
            flush()
            if command.startswith("<<<", i):
                i += 3  # here-string: the next word is fed to the command
                word["pending"] = "here"
                continue
            if nxt == "<" and not ps:
                i += 2
                strip = command[i:i + 1] == "-"
                i += 1 if strip else 0
                word["pending"] = ("heredoc", strip)
                continue
            i += 1
            if command[i:i + 1] == "&":
                dup = re.match(r"\d+|-", command[i + 1:])
                i += 1 + (dup.end() if dup else 0)
                continue
            word["pending"] = "in"
            continue
        if c in ";|&":
            next_segment()
            if c == "|" and nxt != "|" and command[i - 1:i] != "|" and tree.segments[-1].empty():
                tree.segments[-1].piped = True
            i += 1
            continue
        if c in "*?[":
            word["glob"] = True
        buf.append(c)
        word["have"] = True
        i += 1
    word["pos"] = n
    flush()
    return tree, n


# ---- globs and braces -----------------------------------------------------------------------------------

_CLASSES = {"alpha": "a-zA-Z", "digit": "0-9", "alnum": "a-zA-Z0-9", "lower": "a-z", "upper": "A-Z",
            "xdigit": "0-9A-Fa-f", "word": "a-zA-Z0-9_", "space": r" \t\n\r\f\v", "blank": r" \t",
            "punct": re.escape(string.punctuation), "print": r"\x20-\x7e", "graph": r"\x21-\x7e",
            "cntrl": r"\x00-\x1f\x7f"}


@functools.lru_cache(maxsize=512)
def _glob_regex(pattern: str, slash: bool = False):
    """Compile a shell glob (``*``, ``?``, ``[...]`` with ``!``/``^`` and ``[:class:]``) to a regex."""
    out, i, n = [], 0, len(pattern)
    any_char = "." if slash else "[^/]"
    while i < n:
        c = pattern[i]
        if c == "*":
            while i < n and pattern[i] == "*":
                i += 1
            out.append(any_char + "*")
            continue
        if c == "?":
            out.append(any_char)
        elif c == "[":
            j, negate, items, first = i + 1, False, [], True
            if j < n and pattern[j] in "!^":
                negate, j = True, j + 1
            while j < n and (pattern[j] != "]" or first):
                first = False
                if pattern.startswith("[:", j) and pattern.find(":]", j + 2) > 0:
                    end = pattern.find(":]", j + 2)
                    items.append(_CLASSES.get(pattern[j + 2:end], r"\s\S"))
                    j = end + 2
                    continue
                ch = pattern[j]
                if ch == "\\" and j + 1 < n:
                    items.append(re.escape(pattern[j + 1]))
                    j += 2
                elif j + 2 < n and pattern[j + 1] == "-" and pattern[j + 2] != "]":
                    items.append(re.escape(ch) + "-" + re.escape(pattern[j + 2]))
                    j += 3
                else:
                    items.append(re.escape(ch))
                    j += 1
            if j >= n:
                out.append(re.escape("["))  # no closing bracket: a plain [
            else:
                out.append("[" + ("^" if negate else "") + "".join(items) + "]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    try:
        return re.compile("".join(out), re.I | re.S)
    except re.error:
        return re.compile(r"[\s\S]*")  # can't read it, so assume it matches


def _glob_matches(pattern: str, name: str, dotfiles: bool) -> bool:
    if name.startswith(".") and not pattern.startswith(".") and not dotfiles:
        return False  # bash globs skip dot files unless the pattern starts with a dot
    if not _GLOB.search(pattern):
        return pattern.lower() == name.lower()
    return bool(_glob_regex(pattern).fullmatch(name))


def _braces(text: str, limit: int = 256) -> list:
    """Bash brace expansion, nested and with ranges: ``.{h,x}old{over,y}``, ``{a..c}``."""
    if "{" not in text or "}" not in text or text.count("{") > 64 or len(text) > 4096:
        return [text]
    todo, done = [text], []
    while todo:
        if len(done) + len(todo) > limit:
            return done + todo
        current = todo.pop()
        found = _first_brace(current)
        if not found:
            done.append(current)
            continue
        start, end, options = found
        todo.extend(current[:start] + option + current[end + 1:] for option in options)
    return done


def _first_brace(text: str):
    start = text.find("{")
    while start >= 0:
        depth, parts, last = 0, [], start + 1
        for j in range(start, len(text)):
            if text[j] == "{":
                depth += 1
            elif text[j] == "}":
                depth -= 1
                if depth == 0:
                    parts.append(text[last:j])
                    if len(parts) > 1:
                        return start, j, parts
                    ranged = _brace_range(parts[0])
                    if ranged:
                        return start, j, ranged
                    break
            elif text[j] == "," and depth == 1:
                parts.append(text[last:j])
                last = j + 1
        start = text.find("{", start + 1)
    return None


def _brace_range(inner: str):
    match = re.fullmatch(r"(-?\d+|[A-Za-z])\.\.(-?\d+|[A-Za-z])(?:\.\.-?\d+)?", inner)
    if not match:
        return None
    a, b = match.group(1), match.group(2)
    if a.lstrip("-").isdigit() and b.lstrip("-").isdigit():
        lo, hi = sorted((int(a), int(b)))
        return [str(v) for v in range(lo, min(hi, lo + 100) + 1)]
    if a.isalpha() and b.isalpha():
        lo, hi = sorted((ord(a), ord(b)))
        return [chr(v) for v in range(lo, hi + 1)]
    return None


# ---- does a word reach Holdover's files? ---------------------------------------------------------------

_PATH_LIKE = re.compile(r"[\w.~/\\:@+%#\-\[\]*?^!]+")


class _Context:
    """What the guard knows while it reads a command: Holdover's files, and the shell's folder and options.

    ``cwd`` follows ``cd``; it is None once a ``cd`` goes somewhere that can't be read from the text,
    and then words are placed as if the shell were still in the project folder, and a bare name or glob
    that could be Holdover's folder counts too.
    """

    def __init__(self, names, ledger_path, base, paths, ps):
        self.names = [n.lower() for n in names]
        self.name_patterns = [re.compile(r"(?:^|(?<=[\s/\\=:'\"(,;@]))" + re.escape(n.lower())
                                         + r"(?=$|[\s/\\'\"),;:])") for n in names]
        self.ledger_path = Path(ledger_path)
        self.ledger_text = str(ledger_path).lower()
        self.base = Path(base) if base is not None else None
        self.paths = list(paths or [])
        self.ps = ps
        self.dir_name = names[1] if len(names) > 1 else None
        self.split = re.compile(r"[\\/]" if (ps or os.name == "nt") else r"/")
        self.targets = [self._parts(os.path.realpath(p)) for p in self.paths]
        self.base_parts = self._parts(os.path.realpath(self.base)) if self.base is not None else None
        self.cwd = list(self.base_parts) if self.base_parts is not None else None
        self.dotglob = False

    def state(self) -> tuple:
        return (list(self.cwd) if self.cwd is not None else None, self.dotglob)

    def restore(self, state: tuple) -> None:
        self.cwd, self.dotglob = (list(state[0]) if state[0] is not None else None), state[1]

    def change_dir(self, word) -> None:
        """Follow `cd word`; no word means the home folder."""
        if word is None:
            word = _Word("~")
        if word.dynamic or word.glob or word.text in ("-", "") or "$" in word.text:
            self.cwd = None
            return
        parts = self._place(word.text)
        self.cwd = parts if parts is not None and not any(_GLOB.search(p) for p in parts) else None

    def _parts(self, text: str) -> list:
        text = _windows_path(text) if os.name == "nt" else text
        return [os.path.normcase(c) for c in self.split.split(text) if c not in ("", ".")]

    def _place(self, text: str):
        """The word as folder components from the root, or None if it can't be placed."""
        if os.name == "nt":
            text = _windows_path(text)
        pieces = self.split.split(text)
        if pieces and pieces[0].startswith("~"):
            try:
                start = self._parts(os.path.realpath(os.path.expanduser(pieces[0])))
            except (OSError, RuntimeError, ValueError):
                return None
            pieces = pieces[1:]
        elif os.path.isabs(text) or (len(pieces) > 1 and pieces[0] == ""):
            start = []
            if os.name == "nt" and pieces and re.match(r"^[A-Za-z]:$", pieces[0]):
                start, pieces = [os.path.normcase(pieces[0])], pieces[1:]
        elif self.cwd is not None:
            start = list(self.cwd)
        elif self.base_parts is not None:
            start = list(self.base_parts)
        else:
            return None
        parts, globbed = start, False
        for piece in pieces:
            if piece in ("", "."):
                continue
            if piece == "..":
                if globbed or not parts:
                    return None
                parts.pop()
                continue
            globbed = globbed or bool(_GLOB.search(piece))
            parts.append(piece)
        return parts

    def reach(self, word: _Word):
        """'inside' when the word covers a protected path, 'ancestor' when it covers a folder above one."""
        if self.base is None or word.dynamic or not word.text:
            return None  # what $(...) prints is unknown; the rules for listers cover the risky cases
        best = None
        for variant in _braces(word.text):
            parts = self._place(variant)
            if parts is None:
                continue
            for target in self.targets:
                count = min(len(parts), len(target))
                if all(self._component(p, t, word.glob) for p, t in zip(parts[:count], target[:count])):
                    if len(parts) >= len(target):
                        return "inside"
                    best = "ancestor"
        return best

    def _component(self, pattern: str, name: str, glob: bool) -> bool:
        if glob and _GLOB.search(pattern):
            return _glob_matches(pattern, name, self.ps or self.dotglob)
        return os.path.normcase(pattern) == name

    def _names_in(self, text: str) -> bool:
        low = text.lower()
        if self.ledger_text in low:
            return True
        return any(p.search(t) for t in {low, low.replace("^", ""), low.replace("\\", "/")}
                   for p in self.name_patterns)

    def mentions(self, word: _Word) -> bool:
        """Does the word name Holdover's files: as a path, or inside a longer string (`--output=...`)?"""
        if "\\" in word.raw and not self.ps and self._names_in(word.raw):
            return True  # del .holdover\ledger.jsonl: cmd.exe syntax typed into the Bash tool
        if len(word.text) > 4096:
            return self._names_in(word.text)
        for variant in _braces(word.text):
            plain_path = (self.base is not None and self.cwd is not None and not word.dynamic and variant
                          and _PATH_LIKE.fullmatch(variant) and not variant.startswith("-"))
            if plain_path:
                # A path the guard can place: judge it by where it points, so logs/ledger.jsonl or
                # other/.holdover-backup isn't taken for the ledger.
                if self.ledger_text in variant.lower():
                    return True
                if word.glob:
                    if self.reach(_Word(variant, True)) == "inside":
                        return True
                    continue
                for text in {variant, variant.replace("^", "")}:
                    parts = self._place(text)
                    if parts is not None and any(len(parts) >= len(t) and parts[:len(t)] == t
                                                 for t in self.targets):
                        return True
                    full = os.sep.join(parts) if parts is not None else text
                    if parts is not None and os.name != "nt":
                        full = "/" + full
                    if path_is_protected(full, self.base, self.paths):
                        return True  # a hard link, a symlink or another spelling of the same file
                continue
            if self._names_in(variant):
                return True
            if word.glob and self.dir_name and any(
                    _GLOB.search(piece) and _glob_matches(piece, self.dir_name, self.ps or self.dotglob)
                    for piece in self.split.split(variant)):
                return True  # .h*, ../.[h]oldover after a cd the guard couldn't follow
        return False

    def text_mentions(self, text: str) -> bool:
        return self._names_in(text)


# ---- the rules ------------------------------------------------------------------------------------------

def _program(text: str) -> str:
    name = os.path.basename(text.replace("\\", "/")).lower()
    for suffix in (".exe", ".cmd", ".bat", ".com"):
        if name.endswith(suffix):
            return name[:-len(suffix)]
    return name


def _argv(words: list) -> list:
    """The command's words without assignments, shell keywords and wrappers (`sudo`, `timeout 60`, `env -u X`)."""
    words = list(words)
    while words:
        head = words[0].text
        low = _program(head)
        if _ASSIGN.match(head) or head in _PREFIX_WORDS:
            words.pop(0)
        elif low in _WRAPPERS:
            with_value, positional = _WRAPPERS[low]
            words.pop(0)
            while words:
                text = words[0].text
                if text == "--":
                    words.pop(0)
                    break
                if text.startswith("-") and len(text) > 1:
                    words.pop(0)
                    if text in with_value and words:
                        words.pop(0)
                elif low == "env" and _ASSIGN.match(text):
                    words.pop(0)
                else:
                    break
            for _ in range(positional):
                if words:
                    words.pop(0)
        else:
            break
    return words


def _counted(words: list) -> list:
    """The words that can name a target: not the value of an --exclude style option."""
    out, skip = [], False
    for word in words:
        if skip:
            skip = False
            continue
        match = _EXCLUDE_OPTION.match(word.text)
        if match:
            skip = match.group(1) is None
            continue
        out.append(word)
    return out


def _named_words(words: list) -> list:
    """Words to check for a mention: not exclude values, nor a message (`-m "document .holdover"`)."""
    out, skip = [], False
    for k, word in enumerate(words):
        if skip:
            skip = False
            continue
        if word.text in _MESSAGE_OPTIONS and k + 1 < len(words) and re.search(r"\s", words[k + 1].text):
            skip = True
            continue
        out.append(word)
    return _counted(out)


def _same_file(path: str, target: Path) -> bool:
    try:
        return os.path.samefile(path, target)
    except (OSError, ValueError):
        return False


def _is_our_cli(args: list) -> bool:
    """`python3 <plugin>/bin/holdover ...` or `python -m holdover ...`, as the CLI hint spells it."""
    rest = [w.text for w in args]
    while rest and rest[0].startswith("-") and rest[0] != "-m":
        rest.pop(0)  # py -3, python -I
    if len(rest) >= 2 and rest[0] == "-m":
        return rest[1] == "holdover"
    if not rest or _program(rest[0]) != "holdover":
        return False
    return _same_file(rest[0], _OUR_CLI)


def _is_our_program(text: str) -> bool:
    """`holdover ...` or `<plugin>/bin/holdover ...`, when it is this plugin's own CLI."""
    found = text if re.search(r"[\\/]", text) else shutil.which(text)
    return bool(found) and (_same_file(found, _OUR_CLI) or _same_file(found, _OUR_CLI.with_suffix(".cmd")))


_PS_WITH_VALUE = {"-executionpolicy", "-ep", "-windowstyle", "-w", "-workingdirectory", "-wd",
                  "-configurationname", "-outputformat", "-of", "-inputformat", "-if", "-version", "-v",
                  "-psconsolefile", "-settingsfile", "-custompipename"}


def _script(program: str, args: list):
    """The command text a program is told to run (`bash -c "..."`, `cmd /c ...`, `pwsh -Command ...`)."""
    texts = [w.text for w in args]
    if program in _SHELLS:
        for k, text in enumerate(texts):
            if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", text):
                return texts[k + 1] if k + 1 < len(texts) else ""
        return None
    if program == "cmd":
        for k, text in enumerate(texts):
            if text.lower() in ("/c", "/k", "//c", "//k"):
                return " ".join(w.raw or w.text for w in args[k + 1:])  # as typed: \ is a folder here
        return None
    if program in _POWERSHELLS:
        k = 0
        while k < len(texts):
            low = texts[k].lower()
            if low in ("-encodedcommand", "-enc", "-e", "-ec") and k + 1 < len(texts):
                try:
                    return base64.b64decode(texts[k + 1]).decode("utf-16-le")
                except (ValueError, UnicodeDecodeError):
                    return None
            if low.startswith("-c") and "-command".startswith(low):
                return " ".join(texts[k + 1:])
            if low.startswith("-f") and "-file".startswith(low):
                return None
            if low.startswith("-"):
                k += 2 if low in _PS_WITH_VALUE else 1
                continue
            return " ".join(texts[k:])  # `powershell 'Remove-Item ...'`: the first plain word is the command
        return None
    if program in ("eval", "iex", "invoke-expression"):
        return " ".join(texts)
    if program == "trap":
        return texts[0] if texts and not texts[0].startswith("-") else None
    return None


def _split_copy(program: str, args: list) -> tuple:
    """For copy-like programs: (sources, destination)."""
    plain, dest = [], None
    for k, word in enumerate(args):
        low = word.text.lower()
        if low in ("-destination", "-target", "--target-directory", "-t") and k + 1 < len(args):
            dest = args[k + 1]
        elif low.startswith("--target-directory="):
            dest = _Word(word.text.split("=", 1)[1])
        elif not word.text.startswith("-") and not re.fullmatch(r"/[A-Za-z?]+(:\S*)?", word.text):
            plain.append(word)
    plain = [w for w in plain if w is not dest]
    if dest is None and plain:
        dest = plain.pop(0) if program == "zip" else plain.pop()  # zip names the archive first
    return plain, dest


def _find_denies(args: list, ctx: _Context, mentioned: bool, listing: bool = False) -> bool:
    """`find` that deletes or runs a writer over the ledger. ``listing``: its output feeds a writer."""
    texts = [w.text for w in args]
    acts = listing
    for k, text in enumerate(texts):
        if text in ("-exec", "-execdir", "-ok", "-okdir"):
            inner = _program(texts[k + 1]) if k + 1 < len(texts) else ""
            if inner not in _READ_ONLY:
                acts = True  # `-exec grep -l TODO {} +` only reads
        elif text in _FIND_WRITES:
            acts = True
    if not acts:
        return False
    if mentioned:
        return True
    starts = []
    for word in args:
        if word.text.startswith("-") or word.text in ("(", "!", ")"):
            break
        starts.append(word)
    if not any(ctx.reach(w) for w in (starts or [_Word(".")])):
        return False
    if any(t in ("-o", "-or", ",") for t in texts):
        return True  # another branch may hand the ledger to the action
    names = [Path(p).name for p in ctx.paths]
    relative = []
    for p in ctx.paths:
        try:
            relative.append("./" + Path(os.path.relpath(p, ctx.base)).as_posix())
        except ValueError:
            pass
    tested, negated = False, False
    for k, text in enumerate(texts[:-1]):
        value = texts[k + 1]
        if text in ("!", "-not"):
            negated = True
            continue
        if text in ("-name", "-iname"):
            if not negated:  # `! -path './node_modules/*'` only leaves things out
                tested = True
                if any(_glob_matches(value, name, True) for name in names):
                    return True
        elif text in ("-path", "-ipath", "-wholename", "-iwholename"):
            if not negated:
                tested = True
                if any(_glob_regex(value, True).fullmatch(r) for r in relative):
                    return True
        elif text in ("-regex", "-iregex"):
            return True  # not worth guessing
        elif text == "-empty" and not negated and ctx.ledger_path.exists():
            tested = True  # the ledger and its folder are never empty
        negated = False
    return not tested


def _git_denies(args: list, ctx: _Context, mentioned: bool) -> bool:
    texts = [w.text for w in args]
    k, place, config = 0, None, False
    while k < len(texts) and texts[k].startswith("-"):
        if texts[k] == "-C" and k + 1 < len(texts):
            place = args[k + 1]
        if texts[k] in ("-c", "--config-env") or texts[k].startswith("--config-env="):
            config = True
        k += 2 if texts[k] in _GIT_GLOBAL_WITH_VALUE else 1
    if config and mentioned:
        return True  # `git -c core.pager='rm ...' log` runs what the value says
    sub = texts[k].lower() if k < len(texts) else ""
    rest = args[k + 1:]
    rest_texts = texts[k + 1:]
    ledger_there = ctx.ledger_path.exists()
    if sub in ("clean", "stash") and ledger_there:
        where = _Word(place.text, place.glob, place.dynamic) if place is not None else _Word(".")
        parts = None if where.dynamic else ctx._place(where.text)
        if parts is not None and not ctx.reach(where):
            inside_project = ctx.base_parts is not None and parts[:len(ctx.base_parts)] == ctx.base_parts
            if sub == "clean" or not inside_project:
                return mentioned  # git clean only cleans the folder it runs in; -C may name another repo
    if sub == "clean":
        flags, excluded, specs, skip = "", [], [], False
        for j, word in enumerate(rest):
            if skip:
                skip = False
                continue
            text = word.text
            if text in ("--exclude", "-e"):
                excluded.append(rest_texts[j + 1] if j + 1 < len(rest_texts) else "")
                skip = True
            elif text.startswith("--exclude="):
                excluded.append(text.split("=", 1)[1])
            elif text in ("--dry-run",):
                flags += "n"
            elif text.startswith("--"):
                continue
            elif text.startswith("-"):
                letters = text[1:]
                if "e" in letters:  # -fdxe .holdover, -enode_modules: what follows e is its value
                    letters, value = letters.split("e", 1)
                    if value:
                        excluded.append(value)
                    else:
                        excluded.append(rest_texts[j + 1] if j + 1 < len(rest_texts) else "")
                        skip = True
                flags += letters
            else:
                specs.append(word)
        if "n" in flags:
            return False
        if not (ledger_there and ("x" in flags or "X" in flags)):
            return mentioned
        # .holdover is git-ignored, so `git clean -x` deletes it unless told to leave it.
        if ctx.dir_name and any(_glob_matches(e.strip("/\\"), ctx.dir_name, True) for e in excluded):
            return False
        return not specs or any(ctx.reach(w) for w in specs)
    if sub == "stash" and ledger_there and any(t == "--all" or re.fullmatch(r"-[a-zA-Z]*a[a-zA-Z]*", t)
                                               for t in rest_texts):
        return True  # stash --all stashes and removes ignored files, the ledger among them
    if not mentioned:
        return False
    if sub not in _GIT_READ:
        return True
    return any(_GIT_RUNS_OR_WRITES.match(t) for t in rest_texts)


def _tar_denies(args: list, ctx: _Context, mentioned: bool) -> bool:
    texts = [w.text for w in args]
    mode, target, sources, skip = None, None, [], False
    for k, text in enumerate(texts):
        if skip:
            skip = False
            continue
        if text.startswith("--file="):
            target = text.split("=", 1)[1]
        elif text in ("--file", "-f") and k + 1 < len(texts):
            target, skip = texts[k + 1], True
        elif text.startswith("--"):
            if text in ("--create", "--list", "--diff", "--compare"):
                mode = mode or "read"
            elif text in ("--extract", "--get", "--append", "--update", "--delete", "--concatenate",
                          "--remove-files"):
                mode = "write"
            elif text in ("-C", "--directory", "--exclude", "-X", "--exclude-from", "-T", "--files-from"):
                skip = True
        elif text.startswith("-") or (k == 0 and re.fullmatch(r"[A-Za-z]+", text)):
            letters = text.lstrip("-")
            if any(ch in letters for ch in "xrAu"):
                mode = "write"
            elif any(ch in letters for ch in "ctd"):
                mode = mode or "read"
            if "f" in letters:
                after = letters[letters.index("f") + 1:]
                target = after if after else (texts[k + 1] if k + 1 < len(texts) else None)
                skip = not after
        else:
            sources.append(args[k])
    if target and (ctx.mentions(_Word(target)) or ctx.reach(_Word(target)) == "inside"):
        return True
    if "--remove-files" in texts and any(ctx.reach(w) for w in _counted(sources)):
        return True  # archives, then deletes what it archived
    return False if mode == "read" else mentioned


def _rsync_denies(args: list, ctx: _Context, mentioned: bool) -> bool:
    texts = [w.text for w in args]
    sources, dest = _split_copy("rsync", _counted(args))
    if dest is None:
        return False
    if "--remove-source-files" in texts and any(ctx.reach(w) for w in sources):
        return True
    where = ctx.reach(dest)
    if ctx.mentions(dest) or where == "inside":
        return True
    if any(t.startswith("--del") for t in texts) and where == "ancestor":
        if "--delete-excluded" in texts:
            return True
        excluded = [texts[k + 1] for k, t in enumerate(texts[:-1]) if t == "--exclude"]
        excluded += [t.split("=", 1)[1] for t in texts if t.startswith("--exclude=")]
        if not (ctx.dir_name and any(_glob_matches(e.strip("/\\"), ctx.dir_name, True) for e in excluded)):
            return True
    return where == "ancestor" and any(ctx.mentions(w) for w in sources)


def _writes_its_args(argv: list, ps: bool) -> bool:
    """Would this command change the files it is handed (by xargs, a pipe or `$(...)`)?"""
    if not argv:
        return False
    program = _program(argv[0].text)
    texts = [w.text for w in argv[1:]]
    if program in _DELETERS or program in _MOVERS or program in ("truncate", "shred"):
        return True
    if program in _IN_PLACE and any(t == "--in-place" or t.startswith("--in-place=")
                                    or re.fullmatch(r"-[a-zA-Z]*i\S*", t) for t in texts):
        return True
    if program in _FEEDERS:
        return _writes_its_args(_fed_command(program, argv[1:]), ps)
    if program in _SHELLS or program in _POWERSHELLS or program in _SCRIPT_RUNNERS or program in _BLOCK_RUNNERS:
        script = _block(argv[1:]) if program in _BLOCK_RUNNERS else _script(program, argv[1:])
        if script:
            tree = _lex(script, ps or program in _POWERSHELLS or program in _BLOCK_RUNNERS)[0]
            return any(_writes_its_args(_argv(seg.words), ps) for seg in _all_segments(tree))
    return False


def _fed_command(program: str, args: list) -> list:
    """The command `xargs`/`parallel` runs for each input line."""
    args, with_value = list(args), _FEEDERS[program]
    while args and args[0].text.startswith("-") and args[0].text != "--":
        text = args.pop(0).text
        if text in with_value and args:
            args.pop(0)
    if args and args[0].text == "--":
        args.pop(0)
    return args


def _block(args: list) -> str:
    """The script inside `ForEach-Object { ... }`."""
    text = " ".join(w.text for w in args).strip()
    if text.lower().startswith("-process"):
        text = text[len("-process"):].strip()
    return text[1:-1] if text.startswith("{") and text.endswith("}") else text


def _all_segments(tree: _Tree) -> list:
    out = list(tree.segments)
    for sub in tree.subs:
        out.extend(_all_segments(sub))
    return out


def _lists_protected(argv: list, ctx: _Context, mentioned: bool) -> bool:
    """Does this command print paths that may include the ledger or its folder?"""
    if mentioned:
        return True
    if not argv:
        return False
    program = _program(argv[0].text)
    args = argv[1:]
    texts = [w.text for w in args]
    if program == "find":
        return _find_denies(args, ctx, False, listing=True)
    plain = [w for w in _counted(args) if not w.text.startswith("-")]
    excluded = [t.split("=", 1)[1] for t in texts if "=" in t and _EXCLUDE_OPTION.match(t)]
    excluded += [texts[k + 1] for k, t in enumerate(texts[:-1]) if _EXCLUDE_OPTION.match(t) and "=" not in t]
    if ctx.dir_name and any(_glob_matches(e.strip("/\\"), ctx.dir_name, True) for e in excluded):
        return False

    def reaches(words):
        return any(ctx.reach(w) for w in (words or [_Word(".")]))

    if program in ("gci", "get-childitem", "dir") or (program == "ls" and ctx.ps):
        filters, where = [], []
        for k, word in enumerate(args):
            low = word.text.lower()
            if low in ("-filter", "-include") and k + 1 < len(args):
                filters += args[k + 1].text.split(",")
            elif low in ("-depth", "-attributes", "-path", "-literalpath") or low.startswith("-"):
                continue
            elif k == 0 or args[k - 1].text.lower() not in ("-filter", "-include", "-depth", "-attributes"):
                where.append(word)
        names = [Path(p).name for p in ctx.paths]
        if filters and not any(_glob_matches(f.strip(" '\""), n, True) for f in filters for n in names):
            return False  # gci -Recurse -Filter *.pyc
        return reaches([w for w in _counted(where)])
    if program == "ls":
        shows_dots = any(t in ("--all", "--almost-all") or re.fullmatch(r"-[a-zA-Z]*[aA][a-zA-Z]*", t)
                         for t in texts)
        return shows_dots and reaches(plain)
    if program in ("grep", "egrep", "fgrep"):
        recursive = any(t in ("--recursive", "--dereference-recursive")
                        or re.fullmatch(r"-[a-zA-Z]*[rR][a-zA-Z]*", t) for t in texts)
        if not recursive:
            return False
        has_e = any(t in ("-e", "--regexp") or t.startswith("--regexp=") for t in texts)
        return reaches(plain if has_e else plain[1:])
    if program in ("rg", "ag", "fd", "fdfind"):
        hidden = any(t in ("--hidden", "-H", "-uu", "-uuu", "--no-ignore", "-u", "--unrestricted") for t in texts)
        return hidden and reaches(plain[1:] if program in ("rg", "ag") else plain[1:])
    return False


def _segment_denies(argv: list, segment: _Segment, ctx: _Context, depth: int, mentioned: bool,
                    fed: bool) -> bool:
    """Would this one command change Holdover's files? ``fed``: it is handed paths that may include them."""
    program = _program(argv[0].text)
    args = argv[1:]
    if program in _SHELLS or program in _POWERSHELLS or program in _SCRIPT_RUNNERS:
        script = _script(program, args)
        ps = program in _POWERSHELLS or program in ("iex", "invoke-expression", "cmd")
        fed_text = segment.fed_text if segment.piped and script is None else []
        for text in segment.bodies + fed_text + ([script] if script else []):
            saved = ctx.state()
            denied, _ = _analyze(_lex(text, ps)[0], ctx, depth + 1)
            ctx.restore(saved)
            if denied:
                return True
        if fed and _writes_its_args(argv, ctx.ps):
            return True
        if script is None and not segment.bodies:
            # `bash file.sh` or `... | bash`: what it runs is out of sight
            return mentioned or (segment.piped and segment.fed_named)
        return False
    if program in _FEEDERS:
        inner = _fed_command(program, args)
        if fed and _writes_its_args(inner, ctx.ps):
            return True
        return bool(inner) and _segment_denies(inner, segment, ctx, depth + 1, mentioned, False)
    if program in _BLOCK_RUNNERS:
        script = _block(args)
        if fed and _writes_its_args(argv, True):
            return True
        saved = ctx.state()
        denied, _ = _analyze(_lex(script, True)[0], ctx, depth + 1)
        ctx.restore(saved)
        return denied
    if program in ("python", "python3", "py", "pythonw") and _is_our_cli(args):
        return False
    if program == "holdover" and _is_our_program(argv[0].text):
        return False
    if program == "find":
        return _find_denies(args, ctx, mentioned)
    if program == "git":
        return _git_denies(args, ctx, mentioned)
    if program == "tar":
        return _tar_denies(args, ctx, mentioned)
    if program == "rsync":
        return _rsync_denies(args, ctx, mentioned)
    plain = [w for w in _counted(args) if not w.text.startswith("-")]
    if program in _DELETERS or program in _MOVERS:
        excluded = []
        for k, word in enumerate(args[:-1]):
            if word.text.lower() == "-exclude":
                excluded += args[k + 1].text.split(",")
        if ctx.dir_name and any(_glob_matches(e.strip(" '\"/\\"), ctx.dir_name, True) for e in excluded):
            plain = [w for w in plain if not w.glob]  # Remove-Item * -Exclude .holdover
            plain = [w for w in plain if w.text.lower() not in [e.lower() for e in excluded]]
            if not any(ctx.reach(w) or ctx.mentions(w) for w in plain):
                return False
        if segment.piped and fed and not [w for w in plain if not w.text.startswith("-")]:
            return True  # `Get-ChildItem | Remove-Item`: it deletes what it's handed
    if program in _DELETERS and any(ctx.reach(w) for w in plain):
        return True  # deleting a folder that holds the ledger
    if program in _MOVERS and any(ctx.reach(w) for w in plain[:-1]):
        return True
    if fed and _writes_its_args(argv, ctx.ps):
        return True  # sed -i ... $(grep -rl x .)
    if program in _COPIERS:
        sources, dest = _split_copy(program, _counted(args))
        if program == "zip" and any(t.text == "--move" or re.fullmatch(r"-[a-zA-Z]*m[a-zA-Z]*", t.text)
                                    for t in args) and any(ctx.reach(w) for w in sources):
            return True  # zip -m deletes what it archived
        if dest is None:
            return False
        where = ctx.reach(dest)
        if ctx.mentions(dest) or where == "inside":
            return True
        if program == "robocopy" and where and any(w.text.lower() in ("/mir", "/purge", "/move", "/mov")
                                                   for w in args):
            return True
        return where == "ancestor" and any(ctx.mentions(w) for w in sources)
    if not mentioned:
        return False
    if program == "sort":
        for k, word in enumerate(args):
            text = word.text
            value = None
            if text.startswith("--output"):
                value = text.split("=", 1)[1] if "=" in text else (args[k + 1].text if k + 1 < len(args) else "")
            elif re.fullmatch(r"-[a-zA-Z]*o.*", text):
                after = text[text.index("o") + 1:]
                value = after or (args[k + 1].text if k + 1 < len(args) else "")
            if value is not None and (ctx.mentions(_Word(value)) or ctx.reach(_Word(value)) == "inside"):
                return True
        return False
    if program in _READ_UNLESS:
        return any(_READ_UNLESS[program].match(w.text) for w in args)
    return program not in _READ_ONLY


_VAR_USE = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)")


def _defines(segment: _Segment) -> list:
    """Variable names a command sets: `X=...`, `export X=...`, `for X in ...`, `read X`, PowerShell `$X = ...`."""
    words = [w.text for w in segment.words]
    names = [t.split("=", 1)[0] for t in words if _ASSIGN.match(t)]
    if len(words) >= 2 and words[0] in ("for", "foreach", "select"):
        names.append(words[1].lstrip("($"))
    if words and words[0] == "read":
        names += [t for t in words[1:] if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", t)]
    if len(words) >= 2 and words[0].startswith("$") and words[1] == "=":
        names.append(words[0][1:])
    return names


def _analyze(tree: _Tree, ctx: _Context, depth: int = 0, tainted: set | None = None) -> tuple:
    """(would it change Holdover's files, does it name them)."""
    if depth > 16:
        return True, True
    tainted = set() if tainted is None else tainted
    sub_named = sub_lists = False
    for sub in tree.subs:
        saved = ctx.state()
        denied, named = _analyze(sub, ctx, depth + 1, set(tainted))
        ctx.restore(saved)  # $(...) and (...) run in a subshell; a cd there doesn't move this one
        if denied:
            return True, True
        sub_named = sub_named or named  # $(echo .holdover) hands the path to the outer command
        sub_lists = sub_lists or any(_lists_protected(_argv(seg.words), ctx, _segment_mentions(seg, ctx))
                                     for seg in sub.segments)
    named_any, cd_into, pipeline_lists = sub_named, False, False
    pipe_text, pipe_named = [], False
    for segment in tree.segments:
        if not segment.piped:
            pipeline_lists, pipe_text, pipe_named = False, [], False
        segment.fed_text, segment.fed_named = list(pipe_text), pipe_named
        argv = _argv(segment.words)
        uses_tainted = any(m.group(1) in tainted for w in segment.words + segment.writes
                           for m in _VAR_USE.finditer(w.text))
        mentioned = sub_named or cd_into or uses_tainted or _segment_mentions(segment, ctx)
        named_any = named_any or mentioned
        for target in segment.writes:
            if target.text.lower() in _HARMLESS_TARGETS:
                continue
            if cd_into or ctx.mentions(target) or ctx.reach(target) == "inside":
                return True, True
        if argv and _segment_denies(argv, segment, ctx, depth, mentioned, pipeline_lists or sub_lists):
            return True, True
        if mentioned:
            tainted.update(_defines(segment))
        program = _program(argv[0].text) if argv else ""
        if program in _CD:
            places = [w for w in argv[1:] if not w.text.startswith("-")]
            if any(ctx.mentions(w) for w in places):
                cd_into = True
            ctx.change_dir(places[0] if places else None)
        elif program in ("shopt", "setopt") and any(w.text.lower() in ("dotglob", "globdots", "glob_dots")
                                                    for w in argv[1:]) and "-u" not in [w.text for w in argv]:
            ctx.dotglob = True
        elif not argv and any(w.text.startswith("GLOBIGNORE=") and w.text != "GLOBIGNORE=" for w in segment.words):
            ctx.dotglob = True  # a non-empty GLOBIGNORE makes * match dot files
        pipeline_lists = pipeline_lists or _lists_protected(argv, ctx, mentioned)
        pipe_text += segment.bodies + [" ".join(w.text for w in argv[1:])] if argv and _program(
            argv[0].text) in ("echo", "printf", "write-output", "cat") else segment.bodies
        pipe_named = pipe_named or mentioned
    return False, named_any


def _segment_mentions(segment: _Segment, ctx: _Context) -> bool:
    return (any(ctx.mentions(w) for w in _named_words(segment.words))
            or any(ctx.mentions(w) for w in segment.writes)
            or any(ctx.text_mentions(b) for b in segment.bodies))


def shell_writes_protected(command: str, names: list, ledger_path: Path, base: Path | None = None,
                           paths=None, powershell: bool = False) -> bool:
    """True when a shell command might change Holdover's files.

    ``powershell`` reads the command as PowerShell: backtick escapes, ``\\`` as a
    folder separator, and globs that also match dot files. A command too deep or
    too odd to read is refused rather than let through.
    """
    if not command:
        return False
    try:
        ctx = _Context(names, ledger_path, base, paths, powershell)
        tree, _ = _lex(command, powershell)
        denied, _ = _analyze(tree, ctx)
        return denied
    except (RecursionError, ValueError, OSError, MemoryError):
        return True


_PATH_KEY = re.compile(r"path|^file$|^filename$|dir|folder|^source$|^src$|dest|target|location", re.I)


def mcp_writes_protected(tool: str, tool_input, base: Path, paths: list, names: list, ledger_path: Path) -> bool:
    """An MCP tool that sounds like it writes, pointed at the ledger or its folder."""
    if not tool.startswith("mcp__") or not _MCP_WRITE.search(tool.rsplit("__", 1)[-1]):
        return False
    stack = [("", tool_input)]
    while stack:
        key, value = stack.pop()
        if isinstance(value, dict):
            stack.extend((str(k), v) for k, v in value.items())
        elif isinstance(value, list):
            stack.extend((key, v) for v in value)
        elif isinstance(value, str) and _PATH_KEY.search(key) and len(value) < 4096:
            if path_is_protected(value, base, paths):
                return True
    return False


def test_clock_named(command: str) -> bool:
    return "holdover_test_clock" in _flatten(command or "").lower()
