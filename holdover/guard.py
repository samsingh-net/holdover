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
    "holdover",
    # PowerShell and cmd.exe
    "get-content", "gc", "select-string", "sls", "get-childitem", "gci", "test-path", "get-item", "gi",
    "get-filehash", "resolve-path", "write-output", "write-host", "findstr", "set-location", "sl",
    "push-location", "pop-location", "chdir", "measure-object", "select-object", "where-object",
    "convertfrom-json", "format-list", "format-table",
}
# Read-only unless an option makes them write a file or run a program.
_READ_UNLESS = {"sort": re.compile(r"^(?:-[a-zA-Z]*o.*|--output.*)$"),
                "rg": re.compile(r"^--pre(?:=.*)?$")}
# git subcommands that can't change Holdover's files in the working tree (pull, checkout, clean... can).
_GIT_READ = {"status", "diff", "log", "show", "ls-files", "check-ignore", "blame", "grep", "add", "commit",
             "push", "fetch", "rev-parse", "shortlog", "describe"}
_GIT_RUNS_OR_WRITES = re.compile(r"^(?:--output(?:=.*)?|-O.*|--open-files-in-pager(?:=.*)?|--ext-diff)$")
_GIT_GLOBAL_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix",
                          "--config-env", "--exec-path"}
# Words that run the next word as the command.
_PREFIX_WORDS = {"command", "builtin", "time", "nice", "nohup", "exec", "if", "then", "else", "elif", "do",
                 "while", "until", "!", "{", "."}
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_CD = {"cd", "pushd", "set-location", "sl", "push-location", "chdir"}
# Programs that delete or move what they're given, folders and all.
_DELETERS = {"rm", "rmdir", "rd", "del", "erase", "remove-item", "ri", "rimraf", "trash", "shred", "srm", "unlink"}
_MOVERS = {"mv", "move", "move-item", "mi", "ren", "rename", "rename-item", "rni"}
_COPIERS = {"cp", "copy", "copy-item", "cpi", "xcopy", "robocopy", "zip", "scp"}
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "ash", "busybox", "fish"}
_POWERSHELLS = {"powershell", "pwsh"}
_FIND_WRITES = {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"}
_HARMLESS_TARGETS = {"/dev/null", "/dev/stdout", "/dev/stderr", "nul", "$null", "-"}
# Options whose value names something to leave alone, not to touch.
_EXCLUDE_OPTION = re.compile(r"^--(?:exclude|exclude-dir|exclude-from|ignore|ignore-dir|skip)(=.*)?$", re.I)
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
    __slots__ = ("text", "glob")

    def __init__(self, text: str, glob: bool = False):
        self.text, self.glob = text, glob


class _Segment:
    """One simple command: its words, where its output goes, and any here-document it reads."""

    def __init__(self):
        self.words, self.writes, self.bodies = [], [], []

    def empty(self) -> bool:
        return not (self.words or self.writes or self.bodies)


class _Tree:
    """A parsed command: its simple commands, and the commands it runs inside itself ($(...), `...`)."""

    def __init__(self):
        self.segments, self.subs = [_Segment()], []


def _lex(command: str, ps: bool, i: int = 0, closing: str = "") -> tuple:
    """Split ``command`` from ``i`` like bash (or PowerShell when ``ps``), stopping at ``closing``."""
    tree = _Tree()
    buf: list = []
    word = {"have": False, "glob": False, "pending": None}
    heredocs: list = []
    n = len(command)

    def flush():
        if word["have"]:
            w = _Word("".join(buf), word["glob"])
            kind = word["pending"]
            if kind == "out":
                tree.segments[-1].writes.append(w)
            elif isinstance(kind, tuple):
                heredocs.append((w.text, kind[1], tree.segments[-1]))
            else:
                tree.segments[-1].words.append(w)
            word["pending"] = None
        buf.clear()
        word["have"] = word["glob"] = False

    def next_segment():
        flush()
        if not tree.segments[-1].empty():
            tree.segments.append(_Segment())

    def sub(start: int, close: str) -> int:
        inner, end = _lex(command, ps, start, close)
        tree.subs.append(inner)
        word["have"] = True
        return end

    while i < n:
        c = command[i]
        nxt = command[i + 1] if i + 1 < n else ""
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
        if c == "$" and nxt == "(":
            i = sub(i + 2, ")")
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
                i += 3  # here-string: the next word is data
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
        if c in ";|&":
            next_segment()
            i += 1
            continue
        if c in "*?[":
            word["glob"] = True
        buf.append(c)
        word["have"] = True
        i += 1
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
    if "{" not in text:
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

class _Context:
    def __init__(self, names, ledger_path, base, paths, ps):
        self.names = [n.lower() for n in names]
        self.ledger_path = Path(ledger_path)
        self.ledger_text = str(ledger_path).lower()
        self.base = Path(base) if base is not None else None
        self.paths = list(paths or [])
        self.ps = ps
        self.dir_name = names[1] if len(names) > 1 else None
        self.split = re.compile(r"[\\/]" if (ps or os.name == "nt") else r"/")
        self.targets = [self._parts(os.path.realpath(p)) for p in self.paths]
        self.base_parts = self._parts(os.path.realpath(self.base)) if self.base is not None else None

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
        if self.base is None:
            return None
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
            return _glob_matches(pattern, name, self.ps)
        return os.path.normcase(pattern) == name

    def mentions(self, word: _Word) -> bool:
        if len(word.text) > 4096:
            return True
        for variant in _braces(word.text):
            low = variant.lower()
            if self.ledger_text in low:
                return True
            for text in (low, low.replace("^", ""), low.replace("\\", "")):
                if any(name in text for name in self.names):
                    return True
            if word.glob and self.dir_name and any(
                    _GLOB.search(piece) and _glob_matches(piece, self.dir_name, self.ps)
                    for piece in self.split.split(variant)):
                return True  # .h*, ../.[h]oldover: wherever cd has taken the shell
            if self.base is not None and not word.glob and path_is_protected(variant, self.base, self.paths):
                return True
        return word.glob and self.reach(word) == "inside"

    def text_mentions(self, text: str) -> bool:
        low = text.lower()
        return self.ledger_text in low or any(name in low for name in self.names)


# ---- the rules ------------------------------------------------------------------------------------------

def _program(text: str) -> str:
    name = os.path.basename(text.replace("\\", "/")).lower()
    for suffix in (".exe", ".cmd", ".bat", ".com"):
        if name.endswith(suffix):
            return name[:-len(suffix)]
    return name


def _argv(words: list) -> list:
    words = list(words)
    while words:
        head = words[0].text
        if _ASSIGN.match(head) or head in _PREFIX_WORDS:
            words.pop(0)
        elif head == "env":
            words.pop(0)
            while words and (words[0].text.startswith("-") or _ASSIGN.match(words[0].text)):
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


def _is_our_cli(args: list) -> bool:
    """`python3 <plugin>/bin/holdover ...` or `python -m holdover ...`, as the CLI hint spells it."""
    rest = [w.text for w in args]
    while rest and rest[0].startswith("-") and rest[0] != "-m":
        rest.pop(0)  # py -3, python -I
    if len(rest) >= 2 and rest[0] == "-m":
        return rest[1] == "holdover"
    if not rest or _program(rest[0]) != "holdover":
        return False
    try:
        return os.path.samefile(rest[0], _OUR_CLI)
    except OSError:
        return False


def _script(program: str, args: list):
    """The command text a shell is told to run (`bash -c "..."`, `cmd /c ...`, `pwsh -Command ...`)."""
    texts = [w.text for w in args]
    if program in _SHELLS:
        for k, text in enumerate(texts):
            if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", text):
                return texts[k + 1] if k + 1 < len(texts) else ""
        return None
    if program == "cmd":
        for k, text in enumerate(texts):
            if text.lower() in ("/c", "/k", "//c", "//k"):
                return " ".join(texts[k + 1:])
        return None
    if program in _POWERSHELLS:
        for k, text in enumerate(texts):
            low = text.lower()
            if low in ("-encodedcommand", "-enc", "-e", "-ec") and k + 1 < len(texts):
                try:
                    return base64.b64decode(texts[k + 1]).decode("utf-16-le")
                except (ValueError, UnicodeDecodeError):
                    return None
            if low.startswith("-c") and "-command".startswith(low):
                return " ".join(texts[k + 1:])
        return None
    if program == "eval":
        return " ".join(texts)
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


def _find_denies(args: list, ctx: _Context, mentioned: bool) -> bool:
    texts = [w.text for w in args]
    if not any(t in _FIND_WRITES for t in texts):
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
    if "!" in texts or "-not" in texts:
        return True  # a negated test hands everything else, the ledger included, to the action
    names = [Path(p).name for p in ctx.paths]
    relative = []
    for p in ctx.paths:
        try:
            relative.append("./" + Path(os.path.relpath(p, ctx.base)).as_posix())
        except ValueError:
            pass
    tested = False
    for k, text in enumerate(texts[:-1]):
        value = texts[k + 1]
        if text in ("-name", "-iname"):
            tested = True
            if any(_glob_matches(value, name, True) for name in names):
                return True
        elif text in ("-path", "-ipath", "-wholename", "-iwholename"):
            tested = True
            if any(_glob_regex(value, True).fullmatch(r) for r in relative):
                return True
        elif text in ("-regex", "-iregex"):
            return True  # not worth guessing
    return not tested


def _git_denies(args: list, ctx: _Context, mentioned: bool) -> bool:
    texts = [w.text for w in args]
    k = 0
    while k < len(texts) and texts[k].startswith("-"):
        k += 2 if texts[k] in _GIT_GLOBAL_WITH_VALUE else 1
    sub = texts[k].lower() if k < len(texts) else ""
    rest = args[k + 1:]
    rest_texts = texts[k + 1:]
    ledger_there = ctx.ledger_path.exists()
    short = "".join(t[1:] for t in rest_texts if t.startswith("-") and not t.startswith("--"))
    if sub == "clean":
        if "n" in short or "--dry-run" in rest_texts:
            return False
        if not (ledger_there and ("x" in short or "X" in short)):
            return mentioned
        # .holdover is git-ignored, so `git clean -x` deletes it unless told to leave it.
        excluded, specs, skip = [], [], False
        for j, word in enumerate(rest):
            if skip:
                skip = False
                continue
            text = word.text
            if text in ("-e", "--exclude"):
                excluded.append(rest_texts[j + 1] if j + 1 < len(rest_texts) else "")
                skip = True
            elif text.startswith("--exclude="):
                excluded.append(text.split("=", 1)[1])
            elif text.startswith("-e") and not text.startswith("--"):
                excluded.append(text[2:])
            elif not text.startswith("-"):
                specs.append(word)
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
    mode, target = None, None
    for k, text in enumerate(texts):
        if text.startswith("--file="):
            target = text.split("=", 1)[1]
        elif text in ("--file", "-f") and k + 1 < len(texts):
            target = texts[k + 1]
        elif text.startswith("--"):
            if text in ("--create", "--list", "--diff", "--compare"):
                mode = mode or "read"
            elif text in ("--extract", "--get", "--append", "--update", "--delete", "--concatenate"):
                mode = "write"
        elif text.startswith("-") or (k == 0 and re.fullmatch(r"[A-Za-z]+", text)):
            letters = text.lstrip("-")
            if any(ch in letters for ch in "xrAu"):
                mode = "write"
            elif any(ch in letters for ch in "ctd"):
                mode = mode or "read"
            if "f" in letters:
                after = letters[letters.index("f") + 1:]
                target = after if after else (texts[k + 1] if k + 1 < len(texts) else None)
    if target and (ctx.mentions(_Word(target)) or ctx.reach(_Word(target)) == "inside"):
        return True
    return False if mode == "read" else mentioned


def _rsync_denies(args: list, ctx: _Context, mentioned: bool) -> bool:
    texts = [w.text for w in args]
    sources, dest = _split_copy("rsync", _counted(args))
    if dest is None:
        return False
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


def _segment_denies(argv: list, segment: _Segment, ctx: _Context, depth: int, mentioned: bool) -> bool:
    program = _program(argv[0].text)
    args = argv[1:]
    if program in _SHELLS or program in _POWERSHELLS or program in ("cmd", "eval"):
        script = _script(program, args)
        for text in segment.bodies + ([script] if script else []):
            denied, _ = _analyze(_lex(text, program in _POWERSHELLS)[0], ctx, depth + 1)
            if denied:
                return True
        if script is None and not segment.bodies:
            return mentioned  # `bash file.sh`: what it runs is out of sight
        return False
    if program in ("python", "python3", "py", "pythonw") and _is_our_cli(args):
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
    if program in _DELETERS and any(ctx.reach(w) for w in plain):
        return True  # deleting a folder that holds the ledger
    if program in _MOVERS and any(ctx.reach(w) for w in plain[:-1]):
        return True
    if program in _COPIERS:
        sources, dest = _split_copy(program, _counted(args))
        if dest is None:
            return False
        where = ctx.reach(dest)
        if ctx.mentions(dest) or where == "inside":
            return True
        if program == "robocopy" and where and any(w.text.lower() in ("/mir", "/purge") for w in args):
            return True
        return where == "ancestor" and any(ctx.mentions(w) for w in sources)
    if not mentioned:
        return False
    if program in _READ_UNLESS:
        return any(_READ_UNLESS[program].match(w.text) for w in args)
    return program not in _READ_ONLY


def _analyze(tree: _Tree, ctx: _Context, depth: int = 0) -> tuple:
    """(would it change Holdover's files, does it name them)."""
    if depth > 8:
        return True, True
    mentioned = False
    for sub in tree.subs:
        denied, named = _analyze(sub, ctx, depth + 1)
        if denied:
            return True, True
        mentioned = mentioned or named  # $(echo .holdover) hands the path to the outer command
    cd_into = False
    for segment in tree.segments:
        if any(ctx.mentions(w) for w in _counted(segment.words)) or any(ctx.mentions(w) for w in segment.writes) \
                or any(ctx.text_mentions(b) for b in segment.bodies):
            mentioned = True
        argv = _argv(segment.words)
        if argv and _program(argv[0].text) in _CD and any(ctx.mentions(w) for w in argv[1:]):
            cd_into = True
    for segment in tree.segments:
        for target in segment.writes:
            if target.text.lower() in _HARMLESS_TARGETS:
                continue
            if cd_into or ctx.mentions(target) or ctx.reach(target) == "inside":
                return True, True
        argv = _argv(segment.words)
        if argv and _segment_denies(argv, segment, ctx, depth, mentioned or cd_into):
            return True, True
    return False, mentioned


def shell_writes_protected(command: str, names: list, ledger_path: Path, base: Path | None = None,
                           paths=None, powershell: bool = False) -> bool:
    """True when a shell command might change Holdover's files.

    ``powershell`` reads the command as PowerShell: backtick escapes, ``\\`` as a
    folder separator, and globs that also match dot files.
    """
    if not command:
        return False
    ctx = _Context(names, ledger_path, base, paths, powershell)
    tree, _ = _lex(command, powershell)
    denied, _ = _analyze(tree, ctx)
    return denied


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
