"""Explicit secret/non-secret classification for configuration files.

Classification is intentionally conservative and explicit. A configuration file
is secret-bearing when its name is a well-known credential file, when any
requested field is declared secret, or when an existing key looks sensitive.
Secret-bearing files are never committed and never returned to an agent.
"""

from __future__ import annotations

from dataclasses import dataclass

SECRET_FILE_NAMES = frozenset(
    {
        ".env",
        ".netrc",
        ".git-credentials",
        "credentials.json",
        "auth.json",
        "id_rsa",
        "id_ed25519",
    }
)
SECRET_FILE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".keystore", ".jks")
SAFE_ENV_TEMPLATES = frozenset({".env.example", ".env.sample", ".env.template"})

CLASSIFICATION_SECRET_FILE_NAME = "secret_file_name"
CLASSIFICATION_SECRET_FIELD = "secret_field"
CLASSIFICATION_EXISTING_SECRET_KEY = "existing_secret_key"


def is_secret_file(name: str) -> bool:
    """Return whether a file name is a well-known credential-bearing file."""
    lower = name.lower()
    if lower in SAFE_ENV_TEMPLATES:
        return False
    if lower in SECRET_FILE_NAMES:
        return True
    if lower.startswith(".env"):
        return True
    return lower.endswith(SECRET_FILE_SUFFIXES)


def is_safe_template(name: str) -> bool:
    """Return whether a template is explicitly non-secret despite its name."""
    return name.lower() in SAFE_ENV_TEMPLATES


def is_sensitive_key(name: str) -> bool:
    """Return whether a configuration key looks like it carries a credential."""
    # Imported lazily to avoid the tools/configuration package initialization cycle.
    from ..tools.redaction import SENSITIVE_KEY_PATTERN

    return bool(SENSITIVE_KEY_PATTERN.search(name))


@dataclass(frozen=True)
class FileClassification:
    """The persisted secret/non-secret classification of one target file."""

    secret_bearing: bool
    reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "secret_bearing": self.secret_bearing,
            "reasons": list(self.reasons),
        }


def classify_configuration(
    *,
    file_name: str,
    fields_secret: bool,
    existing_keys: set[str],
    template_name: str | None = None,
) -> FileClassification:
    """Classify a target file from its name, requested fields, and keys."""
    reasons: list[str] = []
    names = [file_name]
    if template_name:
        names.append(template_name)
    if any(is_secret_file(name) for name in names):
        reasons.append(CLASSIFICATION_SECRET_FILE_NAME)
    if fields_secret:
        reasons.append(CLASSIFICATION_SECRET_FIELD)
    if any(is_sensitive_key(key) for key in existing_keys):
        reasons.append(CLASSIFICATION_EXISTING_SECRET_KEY)
    return FileClassification(
        secret_bearing=bool(reasons),
        reasons=tuple(dict.fromkeys(reasons)),
    )


__all__ = [
    "CLASSIFICATION_EXISTING_SECRET_KEY",
    "CLASSIFICATION_SECRET_FIELD",
    "CLASSIFICATION_SECRET_FILE_NAME",
    "FileClassification",
    "SAFE_ENV_TEMPLATES",
    "SECRET_FILE_NAMES",
    "SECRET_FILE_SUFFIXES",
    "classify_configuration",
    "is_safe_template",
    "is_secret_file",
    "is_sensitive_key",
]
