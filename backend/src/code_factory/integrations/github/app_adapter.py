"""GitHub App adapter: user installations, repository access, scoped tokens."""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx

from ...core.config import Settings
from ...identity.users import UserStore
from ..errors import (
    IntegrationError,
    IntegrationNotConnected,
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
from .app_jwt import create_app_jwt, load_private_key_pem
from .app_oauth import GitHubAppOAuthService
from .base import GitHubAdapterBase

logger = logging.getLogger(__name__)

_NEXT_LINK = re.compile(r'<([^>]+)>;\s*rel="next"')
_MAX_PAGES = 10
# Minimal GitHub App permissions needed by Code Factory: read repository
# metadata and push commits/branches (no PR creation in the MVP).
_MINIMAL_PERMISSIONS = {"contents": "write", "metadata": "read"}


def _parse_iso_epoch(value: Any) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


class GitHubAppAdapter(GitHubAdapterBase):
    """Per-user GitHub App integration with installation-scoped tokens."""

    provider = "github_app"
    metadata_key = "github"

    def __init__(
        self,
        settings: Settings,
        oauth: GitHubAppOAuthService,
        tokens: TokenStore,
        http_client: httpx.AsyncClient,
        *,
        users: UserStore | None = None,
        refresh_coordinator: TokenRefreshCoordinator | None = None,
        now: Callable[[], float] = time.time,
    ) -> None:
        super().__init__(settings, oauth, tokens, refresh_coordinator=refresh_coordinator)
        self._http = http_client
        self._users = users
        self._now = now
        self._token_cache: dict[tuple[int, str, bool], tuple[str, float]] = {}
        self._cache_lock = threading.Lock()
        self._install_locks: dict[tuple[int, str, bool], asyncio.Lock] = {}

    @property
    def _api_base(self) -> str:
        return self._settings.github_app_api_base_url.rstrip("/")

    def is_configured(self) -> bool:
        return self._settings.github_app_configured

    @property
    def install_url(self) -> str | None:
        slug = self._settings.github_app_slug
        if not slug:
            return None
        return f"{self._settings.github_app_install_base_url.rstrip('/')}/{slug}/installations/new"

    # ---- metadata -------------------------------------------------------

    def _metadata(self, user_key: str) -> dict[str, Any]:
        if self._users is None:
            return {}
        user = self._users.get_by_id(user_key)
        return dict(user.integrations.get(self.metadata_key, {})) if user else {}

    def _update_metadata(self, user_key: str, **fields: Any) -> dict[str, Any]:
        metadata = {**self._metadata(user_key), **fields}
        if self._users is not None:
            self._users.update_integration(user_key, self.metadata_key, metadata)
        return metadata

    # ---- status / lifecycle --------------------------------------------

    async def status(self, user_key: str) -> str:
        if not self.is_configured():
            return "not_configured"
        try:
            tokens = self._tokens.get(self.provider, user_key)
        except IntegrationError:
            return "unavailable"
        if tokens is None:
            return "not_connected"
        if tokens.is_expired() and not tokens.refresh_token:
            return "reauth_required"
        try:
            installations = await self._fetch_installations(user_key)
        except IntegrationReauthenticationRequired:
            return "reauth_required"
        except IntegrationError:
            cached = self._metadata(user_key).get("installations")
            if isinstance(cached, list) and cached:
                return "connected"
            if isinstance(cached, list) and not cached:
                return "installation_required"
            return "connected"
        if self._active_installations(installations):
            return "connected"
        return "installation_required"

    def disconnect(self, user_key: str) -> None:
        installation_ids = self._token_installations(user_key)
        self._tokens.delete(self.provider, user_key)
        if self._users is not None:
            self._users.remove_integration(user_key, self.metadata_key)
        with self._cache_lock:
            for key in [k for k in self._token_cache if k[0] in installation_ids]:
                self._token_cache.pop(key, None)

    def _token_installations(self, user_key: str) -> set[int]:
        cached = self._metadata(user_key).get("installations")
        if not isinstance(cached, list):
            return set()
        return {
            int(item["id"])
            for item in cached
            if isinstance(item, dict) and isinstance(item.get("id"), int)
        }

    async def revoke_and_disconnect(self, user_key: str) -> None:
        tokens = None
        try:
            tokens = self._tokens.get(self.provider, user_key)
        except IntegrationError:
            tokens = None
        if tokens is not None:
            await self._oauth.revoke(tokens.access_token)
        self.disconnect(user_key)

    async def on_connected(self, user_key: str, user: Any) -> dict[str, Any]:
        """Record authorization metadata and discover installations."""
        self._update_metadata(
            user_key,
            mode="github_app",
            account=getattr(user, "login", None),
            account_name=getattr(user, "display_name", None),
            last_connected_at=datetime.now(UTC).isoformat(),
        )
        try:
            await self._fetch_installations(user_key)
        except IntegrationError as exc:
            logger.warning(
                "github_app_installation_discovery_failed",
                extra={"context": {"reason": exc.code}},
            )
        return self._metadata(user_key)

    # ---- installation discovery ----------------------------------------

    @staticmethod
    def _active_installations(installations: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [item for item in installations if not item.get("suspended_at")]

    def _headers(self, token: str) -> dict[str, str]:
        return {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "code-factory",
            "Authorization": f"Bearer {token}",
        }

    async def _get_json(
        self,
        url: str,
        *,
        headers: dict[str, str],
        params: dict[str, Any] | None = None,
        user_key: str,
    ) -> httpx.Response:
        try:
            response = await self._http.get(url, headers=headers, params=params)
        except httpx.HTTPError as exc:
            raise IntegrationUnavailable("Could not reach GitHub.") from exc
        status = response.status_code
        if status // 100 == 2:
            return response
        if status == 401:
            self._tokens.delete(self.provider, user_key)
            raise IntegrationReauthenticationRequired(
                "GitHub rejected the token; reconnect GitHub."
            )
        if status == 403:
            if response.headers.get("X-RateLimit-Remaining") == "0" or response.headers.get(
                "Retry-After"
            ):
                raise IntegrationRateLimited("GitHub rate limit reached; try again later.")
            raise IntegrationPermissionDenied("GitHub denied access to the requested resource.")
        if status == 404:
            raise IntegrationResourceNotFound("GitHub resource was not found or is not accessible.")
        if status == 429:
            raise IntegrationRateLimited("GitHub rate limit reached; try again later.")
        if status >= 500:
            raise IntegrationUnavailable(f"GitHub returned HTTP {status}; try again later.")
        raise UpstreamError(f"GitHub returned HTTP {status}.")

    async def _paginated(
        self,
        path: str,
        *,
        token: str,
        user_key: str,
        list_key: str | None = None,
    ) -> list[Any]:
        items: list[Any] = []
        url: str | None = f"{self._api_base}{path}"
        params: dict[str, Any] | None = {"per_page": 100}
        pages = 0
        while url and pages < _MAX_PAGES:
            response = await self._get_json(
                url, headers=self._headers(token), params=params, user_key=user_key
            )
            try:
                payload = response.json()
            except ValueError as exc:
                raise UpstreamError("GitHub returned invalid JSON.") from exc
            if list_key is not None:
                if not isinstance(payload, dict):
                    raise UpstreamError("GitHub returned an unexpected response.")
                page_items = payload.get(list_key)
            else:
                page_items = payload
            if not isinstance(page_items, list):
                raise UpstreamError("GitHub returned an unexpected list.")
            items.extend(page_items)
            pages += 1
            params = None
            match = _NEXT_LINK.search(response.headers.get("Link", ""))
            next_url = match.group(1) if match else None
            if next_url is not None and not next_url.startswith(f"{self._api_base}/"):
                raise UpstreamError("GitHub returned an unexpected pagination link.")
            url = next_url
        return items

    async def _fetch_installations(self, user_key: str) -> list[dict[str, Any]]:
        token = await self._access_token(user_key)
        raw_items = await self._paginated(
            "/user/installations",
            token=token,
            user_key=user_key,
            list_key="installations",
        )
        installations: list[dict[str, Any]] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            identifier = item.get("id")
            if not isinstance(identifier, int):
                continue
            account = item.get("account") if isinstance(item.get("account"), dict) else {}
            installations.append(
                {
                    "id": identifier,
                    "account": account.get("login"),
                    "account_type": account.get("type"),
                    "repository_selection": item.get("repository_selection"),
                    "suspended_at": item.get("suspended_at"),
                }
            )
        self._update_metadata(
            user_key,
            installations=installations,
            installations_refreshed_at=datetime.now(UTC).isoformat(),
        )
        return installations

    async def list_installations(self, user_key: str) -> list[dict[str, Any]]:
        return await self._fetch_installations(user_key)

    async def _installation_repositories(
        self, user_key: str, installation_id: int
    ) -> list[RepositoryInfo]:
        token = await self._access_token(user_key)
        items = await self._paginated(
            f"/user/installations/{installation_id}/repositories",
            token=token,
            user_key=user_key,
            list_key="repositories",
        )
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
        name = raw.get("name")
        full_name = raw.get("full_name")
        if (not isinstance(owner, str) or not owner) and isinstance(full_name, str):
            owner, _, name = full_name.partition("/")
        if not isinstance(owner, str) or not owner or not isinstance(name, str) or not name:
            return None
        return RepositoryInfo(
            owner=owner,
            name=name,
            default_branch=(
                raw.get("default_branch") if isinstance(raw.get("default_branch"), str) else None
            ),
            private=raw.get("private") if isinstance(raw.get("private"), bool) else None,
            url=raw.get("html_url") if isinstance(raw.get("html_url"), str) else None,
        )

    async def _find_installation_for_repo(
        self, user_key: str, owner: str, repo: str
    ) -> tuple[dict[str, Any], RepositoryInfo]:
        target = f"{owner}/{repo}".casefold()
        installations = await self._fetch_installations(user_key)
        for installation in self._active_installations(installations):
            repositories = await self._installation_repositories(user_key, installation["id"])
            for repository in repositories:
                if repository.full_name.casefold() == target:
                    return installation, repository
        raise IntegrationResourceNotFound(
            "GitHub repository was not found or is not accessible to the connected "
            "GitHub account and installation."
        )

    # ---- metadata interface --------------------------------------------

    async def list_repositories(
        self, user_key: str, query: str | None = None
    ) -> RepositoryListResult:
        installations = await self._fetch_installations(user_key)
        active = self._active_installations(installations)
        if not active:
            return RepositoryListResult(repositories=[], tool_name="github-app:installations")
        repositories: list[RepositoryInfo] = []
        seen: set[str] = set()
        needle = (query or "").strip().casefold()
        for installation in active:
            for repository in await self._installation_repositories(user_key, installation["id"]):
                folded = repository.full_name.casefold()
                if folded in seen:
                    continue
                if needle and needle not in folded:
                    continue
                seen.add(folded)
                repositories.append(repository)
        logger.info(
            "github_repositories_read",
            extra={"context": {"source": "github-app", "count": len(repositories)}},
        )
        return RepositoryListResult(repositories=repositories, tool_name="github-app:installations")

    async def get_repository(self, user_key: str, owner: str, repo: str) -> RepositoryInfo:
        installation, _basic = await self._find_installation_for_repo(user_key, owner, repo)
        token = await self._installation_token(user_key, installation["id"], repo, write=False)
        response = await self._get_json(
            f"{self._api_base}/repos/{quote(owner, safe='')}/{quote(repo, safe='')}",
            headers=self._headers(token),
            user_key=user_key,
        )
        try:
            repository = self._to_repository(response.json())
        except ValueError as exc:
            raise UpstreamError("GitHub returned invalid JSON.") from exc
        if repository is None:
            raise UpstreamError("GitHub did not return repository metadata.")
        return repository

    # ---- installation tokens -------------------------------------------

    async def _installation_token(
        self,
        user_key: str,
        installation_id: int,
        repo_name: str | None,
        *,
        write: bool,
    ) -> str:
        cache_key = (installation_id, repo_name or "*", write)
        with self._cache_lock:
            cached = self._token_cache.get(cache_key)
        if cached is not None and cached[1] > self._now() + 60:
            return cached[0]
        lock = self._install_locks.get(cache_key)
        if lock is None:
            lock = asyncio.Lock()
            self._install_locks[cache_key] = lock
        async with lock:
            with self._cache_lock:
                cached = self._token_cache.get(cache_key)
            if cached is not None and cached[1] > self._now() + 60:
                return cached[0]
            app_id = self._settings.github_app_id or self._settings.github_app_client_id
            if not app_id:
                raise IntegrationUnavailable("GitHub App ID is not configured.")
            jwt_token = create_app_jwt(
                app_id=str(app_id),
                private_key_pem=load_private_key_pem(self._settings),
                now=self._now,
            )
            permissions = {
                "contents": "write" if write else "read",
                "metadata": "read",
            }
            body: dict[str, Any] = {"permissions": permissions}
            if repo_name:
                body["repositories"] = [repo_name]
            url = f"{self._api_base}/app/installations/{installation_id}/access_tokens"
            try:
                response = await self._http.post(
                    url,
                    headers={
                        **self._headers(jwt_token),
                        "Content-Type": "application/json",
                    },
                    json=body,
                )
            except httpx.HTTPError as exc:
                raise IntegrationUnavailable("Could not reach GitHub.") from exc
            if response.status_code // 100 != 2:
                if response.status_code == 404:
                    raise IntegrationResourceNotFound(
                        "The GitHub App installation is not accessible."
                    )
                if response.status_code == 403:
                    raise IntegrationPermissionDenied(
                        "The GitHub App installation lacks the required permissions."
                    )
                if response.status_code >= 500:
                    raise IntegrationUnavailable(
                        f"GitHub returned HTTP {response.status_code}; try again later."
                    )
                raise UpstreamError(
                    f"GitHub installation token request failed: HTTP {response.status_code}."
                )
            try:
                payload = response.json()
            except ValueError as exc:
                raise UpstreamError("GitHub returned invalid JSON.") from exc
            token_value = payload.get("token") if isinstance(payload, dict) else None
            if not isinstance(token_value, str) or not token_value:
                raise UpstreamError("GitHub installation token response contained no token.")
            expires_at = _parse_iso_epoch(
                payload.get("expires_at") if isinstance(payload, dict) else None
            )
            if expires_at is None:
                expires_at = self._now() + 3600
            with self._cache_lock:
                self._token_cache[cache_key] = (token_value, expires_at)
            return token_value

    async def access_token_for_repository(
        self, user_key: str, *, owner: str, repository: str
    ) -> str:
        """Return a repository-scoped write installation token after access check."""
        installation, _repository = await self._find_installation_for_repo(
            user_key, owner, repository
        )
        return await self._installation_token(user_key, installation["id"], repository, write=True)

    async def access_token(self, user_key: str) -> str:
        """Fallback token when no repository is supplied (single installation only)."""
        installations = await self._fetch_installations(user_key)
        active = self._active_installations(installations)
        if len(active) != 1:
            raise IntegrationError(
                "A repository is required to select a GitHub App installation token.",
                code="github_app_repository_required",
                status_code=409,
            )
        return await self._installation_token(user_key, active[0]["id"], None, write=True)


__all__ = ["GitHubAppAdapter", "IntegrationNotConnected"]
