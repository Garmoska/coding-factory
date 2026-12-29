"""Credential provider seam for Git System Operations.

Only Runtime uses this. Agents never receive the returned token; the value is
passed directly to the Git CLI environment by the Workspace Manager.
"""

from __future__ import annotations

from typing import Protocol


class GitCredentialProvider(Protocol):
    """Supply a per-user GitHub token for a Git operation."""

    async def access_token(self, user_key: str) -> str:
        """Return a valid token or raise an integration error."""


class GitHubCredentialProvider:
    """Adapt the GitHub adapter to the credential-provider contract."""

    def __init__(self, github: object) -> None:
        self._github = github

    async def access_token(self, user_key: str) -> str:
        return await self._github.access_token(user_key)  # type: ignore[attr-defined]

    async def access_token_for_repository(
        self, user_key: str, *, owner: str, repository: str
    ) -> str:
        """Prefer a repository-scoped token (GitHub App installation token)."""
        resolver = getattr(self._github, "access_token_for_repository", None)
        if callable(resolver):
            return await resolver(user_key, owner=owner, repository=repository)
        return await self.access_token(user_key)
