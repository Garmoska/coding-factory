"""Structured logging redaction tests."""

from __future__ import annotations

import json
import logging
import sys
from typing import Any

from code_factory.core.logging import REDACTED, JsonFormatter
from code_factory.tools.redaction import SecretRedactor


def _format(
    message: str,
    context: Any = None,
    secrets: tuple[str, ...] = (),
    redactor: SecretRedactor | None = None,
) -> dict[str, Any]:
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
    return json.loads(JsonFormatter(secrets=secrets, redactor=redactor).format(record))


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


def test_runtime_secret_is_removed_from_exception_text() -> None:
    secret = "database-password-canary"
    redactor = SecretRedactor([secret])
    try:
        raise RuntimeError(f"failed to connect using {secret}")
    except RuntimeError:
        exc_info = sys.exc_info()
    record = logging.LogRecord(
        name="test",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="request failed",
        args=(),
        exc_info=exc_info,
    )

    payload = json.loads(JsonFormatter(redactor=redactor).format(record))

    assert secret not in payload["exception"]


def test_basic_authorization_and_quoted_json_secrets_are_redacted() -> None:
    redactor = SecretRedactor()
    authorization = "Authorization: Basic dXNlcjpzeW50aGV0aWMtc2VjcmV0"
    serialized = '{"password": "synthetic-password-123", "enabled": true}'

    assert "dXNlcjpzeW50aGV0aWMtc2VjcmV0" not in redactor.redact_text(authorization)
    safe_json = redactor.redact_text(serialized)
    assert "synthetic-password-123" not in safe_json
    assert json.loads(safe_json) == {
        "password": REDACTED,
        "enabled": True,
    }


def test_short_spaced_escaped_and_quoted_authorization_values_are_redacted() -> None:
    redactor = SecretRedactor()
    cases = [
        ('{"password": "q"}', '"q"', "password"),
        ('{"password": "two words"}', "two words", "password"),
        (r'{"password": "escaped \\"quote\\" tail"}', "escaped", "password"),
        ("password = 'x'", "'x'", "password"),
        ('{"Authorization": "Basic dXNlcjpzeW50aGV0aWMtc2VjcmV0"}', "dXNlcjp", "Authorization"),
        ("'Authorization': 'Bearer short'", "short", "Authorization"),
    ]
    for text, forbidden, _key in cases:
        redacted = redactor.redact_text(text)
        assert forbidden not in redacted, redacted
    parsed = json.loads(
        redactor.redact_text('{"Authorization": "Basic dXNlcjpzeW50aGV0aWMtc2VjcmV0"}')
    )
    assert parsed == {"Authorization": REDACTED}


def test_usage_token_counters_are_preserved_while_secret_keys_are_redacted() -> None:
    context = {
        "usage": {
            "prompt_tokens": 120,
            "completion_tokens": 30,
            "total_tokens": 150,
            "prompt_cache_hit_tokens": 80,
            "prompt_cache_miss_tokens": 40,
        },
        "access_token": "secret-access-token",
        "token": "plain-token",
    }
    payload = _format("usage", context)

    assert payload["context"]["usage"] == context["usage"]
    assert payload["context"]["access_token"] == REDACTED
    assert payload["context"]["token"] == REDACTED

    redacted = SecretRedactor().redact(context)
    assert redacted["usage"] == context["usage"]
    assert redacted["access_token"] == REDACTED
    assert redacted["token"] == REDACTED
