"""Decide whether a submitted prompt is an ask, and what kind.

Claude Code runs the UserPromptSubmit hook for more than what a person types:
messages from other sessions, finished background tasks, scheduled-task runs
and subagent reports arrive the same way, and the hook input doesn't say which
is which. Those arrive wrapped in a tag (``<task-notification>``,
``<cross-session-message ...>`` and so on), so a prompt that opens with a known
wrapper, or is one wrapped custom element, is treated as machine traffic.

Rules, in order:

1. ``!noask`` anywhere at the start -> not logged.
2. ``!ask`` at the start -> logged as a task, no questions asked.
3. Machine traffic (one wrapped element, or a configured skip pattern) -> not logged.
4. A short acknowledgement ("ok", "thanks", "go", "yes") -> not logged; those
   answer an earlier ask rather than make a new one.
5. ``/receipts ...`` (this plugin's own command) -> not logged.
6. Otherwise logged. A question with no request in it is kind ``question``
   (closed automatically by the answer); everything else is kind ``task``.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

ACKS = {
    "ok", "okay", "k", "kk", "okk", "cool", "great", "nice", "perfect", "awesome",
    "thanks", "thank you", "thx", "ty", "cheers", "sounds good", "got it",
    "yes", "y", "yep", "yeah", "yup", "sure", "no", "n", "nope", "nah",
    "go", "go ahead", "go for it", "do it", "continue", "keep going", "proceed",
    "lgtm", "ship it", "done", "approved", "agreed", "right", "correct",
}

_WRAPPED = re.compile(r"^\s*<([A-Za-z][\w:\-]*)(\s[^>]*)?>.*</\1>\s*$", re.S)
_SELF_CLOSING = re.compile(r"^\s*<([A-Za-z][\w:\-]*)(\s[^>]*)?/>\s*$", re.S)
_PASTED = re.compile(r"<pasted_content[^>]*>.*?</pasted_content[^>]*>", re.S)
# Tags people legitimately type or that wrap their own pasted text.
_HUMAN_TAGS = {"pasted_content"}

_REQUEST_OPENERS = re.compile(
    r"^\s*(?:hey[,!]?\s+|hi[,!]?\s+|so[,]?\s+|also[,]?\s+|and\s+|ok(?:ay)?[,]?\s+|now[,]?\s+)*"
    r"(?:please|pls|can you|could you|would you|will you|can we|could we|let's|lets|"
    r"i want you to|i need you to|i'd like you to|make sure|go ahead and|"
    r"why don't you|how about you)\b",
    re.I,
)

_IMPERATIVE_VERBS = {
    "add", "build", "bump", "change", "check", "clean", "commit", "configure", "convert",
    "create", "debug", "delete", "deploy", "document", "draft", "edit", "enable", "disable",
    "find", "finish", "fix", "generate", "implement", "improve", "install", "investigate",
    "make", "merge", "migrate", "move", "optimize", "port", "push", "refactor", "release",
    "remove", "rename", "replace", "rerun", "research", "restore", "revert", "review",
    "rewrite", "run", "send", "set", "setup", "ship", "split", "start", "stop", "summarize",
    "test", "translate", "update", "upgrade", "use", "verify", "write", "draw", "plan",
    "prepare", "publish", "scan", "audit", "sort", "organize", "upload", "download", "log",
    "track", "schedule", "book", "email", "reply", "post", "open", "close", "turn", "put",
}


@dataclass
class Verdict:
    is_ask: bool
    kind: str = "task"
    reason: str = ""
    text: str = ""


def _normalize(text: str) -> str:
    text = text.lower().strip()
    text = re.sub(r"[\s.!,:;]+$", "", text)
    text = re.sub(r"^[\s.!,:;]+", "", text)
    return re.sub(r"\s+", " ", text)


def collapse_pasted(text: str) -> str:
    """Replace pasted blocks with a short marker so the ledger stays small."""
    return _PASTED.sub(lambda m: f"[pasted {len(m.group(0))} chars]", text)


# Wrappers Claude Code and its tools put around messages nobody typed.
MACHINE_TAGS = {
    "task-notification", "cross-session-message", "scheduled-task", "agent-message",
    "local-command-stdout", "local-command-stderr", "local-command-caveat",
    "command-name", "command-message", "command-args", "system-reminder",
    "coordinator-relay", "wake", "bash-input", "bash-stdout", "bash-stderr",
    "user-prompt-submit-hook", "teammate-message", "subagent-report",
}
_LEADING_TAG = re.compile(r"^\s*<([A-Za-z][\w:\-]*)[\s/>]")


def is_machine_message(text: str) -> bool:
    """True for traffic from a tool or another session rather than a person.

    A message that opens with a known wrapper is machine traffic even when more
    follows it. Otherwise only a single wrapped element whose tag isn't plain
    HTML (custom tags have a dash or underscore) counts, so a person who types
    ``<div>fix the header</div>`` still gets their ask logged.
    """
    lead = _LEADING_TAG.match(text)
    if lead and lead.group(1).lower() in MACHINE_TAGS:
        return True
    for pattern in (_WRAPPED, _SELF_CLOSING):
        match = pattern.match(text)
        if not match:
            continue
        tag = match.group(1).lower()
        if tag not in _HUMAN_TAGS and ("-" in tag or "_" in tag or ":" in tag):
            return True
    return False


def looks_like_question(text: str) -> bool:
    stripped = text.strip()
    if not stripped.endswith("?"):
        return False
    if _REQUEST_OPENERS.match(stripped):
        return False
    first = re.split(r"[\s,]+", stripped.lower(), maxsplit=1)[0]
    return first not in _IMPERATIVE_VERBS


def classify(prompt: str, skip_patterns=None, extra_acks=None) -> Verdict:
    text = (prompt or "").strip()
    if not text:
        return Verdict(False, reason="empty")
    lowered = text.lower()
    if lowered.startswith("!noask"):
        return Verdict(False, reason="opted out with !noask")
    if lowered.startswith("!ask"):
        body = text[4:].strip(" :-") or text
        return Verdict(True, kind="task", reason="forced with !ask", text=collapse_pasted(body))
    if is_machine_message(text):
        return Verdict(False, reason="message from a tool or another session")
    for pattern in skip_patterns or []:
        try:
            if re.search(pattern, text):
                return Verdict(False, reason=f"matched skip pattern {pattern!r}")
        except re.error:
            continue
    acks = ACKS | {_normalize(a) for a in (extra_acks or [])}
    if _normalize(text) in acks:
        return Verdict(False, reason="acknowledgement")
    if lowered.startswith("/receipts"):
        return Verdict(False, reason="receipts command")
    body = collapse_pasted(text)
    kind = "question" if looks_like_question(body) else "task"
    return Verdict(True, kind=kind, reason="prompt", text=body)
