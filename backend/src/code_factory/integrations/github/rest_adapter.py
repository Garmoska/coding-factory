"""GitHub repository metadata through the GitHub REST API.

This is the open-source default; the MCP adapter remains available when a
self-hosted or hosted GitHub MCP server is configured.
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import quote

import httpx

from ...core.config import Settings
from ..errors import (
    IntegrationError,
    IntegrationPermissionDenied,
    IntegrationRateLimited,
    IntegrationReauthenticationRequired,
    IntegrationResourceNotFound,
    IntegrationUnavailable,
    UpstreamError,
)
from ..models import RepositoryInfo, RepositoryListResult
from ..oauth.refresh import TokenRefreshCoordinator
from ..oauth.token_store import TokenStore
from .base import GitHubAdapterBase
from .oauth import GitHubOAuthService

logger = logging.getLogger(__name__)

_NEXT_LINK = re.compile(r'<([^>]+)>;\s*rel="next"')
_MAX_PAGES = 10


class GitHubRestAdapter(GitHubAdapterBase):
    """Read repository metadata with the authenticated user's OAuth token."""

    def __init__(
        self,
        settings: Settings,
        oauth: GitHubOAuthService,
        tokens: TokenStore,
        http_client: httpx.AsyncClient,
        *,
        refresh_coordinator: TokenRefreshCoordinator | None = None,
    ) -> None:
        super().__init__(settings, oauth, tokens, refresh_coordinator=refresh_coordinator)
        self._http = http_client

    def is_configured(self) -> bool:
        return (
            super().is_configured()
            and self._settings.github_metadata_mode == "rest"
            and bool(self._settings.github_api_base_url.strip())
        )

    async def list_repositories(
        self, user_key: str, query: str | None = None
    ) -> RepositoryListResult:
        token = await self._access_token(user_key)
        try:
            if query:
                payload = await self._get_json(
                    user_key,
                    token,
                    "/search/repositories",
                    params={"q": query, "per_page": 100},
                )
                items = payload.get("items") if isinstance(payload, dict) else None
                repositories = self._map_items(items)
                source = "rest:search/repositories"
            else:
                items = await self._get_paginated(
                    user_key,
                    token,
                    "/user/repos",
                    params={
                        "affiliation": "owner,collaborator,organization_member",
                        "sort": "updated",
                        "per_page": 100,
                    },
                )
                repositories = self._map_items(items)
                source = "rest:/user/repos"
            logger.info(
                "github_repositories_read",
                extra={"context": {"source": source, "count": len(repositories)}},
            )
            return RepositoryListResult(repositories=repositories, tool_name=source)
        except IntegrationError:
            raise
        except httpx.HTTPError as exc:
            raise IntegrationUnavailable("Could not reach GitHub.") from exc
        except Exception as exc:
            raise UpstreamError("GitHub REST repository request failed.") from exc

    async def get_repository(self, user_key: str, owner: str, repo: str) -> RepositoryInfo:
        token = await self._access_token(user_key)
        try:
            payload = await self._get_json(
                user_key,
                token,
                f"/repos/{quote(owner, safe='')}/{quote(repo, safe='')}",
            )
            repository = self._to_repository(payload)
            if repository is None:
                raise UpstreamError("GitHub did not return repository metadata.")
            logger.info(
                "github_repository_read",
                extra={"context": {"source": "rest:/repos"}},
            )
            return repository
        except IntegrationError:
            raise
        except httpx.HTTPError as exc:
            raise IntegrationUnavailable("Could not reach GitHub.") from exc
        except Exception as exc:
            raise UpstreamError("GitHub REST repository request failed.") from exc

    # ---- internals -----------------------------------------------------

    async def _get_json(
        self,
        user_key: str,
        token: str,
        path_or_url: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> Any:
        url = (
            path_or_url
            if path_or_url.startswith("http://") or path_or_url.startswith("https://")
            else f"{self._settings.github_api_base_url.rstrip('/')}{path_or_url}"
        )
        response = await self._http.get(url, headers=self._headers(token), params=params)
        self._raise_for_status(user_key, response)
        try:
            return response.json()
        except ValueError as exc:
            raise UpstreamError("GitHub returned invalid JSON.") from exc

    async def _get_paginated(
        self,
        user_key: str,
        token: str,
        path: str,
        *,
        params: dict[str, Any],
    ) -> list[Any]:
        items: list[Any] = []
        url: str | None = f"{self._settings.github_api_base_url.rstrip('/')}{path}"
        first = True
        pages = 0
        while url and pages < _MAX_PAGES:
            response = await self._http.get(
                url,
                headers=self._headers(token),
                params=params if first else None,
            )
            self._raise_for_status(user_key, response)
            try:
                payload = response.json()
            except ValueError as exc:
                raise UpstreamError("GitHub returned invalid JSON.") from exc
            if not isinstance(payload, list):
                raise UpstreamError("GitHub returned an unexpected repository list.")
            items.extend(payload)
            pages += 1
            first = False
            match = _NEXT_LINK.search(response.headers.get("Link", ""))
            next_url = match.group(1) if match else None
            api_base = f"{self._settings.github_api_base_url.rstrip('/')}/"
            if next_url is not None and not next_url.startswith(api_base):
                raise UpstreamError("GitHub returned an unexpected pagination link.")
            url = next_url
        return items

    def _raise_for_status(self, user_key: str, response: httpx.Response) -> None:
        status = response.status_code
        if status // 100 == 2:
            return
        if status == 401:
            self._tokens.delete(self.provider, user_key)
            raise IntegrationReauthenticationRequired(
                "GitHub rejected the token; reconnect to GitHub."
            )
        if status == 403:
            if response.headers.get("X-RateLimit-Remaining") == "0" or response.headers.get(
                "Retry-After"
            ):
                raise IntegrationRateLimited("GitHub rate limit reached; try again later.")
            raise IntegrationPermissionDenied("GitHub denied access to the requested repository.")
        if status == 404:
            raise IntegrationResourceNotFound(
                "GitHub repository was not found or is not accessible."
            )
        if status == 429:
            raise IntegrationRateLimited("GitHub rate limit reached; try again later.")
        if status >= 500:
            raise IntegrationUnavailable(f"GitHub returned HTTP {status}; try again later.")
        raise UpstreamError(f"GitHub returned HTTP {status}.")

    def _headers(self, token: str) -> dict[str, str]:
        return {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "code-factory",
            "Authorization": f"Bearer {token}",
        }

    def _map_items(self, items: Any) -> list[RepositoryInfo]:
        if not isinstance(items, list):
            return []
        repositories: list[RepositoryInfo] = []
        for item in items:
            repository = self._to_repository(item)
            if repository is not None:
                repositories.append(repository)
        return repositories

    @staticmethod
    def _to_repository(raw: Any) -> RepositoryInfo | None:
        if not isinstance(raw, dict):
            return None
        owner = raw.get("owner")
        if isinstance(owner, dict):
            owner = owner.get("login")
        full_name = raw.get("full_name")
        name = raw.get("name")
        if (not isinstance(owner, str) or not owner) and isinstance(full_name, str):
            owner, _, name = full_name.partition("/")
        if not isinstance(owner, str) or not owner:
            return None
        if not isinstance(name, str) or not name:
            return None
        private = raw.get("private")
        return RepositoryInfo(
            owner=owner,
            name=name,
            default_branch=raw.get("default_branch")
            if isinstance(raw.get("default_branch"), str)
            else None,
            private=private if isinstance(private, bool) else None,
            url=raw.get("html_url") if isinstance(raw.get("html_url"), str) else None,
        )
