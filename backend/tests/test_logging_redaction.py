"""Structured logging redaction tests."""

from __future__ import annotations

import json
import logging
from typing import Any

from code_factory.core.logging import REDACTED, JsonFormatter


def _format(message: str, context: Any = None, secrets: tuple[str, ...] = ()) -> dict[str, Any]:
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg=message,
        args=(),
        exc_info=None,
    )
    if context is not None:
        record.context = context
    return json.loads(JsonFormatter(secrets=secrets).format(record))


def test_sensitive_keys_are_redacted() -> None:
    payload = _format("ready", {"password": "p", "token": "t", "user": "alice"})

    assert payload["context"] == {
        "password": REDACTED,
        "token": REDACTED,
        "user": "alice",
    }


def test_nested_values_are_redacted() -> None:
    context = {"auth": {"api_key": "abc"}, "items": [{"secret": "x"}]}
    payload = _format("ready", context)

    assert payload["context"]["auth"]["api_key"] == REDACTED
    assert payload["context"]["items"][0]["secret"] == REDACTED


def test_configured_secret_is_removed_from_message() -> None:
    payload = _format("using s3cr3t", secrets=("s3cr3t",))

    assert "s3cr3t" not in payload["message"]
    assert payload["message"] == f"using {REDACTED}"
