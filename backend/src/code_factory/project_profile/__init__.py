"""Root ``CODE_FACTORY.md`` profile generation and the INIT operation."""

from .analyzer import RepositoryAnalysis, analyze_repository, render_profile, scan_repository
from .profile import (
    PROFILE_FILENAME,
    PROFILE_TITLE,
    STALE_AFTER_DAYS,
    ProfileDecision,
    ProfileFormatError,
    decide_init,
    parse_last_updated,
    profile_path,
    validate_profile,
)
from .service import InitFailure, InitService
from .store import InitRecord, InitStatus, InitStore, InitStoreError, JsonInitStore

__all__ = [
    "InitFailure",
    "InitRecord",
    "InitService",
    "InitStatus",
    "InitStore",
    "InitStoreError",
    "JsonInitStore",
    "PROFILE_FILENAME",
    "PROFILE_TITLE",
    "ProfileDecision",
    "ProfileFormatError",
    "RepositoryAnalysis",
    "STALE_AFTER_DAYS",
    "analyze_repository",
    "decide_init",
    "parse_last_updated",
    "profile_path",
    "render_profile",
    "scan_repository",
    "validate_profile",
]
