"""Structured JSON logging with secret redaction."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from .config import Settings

SENSITIVE_KEY_PATTERN = re.compile(
    r"(password|passwd|secret|token|authorization|api[_-]?key|client[_-]?secret)",
    re.IGNORECASE,
)
REDACTED = "***REDACTED***"
_HANDLER_MARKER = "_code_factory_handler"


def _redact(value: Any, secrets: Sequence[str]) -> Any:
    if isinstance(value, Mapping):
        return {
            key: REDACTED if SENSITIVE_KEY_PATTERN.search(str(key)) else _redact(item, secrets)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_redact(item, secrets) for item in value]
    if isinstance(value, str):
        result = value
        for secret in secrets:
            if secret:
                result = result.replace(secret, REDACTED)
        return result
    return value


class JsonFormatter(logging.Formatter):
    """Render log records as single-line JSON with redacted context."""

    def __init__(self, secrets: Sequence[str] | None = None) -> None:
        super().__init__()
        self._secrets = tuple(secret for secret in (secrets or ()) if secret)

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }

        context = getattr(record, "context", None)
        if context is not None:
            payload["context"] = context
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        return json.dumps(_redact(payload, self._secrets), ensure_ascii=False, default=str)


def configure_logging(settings: Settings) -> None:
    """Configure root logging once, redacting configured secret values."""
    secrets = [settings.secret_key.get_secret_value()] if settings.secret_key else []
    formatter = JsonFormatter(secrets=secrets)

    root = logging.getLogger()
    root.setLevel(settings.log_level)
    handler = next(
        (item for item in root.handlers if getattr(item, _HANDLER_MARKER, False)),
        None,
    )
    if handler is None:
        handler = logging.StreamHandler()
        setattr(handler, _HANDLER_MARKER, True)
        root.addHandler(handler)
    handler.setFormatter(formatter)
