"""Configuration request contracts. Durable records never contain values."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from ..execution.models import SCHEMA_VERSION, as_iso, parse_iso
from .formats import FIELD_NAME_PATTERN, SUPPORTED_FIELD_TYPES


class RequestStatus(StrEnum):
    PENDING = "pending"
    APPLIED = "applied"
    FAILED = "failed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


TERMINAL_REQUEST_STATUSES = frozenset(
    {
        RequestStatus.APPLIED,
        RequestStatus.FAILED,
        RequestStatus.CANCELLED,
        RequestStatus.EXPIRED,
    }
)

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_WHITESPACE = re.compile(r"\s+")


class ConfigurationError(Exception):
    """An expected configuration failure, safe to render to the API."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        status_code: int = 400,
    ) -> None:
        self.message = message
        self.code = code
        self.status_code = status_code
        super().__init__(message)


class ConfigurationValidationError(ConfigurationError):
    status_code = 422

    def __init__(self, message: str, *, code: str = "invalid_configuration") -> None:
        super().__init__(message, code=code, status_code=422)


class ConfigurationConflictError(ConfigurationError):
    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message, code=code, status_code=409)


class ConfigurationNotFoundError(ConfigurationError):
    def __init__(self, message: str, *, code: str = "configuration_not_found") -> None:
        super().__init__(message, code=code, status_code=404)


class ConfigurationWriteError(ConfigurationError):
    def __init__(self, message: str, *, code: str = "configuration_write_failed") -> None:
        super().__init__(message, code=code, status_code=500)


class ConfigurationFatalError(Exception):
    """A configuration outcome that must fail the Execution, not the model.

    The message is deliberately safe: it names files and fields but never a
    submitted value.
    """

    def __init__(self, message: str, *, code: str) -> None:
        self.message = message
        self.code = code
        super().__init__(message)


def clean_text(value: str, *, max_length: int) -> str:
    """Collapse whitespace, remove control characters, and bound the result."""
    cleaned = _CONTROL_CHARS.sub("", str(value))
    cleaned = _WHITESPACE.sub(" ", cleaned).strip()
    return cleaned[:max_length]


@dataclass(frozen=True)
class ConfigField:
    """One requested configuration parameter (metadata only)."""

    name: str
    description: str = ""
    secret: bool = False
    required: bool = True
    type: str = "string"
    has_value: bool = False

    @property
    def input_type(self) -> str:
        if self.secret:
            return "password"
        if self.type == "integer":
            return "number"
        if self.type == "boolean":
            return "checkbox"
        return "text"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "secret": self.secret,
            "required": self.required,
            "type": self.type,
            "has_value": self.has_value,
        }

    def to_public_dict(self) -> dict[str, Any]:
        payload = self.to_dict()
        payload["input_type"] = self.input_type
        return payload

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ConfigField:
        return cls(
            name=str(raw["name"]),
            description=str(raw.get("description", "")),
            secret=bool(raw.get("secret", False)),
            required=bool(raw.get("required", True)),
            type=str(raw.get("type", "string")),
            has_value=bool(raw.get("has_value", False)),
        )

    @classmethod
    def from_payload(cls, raw: Any) -> ConfigField:
        if not isinstance(raw, dict):
            raise ConfigurationValidationError(
                "Each configuration field must be an object.",
                code="invalid_configuration_field",
            )
        name = raw.get("name")
        if not isinstance(name, str) or not FIELD_NAME_PATTERN.fullmatch(name):
            raise ConfigurationValidationError(
                "A configuration field name must start with a letter or underscore "
                "and contain only letters, digits, underscores, or hyphens.",
                code="invalid_configuration_field_name",
            )
        description = raw.get("description", "")
        if description is None:
            description = ""
        if not isinstance(description, str):
            raise ConfigurationValidationError(
                f"Field {name!r} has an invalid description.",
                code="invalid_configuration_field",
            )
        field_type = raw.get("type", "string")
        if field_type not in SUPPORTED_FIELD_TYPES:
            raise ConfigurationValidationError(
                f"Field {name!r} has an unsupported type.",
                code="unsupported_field_type",
            )
        secret = raw.get("secret", False)
        required = raw.get("required", True)
        if not isinstance(secret, bool) or not isinstance(required, bool):
            raise ConfigurationValidationError(
                f"Field {name!r} has invalid secret/required flags.",
                code="invalid_configuration_field",
            )
        return cls(
            name=name,
            description=clean_text(description, max_length=300),
            secret=secret,
            required=required,
            type=field_type,
        )


@dataclass
class ConfigurationRequest:
    """Durable metadata for one user-supplied configuration request."""

    request_id: str
    execution_id: str
    owner_key: str
    target_file: str
    template_file: str | None
    reason: str
    fields: list[ConfigField]
    status: RequestStatus
    created_at: datetime
    updated_at: datetime
    secret_bearing: bool = False
    classification_reasons: list[str] = field(default_factory=list)
    applied_parameters: list[str] = field(default_factory=list)
    excluded_from_git: bool = False
    resolved_at: datetime | None = None
    error: dict[str, Any] | None = None
    schema_version: int = SCHEMA_VERSION

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_REQUEST_STATUSES

    @property
    def field_names(self) -> set[str]:
        return {field.name for field in self.fields}

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "request_id": self.request_id,
            "execution_id": self.execution_id,
            "owner_key": self.owner_key,
            "target_file": self.target_file,
            "template_file": self.template_file,
            "reason": self.reason,
            "fields": [field.to_dict() for field in self.fields],
            "status": self.status.value,
            "secret_bearing": self.secret_bearing,
            "classification_reasons": list(self.classification_reasons),
            "applied_parameters": list(self.applied_parameters),
            "excluded_from_git": self.excluded_from_git,
            "created_at": as_iso(self.created_at),
            "updated_at": as_iso(self.updated_at),
            "resolved_at": as_iso(self.resolved_at) if self.resolved_at else None,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ConfigurationRequest:
        if int(raw.get("schema_version", 0)) != SCHEMA_VERSION:
            raise ValueError("Unsupported configuration request schema version.")
        resolved_at = raw.get("resolved_at")
        try:
            return cls(
                request_id=str(raw["request_id"]),
                execution_id=str(raw["execution_id"]),
                owner_key=str(raw["owner_key"]),
                target_file=str(raw["target_file"]),
                template_file=(str(raw["template_file"]) if raw.get("template_file") else None),
                reason=str(raw.get("reason", "")),
                fields=[
                    ConfigField.from_dict(item)
                    for item in (raw.get("fields") or [])
                    if isinstance(item, dict)
                ],
                status=RequestStatus(str(raw["status"])),
                created_at=parse_iso(str(raw["created_at"])),
                updated_at=parse_iso(str(raw["updated_at"])),
                secret_bearing=bool(raw.get("secret_bearing", False)),
                classification_reasons=[
                    str(item) for item in (raw.get("classification_reasons") or [])
                ],
                applied_parameters=[str(item) for item in (raw.get("applied_parameters") or [])],
                excluded_from_git=bool(raw.get("excluded_from_git", False)),
                resolved_at=parse_iso(resolved_at) if resolved_at else None,
                error=raw.get("error"),
                schema_version=int(raw["schema_version"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Configuration request is invalid: {exc}") from exc

    def to_public_dict(self) -> dict[str, Any]:
        """API representation. It never contains a submitted value."""
        return {
            "request_id": self.request_id,
            "execution_id": self.execution_id,
            "target_file": self.target_file,
            "template_file": self.template_file,
            "reason": self.reason,
            "status": self.status.value,
            "secret_bearing": self.secret_bearing,
            "classification_reasons": list(self.classification_reasons),
            "applied_parameters": list(self.applied_parameters),
            "excluded_from_git": self.excluded_from_git,
            "parameters": [field.to_public_dict() for field in self.fields],
            "created_at": as_iso(self.created_at),
            "updated_at": as_iso(self.updated_at),
            "resolved_at": as_iso(self.resolved_at) if self.resolved_at else None,
            "error": self.error,
            "generated_by": "RUNTIME",
        }


__all__ = [
    "ConfigField",
    "ConfigurationConflictError",
    "ConfigurationError",
    "ConfigurationFatalError",
    "ConfigurationNotFoundError",
    "ConfigurationRequest",
    "ConfigurationValidationError",
    "ConfigurationWriteError",
    "RequestStatus",
    "TERMINAL_REQUEST_STATUSES",
    "clean_text",
]
