"""Simple, existing-format configuration parsing and updating.

No format is invented. The Backend only edits a working file or a template that
already exists in the repository, and only the formats below are supported.
"""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml

from .secrets import SAFE_ENV_TEMPLATES, is_sensitive_key

FIELD_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,127}$")
_INSPECTABLE_KEY_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,127}$")
_DOTENV_LINE = re.compile(
    r"^(?P<prefix>\s*(?:export\s+)?)(?P<key>[A-Za-z_][A-Za-z0-9_.-]*)"
    r"(?P<sep>\s*=\s*)(?P<value>.*)$"
)
_PROPERTIES_LINE = re.compile(
    r"^(?P<prefix>\s*)(?P<key>[A-Za-z_][A-Za-z0-9_.-]*)"
    r"(?P<sep>\s*[:=]\s*|\s+)(?P<value>.*)$"
)
_TOML_LINE = re.compile(r"^(?P<prefix>\s*)(?P<key>[A-Za-z0-9_-]+)(?P<sep>\s*=\s*)(?P<value>.*)$")
_TOML_TABLE = re.compile(r"^\s*\[")

SUPPORTED_FIELD_TYPES = frozenset({"string", "integer", "boolean"})
_SCALAR_TYPES = frozenset({"string", "integer", "boolean", "number"})


class ConfigurationFormat(StrEnum):
    DOTENV = "dotenv"
    PROPERTIES = "properties"
    JSON = "json"
    YAML = "yaml"
    TOML = "toml"


class ConfigFormatError(Exception):
    """An existing file cannot be parsed or represented safely."""

    def __init__(self, message: str, *, code: str = "invalid_config_file") -> None:
        self.message = message
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class ScalarParameter:
    """One discovered top-level configuration parameter."""

    name: str
    type: str
    has_value: bool
    secret: bool
    editable: bool
    value: Any | None = None

    def to_dict(self, *, include_value: bool) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": self.name,
            "type": self.type,
            "has_value": self.has_value,
            "secret": self.secret,
            "editable": self.editable,
        }
        if include_value and not self.secret:
            payload["value"] = self.value
        return payload


def detect_format(name_or_path: str | Path) -> ConfigurationFormat | None:
    """Detect a supported format from the file name or suffix."""
    name = Path(str(name_or_path)).name.lower()
    if name in SAFE_ENV_TEMPLATES or name == ".env" or name.startswith(".env"):
        return ConfigurationFormat.DOTENV
    if name.endswith(".env"):
        return ConfigurationFormat.DOTENV
    suffix = Path(name).suffix.lower()
    if suffix == ".json":
        return ConfigurationFormat.JSON
    if suffix in {".yaml", ".yml"}:
        return ConfigurationFormat.YAML
    if suffix == ".toml":
        return ConfigurationFormat.TOML
    if suffix == ".properties":
        return ConfigurationFormat.PROPERTIES
    return None


def type_of(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    return "unknown"


def _unquote_dotenv(value: str) -> str:
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {'"', "'"}:
        inner = text[1:-1]
        if text[0] == '"':
            try:
                return str(json.loads(text))
            except json.JSONDecodeError:
                return inner
        return inner
    return text


def _scalar_from_text(value: str) -> Any:
    return _unquote_dotenv(value)


def _parse_mapping(text: str, fmt: ConfigurationFormat) -> dict[str, Any]:
    if not text.strip():
        return {}
    try:
        if fmt is ConfigurationFormat.JSON:
            data = json.loads(text)
        elif fmt is ConfigurationFormat.YAML:
            data = yaml.safe_load(text)
        elif fmt is ConfigurationFormat.TOML:
            data = tomllib.loads(text)
        else:  # pragma: no cover - guarded by callers
            raise ConfigFormatError("Unsupported configuration format.")
    except (json.JSONDecodeError, yaml.YAMLError, tomllib.TOMLDecodeError) as exc:
        raise ConfigFormatError(
            "The existing configuration file could not be parsed.",
            code="invalid_config_file",
        ) from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigFormatError(
            "The existing configuration file must contain a mapping of keys to values.",
            code="invalid_config_file",
        )
    return data


def _parse_dotenv(text: str) -> list[tuple[str, Any]]:
    entries: list[tuple[str, Any]] = []
    for line in text.splitlines():
        match = _DOTENV_LINE.match(line)
        if match is None:
            continue
        entries.append((match.group("key"), _scalar_from_text(match.group("value"))))
    return entries


def _properties_logical_lines(text: str) -> list[str]:
    """Join Java-properties line continuations into logical lines."""
    logical: list[str] = []
    buffer = ""
    continuing = False
    for physical in text.splitlines():
        line = physical.lstrip(" \t\f") if continuing else physical
        trailing = len(line) - len(line.rstrip("\\"))
        if trailing % 2 == 1:
            buffer += line[:-1]
            continuing = True
            continue
        logical.append(buffer + line)
        buffer = ""
        continuing = False
    if continuing:
        logical.append(buffer)
    return logical


def _properties_unescape(text: str) -> str:
    result: list[str] = []
    index = 0
    while index < len(text):
        character = text[index]
        if character != "\\":
            result.append(character)
            index += 1
            continue
        index += 1
        if index >= len(text):
            break
        escaped = text[index]
        mappings = {"t": "\t", "n": "\n", "r": "\r", "f": "\f"}
        if escaped in mappings:
            result.append(mappings[escaped])
            index += 1
        elif escaped == "u" and index + 4 < len(text):
            digits = text[index + 1 : index + 5]
            try:
                result.append(chr(int(digits, 16)))
            except ValueError:
                result.append("u")
                index += 1
            else:
                index += 5
        else:
            result.append(escaped)
            index += 1
    return "".join(result)


def _parse_properties_line(line: str) -> tuple[str, str] | None:
    stripped = line.lstrip(" \t\f")
    if not stripped or stripped[0] in {"#", "!"}:
        return None
    key_chars: list[str] = []
    index = 0
    length = len(stripped)
    while index < length:
        character = stripped[index]
        if character == "\\":
            key_chars.append(character)
            if index + 1 < length:
                key_chars.append(stripped[index + 1])
                index += 2
            else:
                index += 1
            continue
        if character in "=: \t\f":
            break
        key_chars.append(character)
        index += 1
    while index < length and stripped[index] in " \t\f":
        index += 1
    if index < length and stripped[index] in {"=", ":"}:
        index += 1
        while index < length and stripped[index] in " \t\f":
            index += 1
    key = _properties_unescape("".join(key_chars))
    value = _properties_unescape(stripped[index:])
    return key, value


def _parse_properties(text: str) -> list[tuple[str, Any]]:
    entries: list[tuple[str, Any]] = []
    for line in _properties_logical_lines(text):
        parsed = _parse_properties_line(line)
        if parsed is not None:
            entries.append(parsed)
    return entries


def parse_parameters(
    text: str,
    fmt: ConfigurationFormat,
    *,
    include_values: bool,
    file_secret: bool,
) -> list[ScalarParameter]:
    """Return top-level parameter metadata; secret values are always omitted."""
    entries: list[tuple[str, Any]]
    if fmt is ConfigurationFormat.DOTENV:
        entries = _parse_dotenv(text)
    elif fmt is ConfigurationFormat.PROPERTIES:
        entries = _parse_properties(text)
    else:
        entries = list(_parse_mapping(text, fmt).items())

    parameters: list[ScalarParameter] = []
    seen: set[str] = set()
    for name, value in entries:
        if not isinstance(name, str) or not _INSPECTABLE_KEY_PATTERN.fullmatch(name):
            continue
        if name in seen:
            continue
        seen.add(name)
        value_type = type_of(value)
        secret = is_sensitive_key(name)
        editable = value_type in SUPPORTED_FIELD_TYPES
        has_value = value is not None and not (isinstance(value, str) and value == "")
        parameters.append(
            ScalarParameter(
                name=name,
                type=value_type,
                has_value=has_value,
                secret=secret,
                editable=editable,
                value=(
                    value
                    if (
                        include_values
                        and not file_secret
                        and not secret
                        and value_type in _SCALAR_TYPES
                    )
                    else None
                ),
            )
        )
    return parameters


def existing_keys(text: str, fmt: ConfigurationFormat) -> set[str]:
    """Return all top-level keys, including non-scalar and non-editable ones."""
    if fmt is ConfigurationFormat.DOTENV:
        return {name for name, _ in _parse_dotenv(text)}
    if fmt is ConfigurationFormat.PROPERTIES:
        return {name for name, _ in _parse_properties(text)}
    return set(_parse_mapping(text, fmt))


def _format_dotenv_value(value: Any) -> str:
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, int):
        text = str(value)
    else:
        text = str(value)
    if "\x00" in text or "\n" in text or "\r" in text:
        raise ConfigFormatError(
            "Configuration values may not contain control characters.",
            code="invalid_config_value",
        )
    if (
        text == ""
        or any(character.isspace() for character in text)
        or any(character in text for character in "#\"'\\")
    ):
        return json.dumps(text)
    return text


def _format_properties_value(value: Any) -> str:
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, int):
        text = str(value)
    else:
        text = str(value)
    if "\x00" in text or "\n" in text or "\r" in text:
        raise ConfigFormatError(
            "Configuration values may not contain control characters.",
            code="invalid_config_value",
        )
    if text == "":
        return ""
    result: list[str] = []
    leading = True
    for character in text:
        if leading and character in " \t\f":
            escaped = {" ": "\\ ", "\t": "\\t", "\f": "\\f"}[character]
            result.append(escaped)
            continue
        leading = False
        if character == "\\":
            result.append("\\\\")
        elif character == "\t":
            result.append("\\t")
        elif character == "\f":
            result.append("\\f")
        elif ord(character) < 0x20 or ord(character) > 0x7E:
            codepoint = ord(character)
            if codepoint <= 0xFFFF:
                result.append(f"\\u{codepoint:04x}")
            else:
                offset = codepoint - 0x10000
                high = 0xD800 + (offset >> 10)
                low = 0xDC00 + (offset & 0x3FF)
                result.append(f"\\u{high:04x}\\u{low:04x}")
        else:
            result.append(character)
    return "".join(result)


def _format_toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    text = str(value)
    if "\x00" in text or "\n" in text or "\r" in text:
        raise ConfigFormatError(
            "Configuration values may not contain control characters.",
            code="invalid_config_value",
        )
    return json.dumps(text)


def _replace_key_values(
    text: str,
    values: dict[str, Any],
    *,
    line_pattern: re.Pattern[str],
    formatter: Any,
    reject_after_table: bool = False,
) -> str:
    lines = text.splitlines()
    table_index = len(lines)
    if reject_after_table:
        for index, line in enumerate(lines):
            if _TOML_TABLE.match(line):
                table_index = index
                break

    key_positions: dict[str, list[int]] = {}
    for index, line in enumerate(lines):
        match = line_pattern.match(line)
        if match is None:
            continue
        key = match.group("key")
        key_positions.setdefault(key, []).append(index)
        if reject_after_table and index >= table_index:
            continue

    updated = list(lines)
    appended: list[str] = []
    for key, value in values.items():
        formatted = formatter(value)
        positions = key_positions.get(key, [])
        top_level = [position for position in positions if position < table_index]
        if len(top_level) > 1:
            raise ConfigFormatError(
                f"Configuration key {key!r} appears more than once.",
                code="duplicate_config_key",
            )
        if reject_after_table and not top_level and positions:
            raise ConfigFormatError(
                f"Configuration key {key!r} is nested in a table and is not editable.",
                code="nested_config_key",
            )
        if top_level:
            position = top_level[0]
            match = line_pattern.match(updated[position])
            assert match is not None
            updated[position] = match.group("prefix") + key + match.group("sep") + formatted
        else:
            appended.append(f"{key}={formatted}")

    if appended:
        insertion = table_index if reject_after_table else len(updated)
        updated[insertion:insertion] = appended

    result = "\n".join(updated)
    return result + "\n" if result and not result.endswith("\n") else result


def render_updated(
    text: str | None,
    fmt: ConfigurationFormat,
    values: dict[str, Any],
) -> str:
    """Render a complete file with ``values`` applied to top-level keys."""
    if fmt is ConfigurationFormat.DOTENV:
        return _replace_key_values(
            text or "",
            values,
            line_pattern=_DOTENV_LINE,
            formatter=_format_dotenv_value,
        )
    if fmt is ConfigurationFormat.PROPERTIES:
        return _replace_key_values(
            text or "",
            values,
            line_pattern=_PROPERTIES_LINE,
            formatter=_format_properties_value,
        )
    if fmt is ConfigurationFormat.TOML:
        # Validate the whole document first so a malformed file is never
        # partially rewritten.
        _parse_mapping(text or "", fmt)
        return _replace_key_values(
            text or "",
            values,
            line_pattern=_TOML_LINE,
            formatter=_format_toml_value,
            reject_after_table=True,
        )
    if fmt is ConfigurationFormat.JSON:
        data = _parse_mapping(text or "", fmt)
        data.update(values)
        return json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if fmt is ConfigurationFormat.YAML:
        data = _parse_mapping(text or "", fmt)
        data.update(values)
        return str(yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
    raise ConfigFormatError(
        "Unsupported configuration format.",
        code="unsupported_config_format",
    )


def coerce_value(name: str, raw: str, field_type: str) -> Any:
    """Convert a submitted string to the field's declared type."""
    if field_type == "string":
        return raw
    if field_type == "integer":
        if not re.fullmatch(r"-?\d+", raw.strip()):
            raise ConfigFormatError(
                f"Field {name!r} must be an integer.",
                code="invalid_config_value",
            )
        return int(raw.strip())
    if field_type == "boolean":
        lowered = raw.strip().lower()
        if lowered in {"true", "1", "yes", "on"}:
            return True
        if lowered in {"false", "0", "no", "off"}:
            return False
        raise ConfigFormatError(
            f"Field {name!r} must be a boolean.",
            code="invalid_config_value",
        )
    raise ConfigFormatError(
        f"Field {name!r} has an unsupported type.",
        code="invalid_config_value",
    )


def ensure_supported_type(value_type: str, field_name: str) -> None:
    if value_type not in _SCALAR_TYPES:
        raise ConfigFormatError(
            f"Configuration key {field_name!r} is not a simple scalar value.",
            code="non_scalar_config_key",
        )
    if value_type not in SUPPORTED_FIELD_TYPES:
        raise ConfigFormatError(
            f"Configuration key {field_name!r} has an unsupported value type.",
            code="unsupported_field_type",
        )


__all__ = [
    "ConfigFormatError",
    "ConfigurationFormat",
    "FIELD_NAME_PATTERN",
    "SUPPORTED_FIELD_TYPES",
    "ScalarParameter",
    "coerce_value",
    "detect_format",
    "ensure_supported_type",
    "existing_keys",
    "parse_parameters",
    "render_updated",
    "type_of",
]
