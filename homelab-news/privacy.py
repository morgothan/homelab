"""Remove credentials from operational text before publication or inference."""

import os
import re
from typing import Optional

_CREDENTIAL = re.compile(
    r'''(?i)(\b(?:password|passwd|secret|authorization|access[_-]?token|refresh[_-]?token|token|api[_-]?key)\b["']?\s*[:=]\s*)("[^"\r\n]*"|'[^'\r\n]*'|[^\s,;&]+)'''
)
_AUTH = re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+")
_USERINFO = re.compile(r"(?i)(https?://)[^\s/@]+:[^\s/@]+@")
_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S)
_KNOWN_SECRETS = tuple(sorted({
    value for key, value in os.environ.items()
    if re.search(r"(?:PASSWORD|PASS|TOKEN|SECRET|KEY)$", key)
    and len(value) >= 8 and not value.startswith("/")
    and value.lower() not in {"password", "changeme", "redacted"}
}, key=len, reverse=True))

# Patterns that indicate a prompt injection attempt in untrusted text; matches are
# replaced with [FILTERED] to preserve context length without amplifying the payload.
_INJECTION_PATTERNS = re.compile(
    r'ignore\s+(?:all\s+)?(?:previous|above|prior)\s+instructions?'
    r'|disregard\s+(?:the\s+)?(?:above|previous|prior|all)'
    r'|forget\s+(?:your\s+)?instructions?'
    r'|new\s+(?:task|instructions?|objective)'
    r'|override\s+(?:all\s+)?(?:instructions?|rules?|directives?)'
    r'|you\s+are\s+now\s+(?:a\s+)?(?:an?\s+)?(?:\w+\s+)*(?:assistant|bot|model|AI)'
    r'|system\s+prompt|developer\s+message'
    r'|\[INST\]|\[/INST\]|<\|im_start\|>|<\|im_end\|>|</?s>'
    r'|\]\s*output\s*\[|output\s+json\s*:|output\s+only\s+json'
    r'|\[\{"headline"|\[\s*\{\s*"headline"'
    # Gemma and generic role-turn delimiters (prompt injection via turn-switching)
    r'|<start_of_turn>|<end_of_turn>'
    r'|<\|user\|>|<\|assistant\|>|<\|system\|>'
    '\n\nHuman:|\n\nAssistant:',   # non-raw so \n matches actual newlines
    re.I,
)


def redact_text(text: str) -> str:
    """Preserve diagnostic context while removing common secret representations."""
    text = _PRIVATE_KEY.sub("[REDACTED PRIVATE KEY]", text)
    for secret in _KNOWN_SECRETS:
        text = text.replace(secret, "[REDACTED]")
    text = _AUTH.sub(lambda m: f"{m[1]} [REDACTED]", text)
    text = _USERINFO.sub(r"\1[REDACTED]@", text)
    return _CREDENTIAL.sub(lambda m: m[1] + '"[REDACTED]"', text)


_SPACED_CREDENTIAL = re.compile(
    r"(?i)\b(authorization|bearer|password|passwd|secret|token|api[_-]?key)\b\s+[^\s,;]+"
)


def redact_spaced_credentials(text: str) -> str:
    """Redact whitespace-separated `key value` secrets. Aggressive: evidence text only, not global redaction."""
    return _SPACED_CREDENTIAL.sub(lambda m: f"{m[1]}=[REDACTED]", text)


def redact_data(value):
    """Redact nested snapshot strings without changing their JSON shape."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        return [redact_data(item) for item in value]
    if isinstance(value, dict):
        return {
            key: ("[REDACTED]" if re.fullmatch(
                r"(?i)(password|passwd|secret|authorization|access_token|refresh_token|api[_-]?key)", str(key)
            ) else redact_data(item))
            for key, item in value.items()
        }
    return value


def sanitize_for_llm(text: str, max_len: Optional[int] = 200) -> str:
    """Redact credentials and filter injection phrases.

    Truncates to ``max_len`` when set; ``None`` preserves the full text.
    """
    cleaned = _INJECTION_PATTERNS.sub("[FILTERED]", redact_text(text))
    return cleaned if max_len is None else cleaned[:max_len]
