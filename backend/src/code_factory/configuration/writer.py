"""Workspace-confined configuration file writing and Git exclusion.

Only the Backend calls this module. Agents receive parameter names and metadata,
never file contents or values.
"""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Callable
from pathlib import Path

DEFAULT_MAX_CONFIG_BYTES = 1_000_000

TrackedPathChecker = Callable[[Path, str], bool]


class ConfigurationPathError(Exception):
    """A requested configuration path is missing, unsafe, or unwritable."""

    def __init__(self, message: str, *, code: str = "invalid_configuration_path") -> None:
        self.message = message
        self.code = code
        super().__init__(message)


class ConfigurationPathGuard:
    """Resolve workspace-relative paths without traversal or symlink escape."""

    def __init__(self, workspace_path: Path | str) -> None:
        self.base = Path(workspace_path).expanduser().resolve()
        if not self.base.is_dir():
            raise ConfigurationPathError(
                "The Execution workspace does not exist.",
                code="workspace_missing",
            )

    def resolve(self, relative: str, *, label: str = "path") -> Path:
        if not isinstance(relative, str) or not relative.strip():
            raise ConfigurationPathError(
                f"The {label} must be a non-empty string.",
                code="invalid_configuration_path",
            )
        if "\x00" in relative:
            raise ConfigurationPathError(
                f"The {label} is invalid.",
                code="invalid_configuration_path",
            )
        candidate = Path(relative)
        if candidate.is_absolute():
            raise ConfigurationPathError(
                f"The {label} must be relative to the Workspace.",
                code="invalid_configuration_path",
            )
        try:
            resolved = (self.base / candidate).resolve()
        except OSError as exc:
            raise ConfigurationPathError(
                f"The {label} is invalid.",
                code="invalid_configuration_path",
            ) from exc
        try:
            relative_parts = resolved.relative_to(self.base).parts
        except ValueError as exc:
            raise ConfigurationPathError(
                f"The {label} escapes the Execution workspace.",
                code="path_escape",
            ) from exc
        if not relative_parts:
            raise ConfigurationPathError(
                f"The {label} must name a file, not the Workspace root.",
                code="invalid_configuration_path",
            )
        if any(part == ".git" for part in relative_parts):
            raise ConfigurationPathError(
                "The .git directory is not available for configuration writes.",
                code="git_path_denied",
            )
        return resolved

    def relative(self, resolved: Path) -> str:
        return resolved.relative_to(self.base).as_posix()


def read_utf8_text(
    path: Path,
    *,
    max_bytes: int = DEFAULT_MAX_CONFIG_BYTES,
) -> str:
    try:
        with path.open("rb") as handle:
            data = handle.read(max_bytes + 1)
    except OSError as exc:
        raise ConfigurationPathError(
            "The configuration file could not be read.",
            code="config_file_unreadable",
        ) from exc
    if len(data) > max_bytes:
        raise ConfigurationPathError(
            "The configuration file exceeds the allowed size.",
            code="config_file_too_large",
        )
    if b"\x00" in data:
        raise ConfigurationPathError(
            "The configuration file does not appear to be UTF-8 text.",
            code="config_file_not_text",
        )
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ConfigurationPathError(
            "The configuration file does not appear to be UTF-8 text.",
            code="config_file_not_text",
        ) from exc


def _apply_permissions(path: Path, *, secret: bool) -> None:
    """Use 0600 for secret files and 0644 for ordinary config on POSIX.

    Windows has no POSIX mode bits; ``chmod`` still succeeds and the workspace
    directory isolation provides the effective boundary. Failures are ignored
    because the file content and Git exclusion are the primary controls.
    """
    mode = 0o600 if secret else 0o644
    try:
        os.chmod(path, mode)
    except OSError:
        return


def atomic_write_text(path: Path, text: str, *, secret: bool) -> None:
    """Write UTF-8 text atomically and apply restrictive permissions to secrets."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        _apply_permissions(temporary, secret=secret)
        os.replace(temporary, path)
        _apply_permissions(path, secret=secret)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def atomic_copy(source: Path, target: Path, *, secret: bool) -> None:
    """Copy a template to the working path without interpreting its bytes."""
    try:
        data = source.read_bytes()
    except OSError as exc:
        raise ConfigurationPathError(
            "The configuration template could not be read.",
            code="template_unreadable",
        ) from exc
    if b"\x00" in data:
        raise ConfigurationPathError(
            "The configuration template does not appear to be UTF-8 text.",
            code="template_not_text",
        )
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ConfigurationPathError(
            "The configuration template does not appear to be UTF-8 text.",
            code="template_not_text",
        ) from exc
    atomic_write_text(target, text, secret=secret)


def discover_template(guard: ConfigurationPathGuard, target_relative: str) -> str | None:
    """Find a conventional template beside an absent working config file."""
    target = Path(target_relative)
    name = target.name
    candidates: list[str] = []
    if name.startswith(".env"):
        candidates.extend([".env.example", ".env.sample", ".env.template"])
    else:
        stem = target.stem
        suffix = target.suffix
        for marker in ("example", "sample", "template"):
            if suffix:
                candidates.append(f"{stem}.{marker}{suffix}")
            candidates.append(f"{name}.{marker}")
    parent = target.parent
    for candidate in candidates:
        relative = (parent / candidate).as_posix()
        try:
            resolved = guard.resolve(relative, label="template")
        except ConfigurationPathError:
            continue
        if resolved.is_file():
            return guard.relative(resolved)
    return None


def _gitignore_escape(relative: str) -> str:
    normalized = relative.replace("\\", "/").lstrip("/")
    escaped = re.sub(r"([\\*?\[\]!#])", r"\\\1", normalized)
    return f"/{escaped}"


def add_git_exclusion(workspace_path: Path, relative: str) -> bool:
    """Add an exact workspace-relative path to ``.git/info/exclude``.

    Returns ``True`` when the exclusion is in place. Returns ``False`` when the
    Workspace has no ordinary ``.git`` directory (there is no local Git tree to
    exclude from). Raises when an existing Git tree cannot be updated.
    """
    git_dir = Path(workspace_path) / ".git"
    if not git_dir.is_dir():
        return False
    info_dir = git_dir / "info"
    exclude_path = info_dir / "exclude"
    pattern = _gitignore_escape(relative)
    try:
        info_dir.mkdir(parents=True, exist_ok=True)
        existing = ""
        if exclude_path.is_file():
            existing = exclude_path.read_text(encoding="utf-8", errors="replace")
        lines = existing.splitlines()
        if pattern not in lines:
            lines.append(pattern)
            atomic_write_text(exclude_path, "\n".join(lines) + "\n", secret=False)
    except OSError as exc:
        raise ConfigurationPathError(
            "The Git exclusion file could not be updated.",
            code="git_exclusion_unavailable",
        ) from exc
    return True


def is_tracked_path(
    workspace_path: Path,
    relative: str,
    checker: TrackedPathChecker | None,
) -> bool:
    if checker is None:
        return False
    return bool(checker(Path(workspace_path), relative))


__all__ = [
    "ConfigurationPathError",
    "ConfigurationPathGuard",
    "DEFAULT_MAX_CONFIG_BYTES",
    "TrackedPathChecker",
    "add_git_exclusion",
    "atomic_copy",
    "atomic_write_text",
    "discover_template",
    "is_tracked_path",
    "read_utf8_text",
]
