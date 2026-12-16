"""Runtime-owned configuration request/apply service.

The service blocks an agent tool call while an authorized user supplies values.
Values exist only in memory and in the Execution Workspace configuration file;
durable request records, API responses, logs, diagnostics, History, and agent
messages contain only parameter names and status metadata.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from ..execution.models import utc_now
from ..tools.redaction import SecretRedactor
from .formats import (
    SUPPORTED_FIELD_TYPES,
    ConfigFormatError,
    ConfigurationFormat,
    coerce_value,
    detect_format,
    ensure_supported_type,
    existing_keys,
    parse_parameters,
    render_updated,
)
from .models import (
    ConfigField,
    ConfigurationConflictError,
    ConfigurationFatalError,
    ConfigurationNotFoundError,
    ConfigurationRequest,
    ConfigurationValidationError,
    ConfigurationWriteError,
    RequestStatus,
    clean_text,
)
from .secrets import classify_configuration, is_secret_file
from .store import ConfigurationStore, ConfigurationStoreError
from .writer import (
    ConfigurationPathError,
    ConfigurationPathGuard,
    TrackedPathChecker,
    add_git_exclusion,
    atomic_copy,
    atomic_write_text,
    discover_template,
    is_tracked_path,
    read_utf8_text,
)

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 1800.0
DEFAULT_MAX_VALUE_CHARS = 4096
DEFAULT_MAX_FIELDS = 50
POLL_INTERVAL_SECONDS = 0.25


class ConfigurationObserver(Protocol):
    """Runtime progress callbacks. Implementations must not log values."""

    def configuration_requested(self, request: ConfigurationRequest) -> None:
        """Called after a pending request is durable and before waiting."""

    def configuration_resolved(self, request: ConfigurationRequest) -> None:
        """Called after a request reaches a terminal status."""


@dataclass
class _Waiter:
    loop: asyncio.AbstractEventLoop
    event: asyncio.Event
    result: ConfigurationRequest | None = None
    error: ConfigurationFatalError | None = None


class ConfigurationService:
    """Create, wait for, validate, and apply user-supplied config values."""

    def __init__(
        self,
        store: ConfigurationStore,
        *,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_value_chars: int = DEFAULT_MAX_VALUE_CHARS,
        max_fields: int = DEFAULT_MAX_FIELDS,
        redactor: SecretRedactor | None = None,
        tracked_path_checker: TrackedPathChecker | None = None,
        observer: ConfigurationObserver | None = None,
        now: Callable[[], datetime] = utc_now,
        request_id_factory: Callable[[], str] | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive.")
        if max_value_chars <= 0:
            raise ValueError("max_value_chars must be positive.")
        if max_fields <= 0:
            raise ValueError("max_fields must be positive.")
        self._store = store
        self._timeout = timeout_seconds
        self._max_value_chars = max_value_chars
        self._max_fields = max_fields
        self._redactor = redactor or SecretRedactor()
        self._tracked_path_checker = tracked_path_checker
        self._observer = observer
        self._now = now
        self._new_request_id = request_id_factory or (lambda: uuid.uuid4().hex)
        self._waiters: dict[str, _Waiter] = {}
        self._waiter_by_execution: dict[str, str] = {}
        self._lock = threading.RLock()

    # ---- wiring / read views -------------------------------------------

    @property
    def timeout_seconds(self) -> float:
        return self._timeout

    @property
    def tool_timeout_seconds(self) -> float:
        return self._timeout + 30.0

    def attach_observer(self, observer: ConfigurationObserver) -> None:
        self._observer = observer

    def requests_for_execution(
        self, *, owner_key: str, execution_id: str
    ) -> list[ConfigurationRequest]:
        return self._store.list_for_execution(owner_key=owner_key, execution_id=execution_id)

    def pending_request(self, *, owner_key: str, execution_id: str) -> ConfigurationRequest | None:
        for request in self._store.list_for_execution(
            owner_key=owner_key, execution_id=execution_id
        ):
            if request.status is RequestStatus.PENDING:
                return request
        return None

    def list_pending(self) -> list[ConfigurationRequest]:
        return self._store.list_pending()

    # ---- request / wait ------------------------------------------------

    async def request_and_wait(
        self,
        *,
        execution_id: str,
        owner_key: str,
        workspace_path: Path,
        cancellation: Any | None,
        target_file: str,
        template_file: str | None,
        reason: str,
        fields: Sequence[ConfigField],
    ) -> ConfigurationRequest:
        try:
            guard = ConfigurationPathGuard(workspace_path)
        except ConfigurationPathError as exc:
            raise ConfigurationFatalError(exc.message, code=exc.code) from exc
        target, target_relative = self._resolve_target(guard, target_file)
        target_exists = target.is_file()
        if target.exists() and not target_exists:
            raise ConfigurationFatalError(
                "The configuration target is not a regular file.",
                code="configuration_unavailable",
            )
        self._validate_fields(fields)

        template, template_relative = self._resolve_template(
            guard,
            template_file=template_file,
            target=target,
            target_relative=target_relative,
            target_exists=target_exists,
        )
        fmt = self._resolve_format(
            target_relative if target_exists else (template_relative or target_relative),
            target_relative=target_relative,
            template_relative=template_relative,
            target_exists=target_exists,
        )
        base_text, base_name = self._read_base(
            target=target,
            template=template,
            target_exists=target_exists,
            target_relative=target_relative,
            template_relative=template_relative,
        )
        fields = self._fields_with_existing_state(
            fields,
            base_text=base_text,
            fmt=fmt,
            file_secret=is_secret_file(base_name),
        )
        keys = self._safe_existing_keys(base_text, fmt)
        classification = classify_configuration(
            file_name=Path(target_relative).name,
            fields_secret=any(field.secret for field in fields),
            existing_keys=keys,
            template_name=Path(template_relative).name if template_relative else None,
        )

        loop = asyncio.get_running_loop()
        waiter = _Waiter(loop=loop, event=asyncio.Event())
        request = ConfigurationRequest(
            request_id=self._new_request_id(),
            execution_id=execution_id,
            owner_key=owner_key,
            target_file=target_relative,
            template_file=template_relative,
            reason=clean_text(reason, max_length=500),
            fields=list(fields),
            status=RequestStatus.PENDING,
            created_at=self._now(),
            updated_at=self._now(),
            secret_bearing=classification.secret_bearing,
            classification_reasons=list(classification.reasons),
        )

        with self._lock:
            self._expire_previous_pending(
                owner_key=owner_key,
                execution_id=execution_id,
                except_request_id=request.request_id,
            )
            # Register the waiter before the durable save so a concurrent
            # cancellation that observes the saved request can always wake it.
            self._waiters[request.request_id] = waiter
            self._waiter_by_execution[execution_id] = request.request_id
            try:
                self._store.save(request)
            except ConfigurationStoreError as exc:
                self._waiters.pop(request.request_id, None)
                if self._waiter_by_execution.get(execution_id) == request.request_id:
                    self._waiter_by_execution.pop(execution_id, None)
                raise ConfigurationFatalError(
                    "The configuration request could not be persisted.",
                    code="configuration_store_error",
                ) from exc

        self._notify(request, requested=True)
        logger.info(
            "configuration_requested",
            extra={
                "context": {
                    "execution_id": execution_id,
                    "request_id": request.request_id,
                    "target_file": target_relative,
                    "fields": len(fields),
                    "secret_bearing": classification.secret_bearing,
                }
            },
        )

        deadline = loop.time() + self._timeout
        try:
            while True:
                if cancellation is not None and getattr(cancellation, "is_cancelled", False):
                    self._finish_request(
                        request,
                        waiter,
                        status=RequestStatus.CANCELLED,
                        code="cancelled",
                        message="The Execution was cancelled while awaiting configuration.",
                    )
                    raise ConfigurationFatalError(
                        "The Execution was cancelled while awaiting configuration.",
                        code="cancelled",
                    )
                remaining = deadline - loop.time()
                if remaining <= 0:
                    self._finish_request(
                        request,
                        waiter,
                        status=RequestStatus.EXPIRED,
                        code="configuration_timeout",
                        message=(
                            "The configuration request timed out before the user supplied "
                            "the required values."
                        ),
                    )
                    raise ConfigurationFatalError(
                        "The configuration request timed out before the user supplied "
                        "the required values. Start a new Execution and submit the values "
                        "while the request is pending.",
                        code="configuration_timeout",
                    )
                try:
                    await asyncio.wait_for(
                        waiter.event.wait(),
                        timeout=min(POLL_INTERVAL_SECONDS, remaining),
                    )
                except TimeoutError:
                    continue
                if waiter.error is not None:
                    raise waiter.error
                if waiter.result is not None:
                    return waiter.result
        finally:
            with self._lock:
                self._waiters.pop(request.request_id, None)
                if self._waiter_by_execution.get(execution_id) == request.request_id:
                    self._waiter_by_execution.pop(execution_id, None)

    # ---- submit --------------------------------------------------------

    def submit(
        self,
        *,
        user_key: str,
        execution_id: str,
        request_id: str,
        values: Any,
        workspace_path: Path,
    ) -> ConfigurationRequest:
        with self._lock:
            request = self._store.get(
                owner_key=user_key,
                execution_id=execution_id,
                request_id=request_id,
            )
            if request is None or request.owner_key != user_key:
                raise ConfigurationNotFoundError("Configuration request not found.")
            if request.execution_id != execution_id:
                raise ConfigurationNotFoundError("Configuration request not found.")
            if request.status is not RequestStatus.PENDING:
                raise ConfigurationConflictError(
                    f"The configuration request is already {request.status.value}.",
                    code="configuration_not_pending",
                )
            waiter = self._waiters.get(request_id)
            if waiter is None:
                raise ConfigurationConflictError(
                    "No agent is currently awaiting this configuration request.",
                    code="configuration_not_active",
                )

            typed = self._validate_values(request, values)
            try:
                guard = ConfigurationPathGuard(workspace_path)
                target, target_relative = self._resolve_target(guard, request.target_file)
                if target.exists() and not target.is_file():
                    raise ConfigurationFatalError(
                        "The configuration target is not a regular file.",
                        code="configuration_unavailable",
                    )
                template, template_relative = self._resolve_template(
                    guard,
                    template_file=request.template_file,
                    target=target,
                    target_relative=target_relative,
                    target_exists=target.is_file(),
                )
                target_exists = target.is_file()
                fmt = self._resolve_format(
                    target_relative if target_exists else (template_relative or target_relative),
                    target_relative=target_relative,
                    template_relative=template_relative,
                    target_exists=target_exists,
                )
                base_text, base_name = self._read_base(
                    target=target,
                    template=template,
                    target_exists=target_exists,
                    target_relative=target_relative,
                    template_relative=template_relative,
                )
                keys = self._safe_existing_keys(base_text, fmt)
                classification = classify_configuration(
                    file_name=Path(target_relative).name,
                    fields_secret=any(field.secret for field in request.fields),
                    existing_keys=keys,
                    template_name=(Path(template_relative).name if template_relative else None),
                )
            except (ConfigurationFatalError, ConfigurationPathError) as exc:
                message = exc.message
                code = exc.code
                self._fail_submission(request, waiter, code=code, message=message)
                raise ConfigurationWriteError(message, code=code) from exc
            if classification.secret_bearing:
                try:
                    tracked = is_tracked_path(
                        workspace_path,
                        target_relative,
                        self._tracked_path_checker,
                    )
                except Exception as exc:  # noqa: BLE001 - fail closed
                    message = (
                        "The Git tracking state of the secret configuration target "
                        "could not be verified; no values were written."
                    )
                    self._fail_submission(
                        request,
                        waiter,
                        code="git_check_failed",
                        message=message,
                    )
                    raise ConfigurationWriteError(message, code="git_check_failed") from exc
                if tracked:
                    message = (
                        f"The configuration target {target_relative!r} is already tracked "
                        "by Git. Secret values may not be written to a tracked file. "
                        "Use an untracked secret file and a non-secret template instead."
                    )
                    self._fail_submission(
                        request,
                        waiter,
                        code="configuration_secret_target_tracked",
                        message=message,
                    )
                    raise ConfigurationConflictError(
                        message,
                        code="configuration_secret_target_tracked",
                    )
                try:
                    excluded = add_git_exclusion(workspace_path, target_relative)
                except ConfigurationPathError as exc:
                    message = (
                        "The secret configuration file could not be excluded from Git; "
                        "no values were written."
                    )
                    self._fail_submission(
                        request,
                        waiter,
                        code="git_exclusion_unavailable",
                        message=message,
                    )
                    raise ConfigurationWriteError(
                        message, code="git_exclusion_unavailable"
                    ) from exc
                if not excluded:
                    message = (
                        "The Workspace has no local Git tree, so a secret configuration "
                        "file cannot be safely excluded; no values were written."
                    )
                    self._fail_submission(
                        request,
                        waiter,
                        code="git_exclusion_unavailable",
                        message=message,
                    )
                    raise ConfigurationWriteError(message, code="git_exclusion_unavailable")
                excluded_from_git = True
            else:
                excluded_from_git = False

            try:
                if not target_exists:
                    if template is None:
                        raise ConfigFormatError(
                            "The configuration target and template are both absent.",
                            code="configuration_unavailable",
                        )
                    atomic_copy(
                        template,
                        target,
                        secret=classification.secret_bearing,
                    )
                    base_text = read_utf8_text(template)
                rendered = render_updated(base_text, fmt, typed)
                atomic_write_text(
                    target,
                    rendered,
                    secret=classification.secret_bearing,
                )
            except (ConfigFormatError, ConfigurationPathError, OSError) as exc:
                code = getattr(exc, "code", "configuration_write_failed")
                message = (
                    "The configuration values could not be written; no partial file was published."
                )
                self._fail_submission(
                    request,
                    waiter,
                    code=code,
                    message=message,
                )
                raise ConfigurationWriteError(message, code=code) from exc

            secret_values = [
                str(typed[field.name])
                for field in request.fields
                if (field.secret or classification.secret_bearing)
                and field.name in typed
                and str(typed[field.name])
            ]
            self._redactor.add_secrets(secret_values)

            request.status = RequestStatus.APPLIED
            request.applied_parameters = sorted(typed)
            request.secret_bearing = classification.secret_bearing
            request.classification_reasons = list(classification.reasons)
            request.excluded_from_git = excluded_from_git
            request.updated_at = self._now()
            request.resolved_at = request.updated_at
            request.error = None
            try:
                self._store.save(request)
            except ConfigurationStoreError as exc:
                message = (
                    "The configuration values were written, but the request status "
                    "could not be persisted."
                )
                waiter.error = ConfigurationFatalError(message, code="configuration_store_error")
                self._wake(waiter)
                raise ConfigurationWriteError(message, code="configuration_store_error") from exc

            waiter.result = request
            self._wake(waiter)
            self._notify(request, requested=False)
            logger.info(
                "configuration_applied",
                extra={
                    "context": {
                        "execution_id": execution_id,
                        "request_id": request_id,
                        "target_file": target_relative,
                        "parameters": list(request.applied_parameters),
                        "secret_bearing": classification.secret_bearing,
                        "excluded_from_git": excluded_from_git,
                    }
                },
            )
            return request

    # ---- lifecycle -----------------------------------------------------

    def cancel_pending(self, execution_id: str) -> None:
        """Mark pending requests cancelled; idempotent."""
        with self._lock:
            for request in self._pending_for_execution(execution_id):
                waiter = self._waiters.get(request.request_id)
                self._finish_request(
                    request,
                    waiter,
                    status=RequestStatus.CANCELLED,
                    code="cancelled",
                    message="The Execution was cancelled while awaiting configuration.",
                )

    def expire_all_pending(self) -> None:
        """Expire stale pending requests after a server restart."""
        for request in self._store.list_pending():
            waiter = self._waiters.get(request.request_id)
            self._finish_request(
                request,
                waiter,
                status=RequestStatus.EXPIRED,
                code="configuration_expired",
                message=(
                    "The configuration request expired because the server restarted "
                    "or the Execution ended."
                ),
            )

    # ---- internals -----------------------------------------------------

    def _resolve_target(self, guard: ConfigurationPathGuard, target_file: str) -> tuple[Path, str]:
        try:
            target = guard.resolve(target_file, label="target file")
        except ConfigurationPathError as exc:
            raise ConfigurationFatalError(exc.message, code=exc.code) from exc
        return target, guard.relative(target)

    def _resolve_template(
        self,
        guard: ConfigurationPathGuard,
        *,
        template_file: str | None,
        target: Path,
        target_relative: str,
        target_exists: bool,
    ) -> tuple[Path | None, str | None]:
        explicit = template_file
        if explicit:
            try:
                template = guard.resolve(explicit, label="template file")
            except ConfigurationPathError as exc:
                raise ConfigurationFatalError(exc.message, code=exc.code) from exc
            if not template.is_file():
                raise ConfigurationFatalError(
                    "The configuration template does not exist.",
                    code="configuration_unavailable",
                )
            if is_secret_file(template.name):
                raise ConfigurationFatalError(
                    "A secret-bearing file may not be used as a configuration template.",
                    code="secret_template",
                )
            if target_exists and template == target:
                raise ConfigurationFatalError(
                    "The configuration template and target must be different files.",
                    code="invalid_configuration_path",
                )
            return template, guard.relative(template)
        if target_exists:
            return None, None
        discovered = discover_template(guard, target_relative)
        if discovered is None:
            raise ConfigurationFatalError(
                f"No working configuration file or template exists for "
                f"{target_relative!r}. Code Factory will not invent a configuration "
                "format. Add a template to the repository or request values for an "
                "existing file.",
                code="configuration_unavailable",
            )
        try:
            template = guard.resolve(discovered, label="template file")
        except ConfigurationPathError as exc:
            raise ConfigurationFatalError(exc.message, code=exc.code) from exc
        if is_secret_file(template.name):
            raise ConfigurationFatalError(
                "A secret-bearing file may not be used as a configuration template.",
                code="secret_template",
            )
        return template, guard.relative(template)

    def _resolve_format(
        self,
        primary_relative: str,
        *,
        target_relative: str,
        template_relative: str | None,
        target_exists: bool,
    ) -> ConfigurationFormat:
        target_format = detect_format(target_relative)
        template_format = detect_format(template_relative) if template_relative else None
        if target_exists:
            if target_format is None:
                raise ConfigurationFatalError(
                    f"The configuration file {target_relative!r} uses an unsupported "
                    "format. Supported formats are dotenv, properties, JSON, YAML, and TOML.",
                    code="unsupported_config_format",
                )
            if template_format is not None and template_format is not target_format:
                raise ConfigurationFatalError(
                    "The configuration template and working file use different formats.",
                    code="template_format_mismatch",
                )
            return target_format
        if template_format is None:
            raise ConfigurationFatalError(
                f"The configuration template {primary_relative!r} uses an unsupported "
                "format. Supported formats are dotenv, properties, JSON, YAML, and TOML.",
                code="unsupported_config_format",
            )
        return template_format

    def _read_base(
        self,
        *,
        target: Path,
        template: Path | None,
        target_exists: bool,
        target_relative: str,
        template_relative: str | None,
    ) -> tuple[str, str]:
        source = target if target_exists else template
        source_name = target_relative if target_exists else (template_relative or target_relative)
        if source is None:
            raise ConfigurationFatalError(
                "No configuration file or template is available.",
                code="configuration_unavailable",
            )
        try:
            return read_utf8_text(source), source_name
        except ConfigurationPathError as exc:
            raise ConfigurationFatalError(exc.message, code=exc.code) from exc

    def _validate_fields(self, fields: Sequence[ConfigField]) -> None:
        if not fields:
            raise ConfigurationValidationError(
                "At least one configuration field is required.",
                code="configuration_fields_required",
            )
        if len(fields) > self._max_fields:
            raise ConfigurationValidationError(
                f"At most {self._max_fields} configuration fields are allowed.",
                code="too_many_configuration_fields",
            )
        names: set[str] = set()
        for field in fields:
            if field.name in names:
                raise ConfigurationValidationError(
                    f"Duplicate configuration field {field.name!r}.",
                    code="duplicate_configuration_field",
                )
            names.add(field.name)
            if field.type not in SUPPORTED_FIELD_TYPES:
                raise ConfigurationValidationError(
                    f"Field {field.name!r} has an unsupported type.",
                    code="unsupported_field_type",
                )

    def _fields_with_existing_state(
        self,
        fields: Sequence[ConfigField],
        *,
        base_text: str,
        fmt: ConfigurationFormat,
        file_secret: bool,
    ) -> list[ConfigField]:
        try:
            parameters = parse_parameters(
                base_text,
                fmt,
                include_values=False,
                file_secret=file_secret,
            )
        except ConfigFormatError as exc:
            raise ConfigurationFatalError(exc.message, code=exc.code) from exc
        by_name = {parameter.name: parameter for parameter in parameters}
        result: list[ConfigField] = []
        for field in fields:
            parameter = by_name.get(field.name)
            if parameter is None:
                result.append(field)
                continue
            if not parameter.editable:
                try:
                    ensure_supported_type(parameter.type, field.name)
                except ConfigFormatError as exc:
                    raise ConfigurationFatalError(exc.message, code=exc.code) from exc
                raise ConfigurationFatalError(
                    f"Configuration key {field.name!r} is not a simple editable value.",
                    code="non_scalar_config_key",
                )
            if parameter.type in {"integer", "boolean"} and parameter.type != field.type:
                raise ConfigurationFatalError(
                    f"Configuration key {field.name!r} already has type "
                    f"{parameter.type!r}; requested type {field.type!r} does not match.",
                    code="field_type_mismatch",
                )
            result.append(replace(field, has_value=parameter.has_value))
        return result

    @staticmethod
    def _safe_existing_keys(base_text: str, fmt: ConfigurationFormat) -> set[str]:
        try:
            return existing_keys(base_text, fmt)
        except ConfigFormatError as exc:
            raise ConfigurationFatalError(exc.message, code=exc.code) from exc

    def _validate_values(self, request: ConfigurationRequest, values: Any) -> dict[str, Any]:
        if not isinstance(values, dict):
            raise ConfigurationValidationError(
                "Configuration values must be an object.",
                code="invalid_configuration_values",
            )
        allowed = request.field_names
        # Do not echo arbitrary caller-supplied keys: a malformed request could
        # place a secret in a key position, and exception messages must stay
        # value-free.
        if any(str(key) not in allowed for key in values):
            raise ConfigurationValidationError(
                "The submission contains unknown configuration fields.",
                code="unknown_configuration_fields",
            )
        typed: dict[str, Any] = {}
        for field in request.fields:
            raw = values.get(field.name)
            if raw is None or (isinstance(raw, str) and raw == ""):
                if field.required:
                    raise ConfigurationValidationError(
                        f"Field {field.name!r} is required.",
                        code="missing_configuration_value",
                    )
                continue
            if not isinstance(raw, str):
                raise ConfigurationValidationError(
                    f"Field {field.name!r} must be a string.",
                    code="invalid_configuration_value",
                )
            if len(raw) > self._max_value_chars:
                raise ConfigurationValidationError(
                    f"Field {field.name!r} exceeds the maximum allowed length.",
                    code="configuration_value_too_large",
                )
            if any(character in raw for character in ("\x00", "\n", "\r")):
                raise ConfigurationValidationError(
                    f"Field {field.name!r} may not contain control characters.",
                    code="invalid_configuration_value",
                )
            try:
                typed[field.name] = coerce_value(field.name, raw, field.type)
            except ConfigFormatError as exc:
                raise ConfigurationValidationError(exc.message, code=exc.code) from exc
        return typed

    def _pending_for_execution(self, execution_id: str) -> list[ConfigurationRequest]:
        return [
            request
            for request in self._store.list_pending()
            if request.execution_id == execution_id
        ]

    def _expire_previous_pending(
        self,
        *,
        owner_key: str,
        execution_id: str,
        except_request_id: str,
    ) -> None:
        for request in self._store.list_for_execution(
            owner_key=owner_key, execution_id=execution_id
        ):
            if request.request_id == except_request_id:
                continue
            if request.status is not RequestStatus.PENDING:
                continue
            self._finish_request(
                request,
                self._waiters.get(request.request_id),
                status=RequestStatus.EXPIRED,
                code="configuration_superseded",
                message="A newer configuration request replaced this one.",
            )

    def _fail_submission(
        self,
        request: ConfigurationRequest,
        waiter: _Waiter,
        *,
        code: str,
        message: str,
    ) -> None:
        request.status = RequestStatus.FAILED
        request.updated_at = self._now()
        request.resolved_at = request.updated_at
        request.error = {"code": code, "message": message}
        try:
            self._store.save(request)
        except ConfigurationStoreError:
            logger.exception(
                "configuration_request_save_failed",
                extra={"context": {"execution_id": request.execution_id}},
            )
        waiter.error = ConfigurationFatalError(message, code=code)
        self._wake(waiter)
        self._notify(request, requested=False)
        logger.warning(
            "configuration_failed",
            extra={
                "context": {
                    "execution_id": request.execution_id,
                    "request_id": request.request_id,
                    "code": code,
                }
            },
        )

    def _finish_request(
        self,
        request: ConfigurationRequest,
        waiter: _Waiter | None,
        *,
        status: RequestStatus,
        code: str,
        message: str,
    ) -> None:
        if request.status is not RequestStatus.PENDING:
            return
        request.status = status
        request.updated_at = self._now()
        request.resolved_at = request.updated_at
        request.error = {"code": code, "message": message}
        try:
            self._store.save(request)
        except ConfigurationStoreError:
            logger.exception(
                "configuration_request_save_failed",
                extra={"context": {"execution_id": request.execution_id}},
            )
        if waiter is not None:
            waiter.error = ConfigurationFatalError(message, code=code)
            self._wake(waiter)
        self._notify(request, requested=False)

    @staticmethod
    def _wake(waiter: _Waiter) -> None:
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is waiter.loop:
            waiter.event.set()
        else:
            waiter.loop.call_soon_threadsafe(waiter.event.set)

    def _notify(self, request: ConfigurationRequest, *, requested: bool) -> None:
        observer = self._observer
        if observer is None:
            return
        try:
            if requested:
                observer.configuration_requested(request)
            else:
                observer.configuration_resolved(request)
        except Exception:
            logger.exception(
                "configuration_observer_failed",
                extra={"context": {"execution_id": request.execution_id}},
            )


__all__ = [
    "ConfigurationObserver",
    "ConfigurationService",
    "DEFAULT_MAX_FIELDS",
    "DEFAULT_MAX_VALUE_CHARS",
    "DEFAULT_TIMEOUT_SECONDS",
]
