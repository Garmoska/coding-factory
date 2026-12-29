"""Jira REST adapter using a user's Atlassian OAuth 2.0 3LO access token."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx

from ...core.config import Settings
from ...identity.users import UserStore
from ..errors import (
    IntegrationError,
    IntegrationNotConfigured,
    IntegrationNotConnected,
    IntegrationPermissionDenied,
    IntegrationRateLimited,
    IntegrationReauthenticationRequired,
    IntegrationResourceNotFound,
    IntegrationSiteSelectionRequired,
    IntegrationUnavailable,
    UnsupportedIntegrationOperation,
    UpstreamError,
)
from ..mcp.tools import (
    IssueView,
    TransitionOption,
    validate_comment,
    validate_issue_key,
)
from ..oauth.refresh import TokenRefreshCoordinator
from ..oauth.token_store import TokenStore
from .adapter import CommentResult, TransitionResult
from .auth3lo import Atlassian3LOAuthService, AtlassianSite

logger = logging.getLogger(__name__)


def _display(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value if value.strip() else None
    if isinstance(value, dict):
        for key in ("displayName", "name", "value", "summary", "key"):
            inner = value.get(key)
            if isinstance(inner, str) and inner.strip():
                return inner
    return None


def _adf_text(node: Any) -> str:
    """Extract plain text from an Atlassian Document Format value."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(_adf_text(item) for item in node)
    if isinstance(node, dict):
        if node.get("type") == "text" and isinstance(node.get("text"), str):
            return str(node["text"])
        parts = [_adf_text(child) for child in node.get("content") or []]
        separator = "\n" if node.get("type") in {"paragraph", "heading", "listItem"} else ""
        return separator.join(part for part in parts if part)
    return ""


def _adf_document(text: str) -> dict[str, Any]:
    return {
        "type": "doc",
        "version": 1,
        "content": [
            {
                "type": "paragraph",
                "content": [{"type": "text", "text": text}],
            }
        ],
    }


class JiraRestAdapter:
    """Per-user Jira reads, comments, and transitions through Jira Cloud REST."""

    provider = "atlassian_3lo"
    metadata_key = "atlassian"

    def __init__(
        self,
        settings: Settings,
        oauth: Atlassian3LOAuthService,
        tokens: TokenStore,
        http_client: httpx.AsyncClient,
        *,
        users: UserStore | None = None,
        refresh_coordinator: TokenRefreshCoordinator | None = None,
    ) -> None:
        self._settings = settings
        self._oauth = oauth
        self._tokens = tokens
        self._http = http_client
        self._users = users
        self._refresh = refresh_coordinator or TokenRefreshCoordinator(tokens)

    # ---- status / credentials ------------------------------------------

    async def status(self, user_key: str) -> str:
        try:
            tokens = self._tokens.get(self.provider, user_key)
        except IntegrationError:
            return "unavailable"
        if tokens is None:
            return "not_connected"
        if tokens.is_expired() and not tokens.refresh_token:
            return "reauth_required"
        return "connected"

    def disconnect(self, user_key: str) -> None:
        self._tokens.delete(self.provider, user_key)
        if self._users is not None:
            self._users.remove_integration(user_key, self.metadata_key)

    async def revoke_and_disconnect(self, user_key: str) -> None:
        tokens = None
        try:
            tokens = self._tokens.get(self.provider, user_key)
        except IntegrationError:
            tokens = None
        if tokens is not None:
            await self._oauth.revoke(tokens.access_token)
        self.disconnect(user_key)

    async def _access_token(self, user_key: str) -> str:
        return await self._refresh.get_access_token(self.provider, user_key, self._oauth)

    # ---- site selection ------------------------------------------------

    def _metadata(self, user_key: str) -> dict[str, Any]:
        if self._users is None:
            return {}
        user = self._users.get_by_id(user_key)
        if user is None:
            return {}
        return dict(user.integrations.get(self.metadata_key, {}))

    def _update_metadata(self, user_key: str, **fields: Any) -> dict[str, Any]:
        metadata = {**self._metadata(user_key), **fields}
        if self._users is not None:
            self._users.update_integration(user_key, self.metadata_key, metadata)
        return metadata

    async def after_connect(self, user_key: str) -> dict[str, Any]:
        """Record connection time and discover/select accessible Jira sites."""
        metadata = self._update_metadata(
            user_key,
            last_connected_at=datetime.now(UTC).isoformat(),
        )
        try:
            sites = await self.list_sites(user_key)
        except IntegrationError as exc:
            logger.warning(
                "atlassian_sites_discovery_failed",
                extra={"context": {"reason": exc.code}},
            )
            return metadata
        if len(sites) == 1 and not metadata.get("selected_site"):
            self._select_from_sites(user_key, sites, sites[0])
        return self._metadata(user_key)

    async def list_sites(self, user_key: str) -> list[AtlassianSite]:
        token = await self._access_token(user_key)
        sites = await self._oauth.accessible_resources(token)
        self._update_metadata(
            user_key,
            sites=[site.to_dict() for site in sites],
            sites_refreshed_at=datetime.now(UTC).isoformat(),
        )
        return sites

    async def select_site(self, user_key: str, cloud_id: str) -> dict[str, Any]:
        if not cloud_id or len(cloud_id) > 200:
            raise IntegrationError(
                "A valid Atlassian site cloud ID is required.",
                code="atlassian_site_invalid",
                status_code=400,
            )
        sites = await self.list_sites(user_key)
        chosen = next((site for site in sites if site.cloud_id == cloud_id), None)
        if chosen is None:
            raise IntegrationResourceNotFound(
                "The selected Atlassian site is not accessible to this account."
            )
        return self._select_from_sites(user_key, sites, chosen)

    def _select_from_sites(
        self, user_key: str, sites: list[AtlassianSite], site: AtlassianSite
    ) -> dict[str, Any]:
        return self._update_metadata(
            user_key,
            sites=[item.to_dict() for item in sites],
            selected_site=site.to_dict(),
            account=site.name,
            site_url=site.url,
        )

    def selected_site(self, user_key: str) -> dict[str, Any] | None:
        metadata = self._metadata(user_key)
        selected = metadata.get("selected_site")
        if isinstance(selected, dict) and selected.get("cloud_id"):
            return selected
        if self._settings.atlassian_cloud_id:
            return {
                "cloud_id": self._settings.atlassian_cloud_id,
                "url": (self._settings.atlassian_site_url or "").rstrip("/"),
                "name": self._settings.atlassian_site_url or self._settings.atlassian_cloud_id,
            }
        sites = metadata.get("sites")
        if isinstance(sites, list) and len(sites) == 1 and isinstance(sites[0], dict):
            return sites[0]
        return None

    def _require_site(self, user_key: str) -> dict[str, Any]:
        site = self.selected_site(user_key)
        if site is not None:
            return site
        metadata = self._metadata(user_key)
        sites = metadata.get("sites")
        if isinstance(sites, list) and len(sites) > 1:
            raise IntegrationSiteSelectionRequired(
                "Multiple Atlassian sites are accessible; select the Jira site to use."
            )
        raise IntegrationSiteSelectionRequired(
            "No accessible Atlassian site is available; reconnect Atlassian or select a site."
        )

    # ---- REST operations ------------------------------------------------

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        user_key: str,
        cloud_id: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        token = await self._access_token(user_key)
        base = self._settings.atlassian_api_base_url.rstrip("/")
        url = f"{base}/ex/jira/{quote(cloud_id, safe='')}/rest/api/3{path}"
        headers = {
            "Accept": "application/json",
            "User-Agent": "code-factory",
            "Authorization": f"Bearer {token}",
        }
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        try:
            response = await self._http.request(
                method,
                url,
                headers=headers,
                params=params,
                json=json_body,
            )
        except httpx.HTTPError as exc:
            raise IntegrationUnavailable("Could not reach Jira.") from exc
        status = response.status_code
        if status in {200, 201, 204}:
            if status == 204 or not response.content:
                return None
            try:
                return response.json()
            except ValueError as exc:
                raise UpstreamError("Jira returned invalid JSON.") from exc
        if status == 401:
            self._tokens.delete(self.provider, user_key)
            raise IntegrationReauthenticationRequired(
                "Jira rejected the token; reconnect Atlassian."
            )
        if status == 403:
            raise IntegrationPermissionDenied(
                "Jira denied access to the requested resource for this account."
            )
        if status == 404:
            raise IntegrationResourceNotFound("Jira resource was not found or is not accessible.")
        if status == 429:
            raise IntegrationRateLimited("Jira rate limit reached; try again later.")
        if status >= 500:
            raise IntegrationUnavailable(f"Jira returned HTTP {status}; try again later.")
        raise UpstreamError(f"Jira returned HTTP {status}.")

    async def find_issue(self, user_key: str, raw_key: str) -> IssueView:
        issue_key = validate_issue_key(raw_key)
        await self._access_token(user_key)
        site = self._require_site(user_key)
        payload = await self._request_json(
            "GET",
            f"/issue/{quote(issue_key, safe='')}",
            user_key=user_key,
            cloud_id=str(site["cloud_id"]),
            params={
                "fields": (
                    "summary,description,status,issuetype,priority,assignee,reporter,"
                    "created,updated"
                )
            },
        )
        if not isinstance(payload, dict):
            raise UpstreamError("Jira issue response was not an object.")
        fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
        status_name = _display(fields.get("status"))
        issue_url = (
            f"{str(site.get('url') or '').rstrip('/')}/browse/{issue_key}"
            if site.get("url")
            else None
        )
        values: list[tuple[str, Any]] = [
            ("Issue Key", payload.get("key") or issue_key),
            ("Summary", _display(fields.get("summary"))),
            ("Description", _adf_text(fields.get("description")) or None),
            ("Status", status_name),
            ("Priority", _display(fields.get("priority"))),
            ("Issue Type", _display(fields.get("issuetype"))),
            ("Assignee", _display(fields.get("assignee"))),
            ("Reporter", _display(fields.get("reporter"))),
            ("Created", _display(fields.get("created"))),
            ("Updated", _display(fields.get("updated"))),
            ("Jira URL", issue_url),
        ]
        display_fields = [(label, value) for label, value in values if value]
        logger.info(
            "atlassian_issue_read",
            extra={"context": {"source": "rest", "issue_key": issue_key}},
        )
        return IssueView(
            fields=display_fields,
            raw_text=json.dumps(payload, ensure_ascii=False),
            structured=True,
            status=status_name,
        )

    async def issue_status(self, user_key: str, raw_key: str) -> str | None:
        view = await self.find_issue(user_key, raw_key)
        return view.status

    async def add_comment(self, user_key: str, raw_key: str, raw_comment: str) -> CommentResult:
        issue_key = validate_issue_key(raw_key)
        comment = validate_comment(raw_comment)
        await self._access_token(user_key)
        site = self._require_site(user_key)
        result = await self._request_json(
            "POST",
            f"/issue/{quote(issue_key, safe='')}/comment",
            user_key=user_key,
            cloud_id=str(site["cloud_id"]),
            json_body={"body": _adf_document(comment)},
        )
        logger.info(
            "atlassian_comment_added",
            extra={"context": {"source": "rest", "issue_key": issue_key}},
        )
        comment_id = result.get("id") if isinstance(result, dict) else None
        return CommentResult(
            issue_key=issue_key,
            tool_name="rest:add_comment",
            raw_text=json.dumps({"id": comment_id}),
        )

    async def list_comments(self, user_key: str, raw_key: str) -> None:
        raise UnsupportedIntegrationOperation(
            "Jira comment listing is not implemented for the REST adapter."
        )

    async def list_transitions(self, user_key: str, raw_key: str) -> list[TransitionOption]:
        issue_key = validate_issue_key(raw_key)
        await self._access_token(user_key)
        site = self._require_site(user_key)
        payload = await self._request_json(
            "GET",
            f"/issue/{quote(issue_key, safe='')}/transitions",
            user_key=user_key,
            cloud_id=str(site["cloud_id"]),
        )
        transitions = payload.get("transitions") if isinstance(payload, dict) else None
        options: list[TransitionOption] = []
        if isinstance(transitions, list):
            for item in transitions:
                if not isinstance(item, dict):
                    continue
                identifier = item.get("id")
                name = item.get("name")
                if not isinstance(identifier, (str, int)) or not isinstance(name, str):
                    continue
                to_value = item.get("to") if isinstance(item.get("to"), dict) else {}
                target = to_value.get("name") if isinstance(to_value.get("name"), str) else None
                options.append(
                    TransitionOption(id=str(identifier), name=name, target_status=target)
                )
        logger.info(
            "atlassian_transitions_listed",
            extra={
                "context": {
                    "source": "rest",
                    "issue_key": issue_key,
                    "count": len(options),
                }
            },
        )
        return options

    async def transition_issue(
        self,
        user_key: str,
        raw_key: str,
        *,
        transition_id: str | None = None,
        transition_name: str | None = None,
    ) -> TransitionResult:
        issue_key = validate_issue_key(raw_key)
        await self._access_token(user_key)
        site = self._require_site(user_key)
        resolved_id = transition_id
        resolved_name = transition_name
        if not resolved_id:
            if not resolved_name:
                raise IntegrationError(
                    "A discovered transition id or name is required.",
                    code="invalid_transition",
                    status_code=422,
                )
            options = await self.list_transitions(user_key, issue_key)
            wanted = resolved_name.casefold()
            match = next(
                (
                    option
                    for option in options
                    if option.name.casefold() == wanted
                    or (option.target_status or "").casefold() == wanted
                ),
                None,
            )
            if match is None:
                raise IntegrationError(
                    f"Transition '{resolved_name}' is not available for {issue_key}.",
                    code="invalid_transition",
                    status_code=422,
                )
            resolved_id = match.id
            resolved_name = match.name
        await self._request_json(
            "POST",
            f"/issue/{quote(issue_key, safe='')}/transitions",
            user_key=user_key,
            cloud_id=str(site["cloud_id"]),
            json_body={"transition": {"id": resolved_id}},
        )
        logger.info(
            "atlassian_transition_applied",
            extra={
                "context": {
                    "source": "rest",
                    "issue_key": issue_key,
                    "transition_id": resolved_id,
                }
            },
        )
        return TransitionResult(
            issue_key=issue_key,
            tool_name="rest:transition_issue",
            transition_id=resolved_id,
            transition_name=resolved_name,
            raw_text="",
        )


__all__ = ["JiraRestAdapter", "IntegrationNotConfigured", "IntegrationNotConnected"]
