"""Shared integration result models."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class RepositoryInfo:
    """Provider-neutral repository metadata."""

    owner: str
    name: str
    default_branch: str | None = None
    private: bool | None = None
    url: str | None = None

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"


@dataclass(frozen=True)
class RepositoryListResult:
    """A repository listing plus the source that produced it."""

    repositories: list[RepositoryInfo] = field(default_factory=list)
    tool_name: str = ""
