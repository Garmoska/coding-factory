"""Secret redaction for tool results, runtime artifacts, and diagnostics."""

from __future__ import annotations

import re
import threading
from collections.abc import Iterable, Mapping
from typing import Any

REDACTED = "***REDACTED***"

SENSITIVE_KEY_PATTERN = re.compile(
    r"(password|passwd|secret|token|authorization|api[_-]?key|client[_-]?secret|"
    r"private[_-]?key|credential)",
    re.IGNORECASE,
)

_AUTH_VALUE_PATTERN = re.compile(r"(?i)\b(authorization\s*[:=]\s*)(?:(?:bearer|basic)\s+)?[^\s,;]+")
_ASSIGNMENT_PATTERN = re.compile(
    r"(?i)([\"']?)(\b(?:"
    r"api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|"
    r"password|passwd|secret|private[_-]?key)\b)"
    r"\1(\s*[:=]\s*)(['\"]?)([^\s'\"]{4,})\4"
)
_BEARER_PATTERN = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}")


class SecretRedactor:
    """Replace configured secret values and secret-looking assignments.

    Redaction is deliberately conservative: tool results may be shown to the
    model, and model context must never contain credentials.
    """

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        # Longest first so overlapping secrets are fully removed.
        self._secrets = tuple(
            sorted({secret for secret in secrets if secret}, key=len, reverse=True)
        )
        self._lock = threading.Lock()

    def add_secrets(self, secrets: Iterable[str]) -> None:
        """Register runtime-discovered secrets, such as user-supplied config.

        Values are held in memory only. They are never persisted, logged, or
        returned to a model.
        """
        new_values = {str(secret) for secret in secrets if secret}
        if not new_values:
            return
        with self._lock:
            combined = set(self._secrets) | new_values
            self._secrets = tuple(sorted(combined, key=len, reverse=True))

    def contains_any(self, text: str) -> bool:
        """Report whether a known secret value occurs in ``text``.

        The values themselves are never returned. Publication uses this to
        refuse a commit whose staged diff would leak a known secret.
        """
        if not isinstance(text, str) or not text:
            return False
        with self._lock:
            secrets = self._secrets
        return any(secret in text for secret in secrets)

    def redact(self, value: Any) -> Any:
        if isinstance(value, Mapping):
            return {
                key: (REDACTED if SENSITIVE_KEY_PATTERN.search(str(key)) else self.redact(item))
                for key, item in value.items()
            }
        if isinstance(value, (list, tuple)):
            return [self.redact(item) for item in value]
        if isinstance(value, str):
            return self.redact_text(value)
        return value

    def redact_text(self, text: str) -> str:
        result = text
        with self._lock:
            secrets = self._secrets
        for secret in secrets:
            result = result.replace(secret, REDACTED)
        result = _AUTH_VALUE_PATTERN.sub(r"\1" + REDACTED, result)
        result = _ASSIGNMENT_PATTERN.sub(r"\1\2\1\3\4" + REDACTED + r"\4", result)
        result = _BEARER_PATTERN.sub("Bearer " + REDACTED, result)
        return result
