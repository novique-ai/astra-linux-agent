"""Secret redaction for audit data."""

from __future__ import annotations

import math
import re
from collections import Counter

_PEM_RE = re.compile(
    r"-----BEGIN [^-\r\n]+-----.*?-----END [^-\r\n]+-----",
    re.DOTALL,
)
_AUTHORIZATION_RE = re.compile(r"(?i)(authorization\s*:\s*)[^\r\n]+")
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+")
_OPENAI_RE = re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{12,}\b")
_GITHUB_RE = re.compile(r"\b(?:gh[ops]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")
_AWS_ACCESS_RE = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(password|passwd|token|api_key|secret|aws_secret_access_key)"
    r"(\s*[=:]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)
_LONG_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/=_-]{32,}(?![A-Za-z0-9+/=_-])")
_HEX_RE = re.compile(r"(?<![A-Fa-f0-9])[A-Fa-f0-9]{32,}(?![A-Fa-f0-9])")


def _entropy(value: str) -> float:
    if not value:
        return 0.0
    length = len(value)
    return -sum((count / length) * math.log2(count / length) for count in Counter(value).values())


def _redact_entropy(match: re.Match[str]) -> str:
    value = match.group(0)
    threshold = 3.5 if all(character in "0123456789abcdefABCDEF" for character in value) else 4.0
    return "[redacted:high-entropy]" if _entropy(value) >= threshold else value


def redact(value: str) -> str:
    """Remove common secrets and high-entropy token-like material from a string."""

    value = _PEM_RE.sub("[redacted:pem]", value)
    value = _AUTHORIZATION_RE.sub(r"\1[redacted]", value)
    value = _BEARER_RE.sub("Bearer [redacted]", value)
    value = _OPENAI_RE.sub("[redacted:api-key]", value)
    value = _GITHUB_RE.sub("[redacted:github-token]", value)
    value = _AWS_ACCESS_RE.sub("[redacted:aws-access-key]", value)
    value = _ASSIGNMENT_RE.sub(lambda match: f"{match.group(1)}{match.group(2)}[redacted]", value)
    value = _HEX_RE.sub(_redact_entropy, value)
    return _LONG_TOKEN_RE.sub(_redact_entropy, value)
