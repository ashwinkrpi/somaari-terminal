"""Mask likely secrets in free text before it is logged or persisted.

Heuristic by design: it prefers masking a few harmless values over leaking a real key,
but avoids the common false positives in terminal text (paths, flags like `mkdir -p`,
git hashes, UUIDs, package names).
"""

from __future__ import annotations

import math
import re
from collections import Counter

MASK = "[REDACTED]"

# Known key formats. sk- covers Anthropic (sk-ant-…) and OpenRouter (sk-or-…).
_KNOWN_PREFIXES = re.compile(
    r"""
    \b(?:
        sk-[A-Za-z0-9_-]{16,}
      | gh[pousr]_[A-Za-z0-9]{20,}
      | github_pat_[A-Za-z0-9_]{20,}
      | gsk_[A-Za-z0-9]{20,}
      | AIza[0-9A-Za-z_-]{30,}
      | xox[abprs]-[A-Za-z0-9-]{10,}
    )
    """,
    re.VERBOSE,
)

_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*")

_AUTH_SCHEME = re.compile(r"(?i)\b(bearer|basic|token)(\s+)([A-Za-z0-9._~+/=-]{8,})")

# scheme://user:pass@host — keep the user, mask the password.
_URL_CREDS = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://[^\s/:@]+):([^\s/@]+)@")

_SECRET_WORD = r"(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|PASS|PWD|CREDENTIALS?)"  # noqa: S105

# NAME=value where NAME contains a secret word (env assignments, query strings, --flag=value).
_ASSIGNMENT = re.compile(
    rf"""(?ix)
    (\b[A-Z0-9_.-]*{_SECRET_WORD}[A-Z0-9_]*)   # name
    (\s*=\s*)
    ("[^"]*"|'[^']*'|[^\s&;"']+)                # value
    """
)

# "api_key": "value"  /  api_key: value  (JSON / YAML style). Bare "pass"/"pwd" are left out
# here so ordinary output like "Tests pass: 12" is not masked.
_KEY_VALUE = re.compile(
    r"""(?ix)
    (["']?\b[A-Z0-9_.-]*(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIALS?)[A-Z0-9_]*["']?)
    (\s*:\s*)
    ("[^"]*"|'[^']*'|[^\s,}]+)
    """
)

# Webhook URLs carry their secret in the path: hooks.slack.com/services/…, …/webhooks/<id>/<token>,
# Cloudflare …/webhooks/deploy_hooks/<uuid>, n8n …/webhook-test/<uuid>. Everything after the
# hook segment is masked (a UUID there is a credential, unlike a bare UUID).
_WEBHOOK_URL = re.compile(
    r"""(?ix)
    (\bhttps?://
      (?: hooks?\.[^\s/"'<>]+/
        | [^\s/"'<>]+(?:/[^\s/?#"'<>]+)*?/(?:web)?hooks?(?:[-_](?:test|catch))?/
        | [^\s/"'<>]+(?:/[^\s/?#"'<>]+)*?/deploy[-_]?hooks?/
      ))
    ([^\s"'<>]+)
    """
)

# Signed URLs (S3/GCS presigned, Azure SAS): ?sig=… / &X-Amz-Signature=…
_SIGNED_QUERY = re.compile(
    r"(?i)([?&](?:sig|signature|x-amz-signature|x-goog-signature)=)([^&\s\"'#]+)"
)

# --password value / --token value (space-separated long flags)
_LONG_FLAG = re.compile(r"(?i)(--(?:password|passwd|pass|token|secret|api[-_]?key)\s+)(?!-)(\S+)")

# -p<pass> is only a password for the MySQL family; elsewhere `-p` means ports, parents, etc.
_MYSQL_SEGMENT = re.compile(r"(?<![\w/-])(?:mysql[\w-]*|mariadb[\w-]*)\b[^\n;|&]*")
_ATTACHED_P = re.compile(r"(?<!\S)-p(?=\S)\S+")
_SSHPASS = re.compile(r"(\bsshpass\s+-p\s*)(\S+)")

_TOKEN_CANDIDATE = re.compile(r"(?<![A-Za-z0-9+_=-])[A-Za-z0-9+_=-]{24,}(?![A-Za-z0-9+_=-])")
_HEXISH = re.compile(r"[0-9a-fA-F-]+")
_DIGIT_RUN = re.compile(r"[0-9]+")


def _shannon_entropy(s: str) -> float:
    counts = Counter(s)
    n = len(s)
    return -sum(c / n * math.log2(c / n) for c in counts.values())


def _looks_random(token: str) -> bool:
    """Long mixed-case alphanumeric with scattered digits and high entropy, e.g. an opaque key.

    Digits must appear in 2+ separate runs so CamelCaseNames2024 stay readable.
    """
    if _HEXISH.fullmatch(token):  # git hashes, sha256 sums, UUIDs
        return False
    upper = sum(ch.isupper() for ch in token)
    lower = sum(ch.islower() for ch in token)
    digits = sum(ch.isdigit() for ch in token)
    if upper < 2 or lower < 2 or digits < 2 or len(_DIGIT_RUN.findall(token)) < 2:
        return False
    return _shannon_entropy(token) >= 3.8


def _mask_mysql(m: re.Match[str]) -> str:
    return _ATTACHED_P.sub(f"-p{MASK}", m.group(0))


def _mask_value(m: re.Match[str]) -> str:
    value = m.group(3)
    if value.startswith(("'", '"')):
        return f"{m.group(1)}{m.group(2)}{value[0]}{MASK}{value[0]}"
    return f"{m.group(1)}{m.group(2)}{MASK}"


def redact_text(text: str) -> str:
    """Return text with likely secrets replaced by [REDACTED]."""
    if not text:
        return text
    n = len(text)
    if n >= 15 and ("-" in text or "_" in text or "AIza" in text):
        text = _KNOWN_PREFIXES.sub(MASK, text)
    if "eyJ" in text and len(text) >= 21:
        text = _JWT.sub(MASK, text)
    if "://" in text:
        if "@" in text:
            text = _URL_CREDS.sub(rf"\1:{MASK}@", text)
        text = _WEBHOOK_URL.sub(rf"\1{MASK}", text)
    if "=" in text:
        if "?" in text or "&" in text:
            text = _SIGNED_QUERY.sub(rf"\1{MASK}", text)
        text = _ASSIGNMENT.sub(_mask_value, text)
    if len(text) >= 14:
        text = _AUTH_SCHEME.sub(rf"\1\2{MASK}", text)
    if ":" in text:
        text = _KEY_VALUE.sub(_mask_value, text)
    if "--" in text:
        text = _LONG_FLAG.sub(rf"\1{MASK}", text)
    if "-p" in text:
        text = _MYSQL_SEGMENT.sub(_mask_mysql, text)
    if "sshpass" in text:
        text = _SSHPASS.sub(rf"\1{MASK}", text)
    if len(text) >= 24:
        text = _TOKEN_CANDIDATE.sub(
            lambda m: MASK if _looks_random(m.group(0)) else m.group(0), text
        )
    return text


def has_secret(text: str) -> bool:
    """True when redact_text would mask something: the text must not go to AI services."""
    return bool(text) and redact_text(text) != text
