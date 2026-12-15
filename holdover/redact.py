"""Strip obvious secrets before anything is written to the ledger.

The ledger stores prompt text, command lines and command output. People paste
keys into prompts by accident, and test output can echo environment values, so
every string that goes into the ledger passes through ``redact`` first.

This is a safety net, not a guarantee: it catches common key shapes and
``name=value`` secrets. Don't treat the ledger as a place for secrets.
"""
from __future__ import annotations

import re

_MASK = "[REDACTED]"

# Well-known token shapes. Order matters only for readability.
_TOKEN_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{16,}"),          # Anthropic
    re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{20,}"),     # OpenAI-style
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),           # GitHub tokens
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),                   # AWS access key id
    re.compile(r"\bASIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[abposr]-[A-Za-z0-9\-]{10,}"),       # Slack
    re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"),             # Google API key
    re.compile(r"\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{16,}"),  # Stripe
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),  # JWT
    re.compile(r"\bglpat-[A-Za-z0-9_\-]{20,}"),           # GitLab
    re.compile(r"\bnpm_[A-Za-z0-9]{36}\b"),               # npm
    re.compile(r"\bhf_[A-Za-z0-9]{30,}\b"),               # Hugging Face
    re.compile(r"\bSG\.[A-Za-z0-9_\-]{16,}\.[A-Za-z0-9_\-]{16,}"),  # SendGrid
    re.compile(r"\bwhsec_[A-Za-z0-9+/=]{20,}"),           # webhook signing secrets
    re.compile(r"\bAccountKey=[A-Za-z0-9+/=]{20,}"),      # Azure storage connection strings
]

# Secrets in a link's query string (?sig=..., &X-Amz-Signature=..., ?key=...).
_QUERY = re.compile(
    r"(?i)([?&](?:sig|signature|x-amz-signature|x-amz-credential|x-amz-security-token|key|api_key|apikey|"
    r"token|access_token|refresh_token|client_secret|session|sessionid)=)[^&#\s\"']+")

# curl -u user:password, curl --user user:password
_CURL_USER = re.compile(r"(?i)(\bcurl\b[^\n|;]*?\s(?:-[a-z]*u|--user)(?:\s*|=)['\"]?)([^\s:'\"]+):([^\s'\"]+)")

# "Bearer <token>" / "Basic <base64>" in headers or curl lines.
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=\-]{12,}")

# Command-line flags: --password hunter2, --api-key=abc, -p's cousins are too vague to catch.
# Name parts are bounded ({0,40}) so a long run of hyphens can't make the match slow.
_FLAG = re.compile(
    r"(?i)(?<![A-Za-z0-9_\-])(--?[A-Za-z0-9_\-]{0,40}(?:password|passwd|secret|token|api[_\-]?key|access[_\-]?key)[A-Za-z0-9_\-]{0,40})"
    r"(\s+|=)"
    r"(\"[^\"]*\"|'[^']*'|[^\s\-][^\s]*)"
)

# name=value / name: value where the name says it's a secret.
_ASSIGNMENT = re.compile(
    r"(?i)\b([A-Za-z0-9_\-]{0,40}(?:password|passwd|pwd|secret|token|api[_\-]?key|access[_\-]?key|private[_\-]?key|"
    r"client[_\-]?secret|session[_\-]?(?:id|key|cookie))[A-Za-z0-9_\-]{0,40})"
    r"([\"']?\s*[:=]\s*)"
    r"(\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)

# Flags that point at a secret rather than hold one (--token-file path).
_NOT_SECRET = re.compile(r"(?i)[_\-](?:file|path|dir|env|name)$")

# URLs with credentials in them: https://user:pass@host (the password may itself hold an @).
_URL_CREDS = re.compile(r"(?i)\b([a-z][a-z0-9+.\-]{0,20}://)([^/\s:@]+):([^/\s]+)@(?=[^/\s@]+(?:[/\s:]|$))")


def redact(text: str | None) -> str:
    """Return ``text`` with secret-looking substrings masked."""
    if not text:
        return text or ""
    out = text
    for pattern in _TOKEN_PATTERNS:
        out = pattern.sub(_MASK, out)
    out = _BEARER.sub(lambda m: f"{m.group(1)} {_MASK}", out)
    out = _FLAG.sub(lambda m: m.group(0) if _NOT_SECRET.search(m.group(1))
                    else f"{m.group(1)}{m.group(2)}{_MASK}", out)
    out = _URL_CREDS.sub(lambda m: f"{m.group(1)}{_MASK}@", out)
    out = _QUERY.sub(lambda m: f"{m.group(1)}{_MASK}", out)
    out = _CURL_USER.sub(lambda m: f"{m.group(1)}{m.group(2)}:{_MASK}", out)
    out = _ASSIGNMENT.sub(lambda m: f"{m.group(1)}{m.group(2)}{_MASK}", out)
    return out
