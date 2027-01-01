"""Structured JSON logging with request correlation and secret redaction."""

from __future__ import annotations

import contextvars
import json
import logging
import re
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from ..tools.redaction import SecretRedactor, is_sensitive_key
from .config import Settings

logger = logging.getLogger(__name__)

SENSITIVE_KEY_PATTERN = re.compile(
    r"(password|passwd|secret|token|authorization|api[_-]?key|client[_-]?secret)",
    re.IGNORECASE,
)
REDACTED = "***REDACTED***"
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
_HANDLER_MARKER = "_code_factory_handler"
_FILE_HANDLER_MARKER = "_code_factory_file_handler"
_UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")

_request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "code_factory_request_id", default=None
)


def new_request_id() -> str:
    """Generate a new correlation identifier."""
    return uuid.uuid4().hex


def normalize_request_id(value: str | None) -> str | None:
    """Accept only a conservative, bounded correlation identifier."""
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if not REQUEST_ID_PATTERN.fullmatch(candidate):
        return None
    return candidate


def current_request_id() -> str | None:
    """Return the correlation identifier bound to the current context."""
    return _request_id_var.get()


def set_request_id(value: str) -> contextvars.Token[str | None]:
    """Bind a correlation identifier for the current task/thread."""
    return _request_id_var.set(value)


def reset_request_id(token: contextvars.Token[str | None]) -> None:
    """Restore the previous correlation identifier."""
    _request_id_var.reset(token)


@contextmanager
def request_context(request_id: str | None = None) -> Iterator[str]:
    """Ensure a correlation identifier exists for the current context.

    An explicit valid identifier wins, then an already-bound one (for example
    from the HTTP middleware), otherwise a new identifier is generated.
    """
    value = normalize_request_id(request_id) or current_request_id() or new_request_id()
    token = _request_id_var.set(value)
    try:
        yield value
    finally:
        _request_id_var.reset(token)


def _redact(value: Any, secrets: Sequence[str]) -> Any:
    if isinstance(value, Mapping):
        return {
            key: REDACTED if is_sensitive_key(key, item) else _redact(item, secrets)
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

    def __init__(
        self,
        secrets: Sequence[str] | None = None,
        *,
        redactor: SecretRedactor | None = None,
    ) -> None:
        super().__init__()
        self._secrets = tuple(secret for secret in (secrets or ()) if secret)
        self._redactor = redactor

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }

        request_id = getattr(record, "request_id", None) or current_request_id()
        if isinstance(request_id, str) and request_id:
            payload["request_id"] = request_id

        context = getattr(record, "context", None)
        if context is not None:
            payload["context"] = context
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        safe_payload = _redact(payload, self._secrets)
        if self._redactor is not None:
            safe_payload = self._redactor.redact(safe_payload)
        return json.dumps(safe_payload, ensure_ascii=False, default=str)


def _route_uvicorn_loggers_to_root() -> None:
    """Send Uvicorn's own loggers through the application's JSON handler."""
    for name in _UVICORN_LOGGERS:
        uvicorn_logger = logging.getLogger(name)
        for handler in list(uvicorn_logger.handlers):
            uvicorn_logger.removeHandler(handler)
        uvicorn_logger.propagate = True


def _configure_file_handler(
    root: logging.Logger,
    formatter: JsonFormatter,
    settings: Settings,
) -> None:
    path = settings.log_file_path
    existing = next(
        (item for item in root.handlers if getattr(item, _FILE_HANDLER_MARKER, False)),
        None,
    )
    if path is None:
        if existing is not None:
            root.removeHandler(existing)
            existing.close()
        return
    target = Path(path).expanduser()
    if existing is not None:
        if Path(getattr(existing, "baseFilename", "")) == target.resolve():
            existing.setFormatter(formatter)
            return
        root.removeHandler(existing)
        existing.close()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            target,
            maxBytes=settings.log_file_max_bytes,
            backupCount=settings.log_file_backup_count,
            encoding="utf-8",
        )
    except OSError as exc:
        logger.warning(
            "log_file_unavailable",
            extra={"context": {"reason": type(exc).__name__}},
        )
        return
    setattr(handler, _FILE_HANDLER_MARKER, True)
    handler.setFormatter(formatter)
    root.addHandler(handler)


def configure_logging(
    settings: Settings,
    *,
    redactor: SecretRedactor | None = None,
) -> None:
    """Configure root logging once, redacting configured secret values."""
    secrets = [settings.secret_key.get_secret_value()] if settings.secret_key else []
    formatter = JsonFormatter(secrets=secrets, redactor=redactor)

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
    _configure_file_handler(root, formatter, settings)
    _route_uvicorn_loggers_to_root()
