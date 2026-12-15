"""Decide whether a tool call or a proof command would change Holdover's own files.

Used by the PreToolUse hook (Claude's Write/Edit/Bash/PowerShell/MCP tools) and
by ``close``/``evidence``/``expect`` before Holdover runs a ``--cmd`` proof, so a
proof command can't be used to get around the hook.

The rule for shell commands is an allowlist: a command that names the ledger,
its folder or its config may only read. Every segment of it must start with a
known read-only program (``cat``, ``grep``, ``Get-Content``, ``git log``, the
``holdover`` CLI...) and nothing may be redirected into the ledger. This is a
guard against mistakes and casual edits, not a sandbox: a process with shell
access can still build a path Holdover never sees.
"""
from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path

WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
SHELL_TOOLS = {"Bash", "PowerShell"}
# MCP tools whose name says they change files (a filesystem server's write_file, move_file...).
_MCP_WRITE = re.compile(r"write|edit|create|move|rename|delete|remove|append|patch|copy|replace|upload|save", re.I)

# Programs that only read. Anything else is refused when the command names the ledger.
_READ_ONLY = {
    "cat", "head", "tail", "less", "more", "grep", "egrep", "fgrep", "rg", "ag", "wc", "ls", "dir", "type",
    "stat", "file", "du", "jq", "cut", "nl", "od", "hexdump", "sha256sum", "sha1sum", "md5sum", "shasum",
    "cd", "pwd", "echo", "printf", "true", "false", "test", "[", "[[", "realpath", "readlink", "basename", "dirname",
    "fi", "for", "done", "esac",
    "holdover", "holdover.cmd",
    # PowerShell and cmd.exe
    "get-content", "gc", "select-string", "sls", "get-childitem", "gci", "test-path", "get-item", "gi",
    "get-filehash", "resolve-path", "write-output", "write-host", "findstr", "set-location", "sl",
}
# git subcommands that can't change files in the working tree (pull, checkout, clean and the like can).
_GIT_READ = {"status", "diff", "log", "show", "ls-files", "check-ignore", "blame", "grep", "add", "commit", "push",
             "fetch", "remote", "branch", "tag", "rev-parse", "config"}
# Programs that read, unless given an option that writes a file.
_READ_UNLESS_OUTPUT = {"sort"}
_OUTPUT_OPTION = re.compile(r"(?:^|\s)(?:-[a-zA-Z]*o\S*|--output\S*)")
# Run a command inside the command, which the first-word check can't see.
_SUBSTITUTION = re.compile(r"\$\(|`|<\(|>\(")
_GIT_CLEAN_IGNORED = re.compile(r"\bgit\s+clean\b[^;&|\n]*\s-[a-zA-Z]*[xX]")
# The CLI itself when the plugin isn't loaded: "<python>" "<plugin>/bin/holdover" ...
_CLI_BY_PATH = re.compile(
    r"""(?:^|(?<=[;&|\n]))\s*(?:"[^"\n$`]*python[0-9.]*(?:\.exe)?"|[^\s"';&|$`]*python[0-9.]*(?:\.exe)?)"""
    r"""\s+(?:"[^"\n$`]*[\\/]bin[\\/]holdover"|[^\s"';&|$`]*[\\/]bin[\\/]holdover)(?=\s|$)""", re.I)
# Words that run the next word as the command.
_PREFIX_WORDS = {"command", "builtin", "time", "nice", "if", "then", "else", "elif", "do", "while", "until", "!"}
# find is read-only unless one of these turns it into a writer.
_FIND_WRITES = re.compile(r"\s-(?:delete|exec|execdir|ok|okdir|fprint0?|fprintf|fls)\b")
_SEGMENT_SPLIT = re.compile(r"\|\||&&|[|;&\n]")
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=\S*$")
# Redirects that write nowhere that matters.
_HARMLESS_REDIRECTS = re.compile(r"\d*>&\d|\d*>>?\s*/dev/null\b|\d*>>?\s*\$null\b|\d*>>?\s*NUL\b", re.I)
_GLOB = re.compile(r"[*?\[]")


def _flatten(command: str, backslashes: bool = True) -> str:
    """The command with quoting removed, so ``.hold''over`` and ``.hold`over`` read as ``.holdover``.

    Backslashes are escapes in bash but folder separators on Windows, so callers
    look at the text both with and without them.
    """
    return re.sub(r"['\"`\\]" if backslashes else r"['\"`]", "", command)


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


def _braces(token: str) -> list:
    """Expand one level of bash braces, so ``.{holdover,x}`` reads as ``.holdover`` and ``.x``."""
    match = re.search(r"\{([^{}]*,[^{}]*)\}", token)
    if not match:
        return [token]
    return [token[:match.start()] + choice + token[match.end():] for choice in match.group(1).split(",")]


def _glob_matches(pattern: str, name: str, hidden: bool) -> bool:
    if name.startswith(".") and not pattern.startswith(".") and not hidden:
        return False  # bash globs skip dot files unless the pattern starts with a dot
    return fnmatch.fnmatchcase(name.lower(), pattern.lower())


def _glob_hits(token: str, base: Path | None, paths: list, hidden: bool = False) -> bool:
    """Would the shell expand this glob to the ledger, its folder, or the folder's files?"""
    parts = [c for c in token.replace("\\", "/").split("/") if c not in ("", ".")]
    # A dot-folder pattern anywhere (``../.h*``, ``.[h]oldover``): cd can move where it lands.
    if any(_GLOB.search(c) and _glob_matches(c, ".holdover", hidden) for c in parts):
        return True
    if base is None:
        return False
    for target in paths:
        try:
            target = Path(target)
            whole = target.as_posix() if os.path.isabs(token) else os.path.relpath(target, base)
        except ValueError:
            continue  # another drive
        names = [c for c in str(whole).replace("\\", "/").split("/") if c not in ("", ".")]
        if os.path.isabs(token):
            names = names[1:] if names and names[0].endswith(":") else names
            names = [n for n in names if n]
        if parts and len(parts) <= len(names) and all(
                _glob_matches(pat, name, hidden) for pat, name in zip(parts, names)):
            return True
    return False


# Options that name a folder to leave alone, not to touch.
_EXCLUDE = re.compile(r"^--?(?:exclude|ignore|exclude-dir|skip)(?:=|$)", re.I)


def _quiet_quoted_globs(command: str) -> str:
    """Quoted or escaped glob characters are literal to the shell, so hide them from the glob check."""
    def calm(match):
        return re.sub(r"[*?\[]", "_", match.group(0))
    return re.sub(r"'[^']*'|\"[^\"]*\"|\\[*?\[]", calm, command)


def mentions(command: str, names: list, ledger_path: Path, base: Path | None = None, paths=None,
             hidden: bool = False) -> bool:
    """Does the command name the ledger or its folder, directly, in braces, or through a glob that reaches it?"""
    flat = _flatten(_quiet_quoted_globs(command), backslashes=False)
    tokens = [t for t in re.split(r"\s+", flat) if t and not _EXCLUDE.match(t)]
    for token in tokens:
        for variant in _braces(token):
            flat = re.sub(r"\\", "", variant).lower()  # bash escapes: .hold\over
            kept = variant.lower()
            if any(name.lower() in text for name in names for text in (flat, kept)) \
                    or str(ledger_path).lower() in kept:
                return True
            if _GLOB.search(variant) and _glob_hits(variant, base, paths or [], hidden):
                return True
    return False


def _program(segment: str) -> list:
    words = [w for w in segment.strip().split() if w]
    while words and (_ASSIGN.match(words[0]) or words[0] in _PREFIX_WORDS):
        words.pop(0)
    return words


def _segment_reads_only(segment: str) -> bool:
    words = _program(segment)
    if not words:
        return True
    program = os.path.basename(words[0].replace("\\", "/")).lower()
    if program.endswith(".exe"):
        program = program[:-4]
    if program == "git":
        sub = next((w for w in words[1:] if not w.startswith("-")), "")
        return sub.lower() in _GIT_READ and not _OUTPUT_OPTION.search(segment)
    if program in _READ_UNLESS_OUTPUT:
        return not _OUTPUT_OPTION.search(segment)
    if program == "find":
        return not _FIND_WRITES.search(" " + segment)
    if program in {"python", "python3", "py"}:
        # Only the Holdover CLI itself: `python3 ".../bin/holdover" list`.
        return len(words) > 1 and os.path.basename(words[1].replace("\\", "/")).lower() == "holdover"
    return program in _READ_ONLY


def _redirect_targets(flat: str) -> list:
    return [m.group(1) for m in re.finditer(r"\d*>>?\|?\s*([^\s;|&<>]+)", flat)]


def shell_writes_protected(command: str, names: list, ledger_path: Path, base: Path | None = None,
                           paths=None, hidden: bool = False) -> bool:
    """True when a shell command names Holdover's files and might change them.

    ``hidden`` says the shell's globs also match dot files (PowerShell's do).
    """
    if not command:
        return False
    if _GIT_CLEAN_IGNORED.search(command) and Path(ledger_path).exists():
        return True  # .holdover is git-ignored, so `git clean -x` would delete it
    if not mentions(command, names, ledger_path, base, paths, hidden):
        return False
    if _SUBSTITUTION.search(command):
        return True  # $(...) and friends hide a second command; not next to the ledger
    command = _CLI_BY_PATH.sub(" holdover", command)  # the CLI's own fallback hint, "<python>" "<root>/bin/holdover"
    flat = _HARMLESS_REDIRECTS.sub(" ", _flatten(command, backslashes=False))
    if any(mentions(target, names, ledger_path, base, paths, hidden) for target in _redirect_targets(flat)):
        return True
    return not all(_segment_reads_only(seg) for seg in _SEGMENT_SPLIT.split(flat))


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
