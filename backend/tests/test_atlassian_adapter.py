"""Jira MCP adapter tests with a fake MCP session."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from code_factory.core.config import Settings
from code_factory.integrations.atlassian.adapter import AtlassianJiraAdapter
from code_factory.integrations.errors import (
    IntegrationNotConnected,
    IntegrationReauthenticationRequired,
    IntegrationUnavailable,
    UnsupportedIntegrationOperation,
    UpstreamError,
)
from code_factory.integrations.mcp.tools import (
    McpInvalidInputError,
    McpToolSelectionError,
    payload_from_result,
    select_transition_list_tool,
)
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.integrations.oauth.token_store import EncryptedTokenStore
from code_factory.integrations.oauth.tokens import OAuthTokens
from code_factory.storage.filesystem import JsonFileStorage
from tests.fakes import FakeMcpClient, FakeMcpFactory, result, tool


class DummyOAuth:
    async def refresh(self, tokens: OAuthTokens) -> OAuthTokens:
        raise IntegrationReauthenticationRequired("refresh failed")


class RefreshingOAuth:
    def __init__(self, access_token: str) -> None:
        self.access_token = access_token

    async def refresh(self, tokens: OAuthTokens) -> OAuthTokens:
        return OAuthTokens(
            access_token=self.access_token,
            refresh_token=tokens.refresh_token,
            expires_at=None,
        )


ISSUE_SCHEMA = {
    "type": "object",
    "properties": {"issueKey": {"type": "string"}},
    "required": ["issueKey"],
}
COMMENT_SCHEMA = {
    "type": "object",
    "properties": {
        "issueKey": {"type": "string"},
        "commentBody": {"type": "string"},
    },
    "required": ["issueKey", "commentBody"],
}


def make_adapter(
    tmp_path: Path,
    *,
    tools: list,
    responses: dict,
    settings: Settings | None = None,
    client: FakeMcpClient | None = None,
) -> tuple[AtlassianJiraAdapter, FakeMcpFactory, EncryptedTokenStore]:
    storage = JsonFileStorage(tmp_path / "storage")
    store = EncryptedTokenStore(storage, TokenCipher(TokenCipher.generate_key()))
    store.set(
        "atlassian",
        "alice",
        OAuthTokens(access_token="atlassian-token", expires_at=None),
    )
    settings = settings or Settings(_env_file=None, app_env="test")
    factory = FakeMcpFactory(client or FakeMcpClient(tools, responses))
    adapter = AtlassianJiraAdapter(settings, DummyOAuth(), store, factory)  # type: ignore[arg-type]
    return adapter, factory, store


async def test_find_issue_selects_tool_and_maps_fields(tmp_path: Path) -> None:
    adapter, factory, _ = make_adapter(
        tmp_path,
        tools=[
            tool("get_issue", "Get a Jira issue", ISSUE_SCHEMA),
            tool("search_issues", "Search Jira issues", ISSUE_SCHEMA),
            tool("create_issue", "Create a Jira issue", ISSUE_SCHEMA),
        ],
        responses={
            "get_issue": result(
                "get_issue",
                structured={
                    "key": "PROJ-123",
                    "fields": {
                        "summary": "Fix it",
                        "description": "Details",
                        "status": {"name": "Open"},
                    },
                },
            )
        },
    )

    view = await adapter.find_issue("alice", "proj-123")

    assert factory.client.calls == [("get_issue", {"issueKey": "PROJ-123"})]
    fields = dict(view.fields)
    assert fields["Issue Key"] == "PROJ-123"
    assert fields["Summary"] == "Fix it"
    assert fields["Status"] == "Open"
    assert view.status == "Open"
    assert factory.requests[0][1] == {"Authorization": "Bearer atlassian-token"}


async def test_issue_status_returns_the_mapped_status(tmp_path: Path) -> None:
    adapter, _, _ = make_adapter(
        tmp_path,
        tools=[tool("get_issue", "Get a Jira issue", ISSUE_SCHEMA)],
        responses={
            "get_issue": result(
                "get_issue",
                structured={
                    "key": "PROJ-123",
                    "fields": {
                        "summary": "Fix it",
                        "status": {"name": "In Review"},
                    },
                },
            )
        },
    )

    assert await adapter.issue_status("alice", "PROJ-123") == "In Review"


async def test_ambiguous_issue_tool_is_rejected(tmp_path: Path) -> None:
    adapter, _, _ = make_adapter(
        tmp_path,
        tools=[
            tool("get_issue", "Get a Jira issue", ISSUE_SCHEMA),
            tool("fetch_issue", "Fetch a Jira issue", ISSUE_SCHEMA),
        ],
        responses={},
    )
    with pytest.raises(McpToolSelectionError):
        await adapter.find_issue("alice", "PROJ-123")


async def test_no_issue_tool_is_rejected(tmp_path: Path) -> None:
    adapter, _, _ = make_adapter(
        tmp_path,
        tools=[tool("create_issue", "Create a Jira issue", ISSUE_SCHEMA)],
        responses={},
    )
    with pytest.raises(McpToolSelectionError):
        await adapter.find_issue("alice", "PROJ-123")


async def test_invalid_issue_key_is_rejected(tmp_path: Path) -> None:
    adapter, _, _ = make_adapter(tmp_path, tools=[], responses={})
    with pytest.raises(McpInvalidInputError):
        await adapter.find_issue("alice", "not-an-issue")


async def test_add_comment_uses_comment_tool(tmp_path: Path) -> None:
    adapter, factory, _ = make_adapter(
        tmp_path,
        tools=[
            tool("get_issue", "Get a Jira issue", ISSUE_SCHEMA),
            tool("add_comment_to_issue", "Add a comment to a Jira issue", COMMENT_SCHEMA),
        ],
        responses={"add_comment_to_issue": result("add_comment_to_issue", text="added")},
    )

    result_obj = await adapter.add_comment("alice", "PROJ-123", "Looks good")

    assert factory.client.calls == [
        (
            "add_comment_to_issue",
            {"issueKey": "PROJ-123", "commentBody": "Looks good"},
        )
    ]
    assert result_obj.raw_text == "added"


async def test_cloud_id_fills_required_argument(tmp_path: Path) -> None:
    schema = {
        "type": "object",
        "properties": {
            "issueKey": {"type": "string"},
            "cloudId": {"type": "string"},
        },
        "required": ["issueKey", "cloudId"],
    }
    adapter, factory, _ = make_adapter(
        tmp_path,
        tools=[tool("get_issue", "Get a Jira issue", schema)],
        responses={"get_issue": result("get_issue", structured={"key": "PROJ-1"})},
        settings=Settings(
            _env_file=None,
            app_env="test",
            atlassian_cloud_id="cloud-123",
        ),
    )
    await adapter.find_issue("alice", "PROJ-1")
    assert factory.client.calls[0][1] == {"issueKey": "PROJ-1", "cloudId": "cloud-123"}


CLOUD_ISSUE_SCHEMA = {
    "type": "object",
    "properties": {
        "issueKey": {"type": "string"},
        "cloudId": {"type": "string"},
    },
    "required": ["issueKey", "cloudId"],
}


async def test_cloud_id_resolved_from_accessible_resources(tmp_path: Path) -> None:
    adapter, factory, _ = make_adapter(
        tmp_path,
        tools=[
            tool(
                "getAccessibleAtlassianResources",
                "Returns the cloudId(s) available to the current user",
                {"type": "object", "properties": {}},
            ),
            tool("get_issue", "Get a Jira issue", CLOUD_ISSUE_SCHEMA),
        ],
        responses={
            "getAccessibleAtlassianResources": result(
                "getAccessibleAtlassianResources",
                structured={
                    "data": {
                        "resources": [
                            {
                                "cloudId": "cloud-123",
                                "url": "https://example.atlassian.net",
                            }
                        ]
                    }
                },
            ),
            "get_issue": result("get_issue", structured={"key": "PROJ-1"}),
        },
        settings=Settings(
            _env_file=None,
            app_env="test",
            atlassian_site_url="https://example.atlassian.net/",
        ),
    )

    await adapter.find_issue("alice", "PROJ-1")

    assert factory.client.calls == [
        ("getAccessibleAtlassianResources", {}),
        ("get_issue", {"issueKey": "PROJ-1", "cloudId": "cloud-123"}),
    ]


async def test_configured_cloud_id_skips_resource_lookup(tmp_path: Path) -> None:
    adapter, factory, _ = make_adapter(
        tmp_path,
        tools=[
            tool(
                "getAccessibleAtlassianResources",
                "Returns the cloudId(s) available to the current user",
                {"type": "object", "properties": {}},
            ),
            tool("get_issue", "Get a Jira issue", CLOUD_ISSUE_SCHEMA),
        ],
        responses={
            "get_issue": result("get_issue", structured={"key": "PROJ-1"}),
        },
        settings=Settings(
            _env_file=None,
            app_env="test",
            atlassian_cloud_id="configured-cloud",
        ),
    )

    await adapter.find_issue("alice", "PROJ-1")

    assert factory.client.calls == [
        ("get_issue", {"issueKey": "PROJ-1", "cloudId": "configured-cloud"}),
    ]


async def test_cloud_id_falls_back_to_site_url(tmp_path: Path) -> None:
    adapter, factory, _ = make_adapter(
        tmp_path,
        tools=[tool("get_issue", "Get a Jira issue", CLOUD_ISSUE_SCHEMA)],
        responses={"get_issue": result("get_issue", structured={"key": "PROJ-1"})},
        settings=Settings(
            _env_file=None,
            app_env="test",
            atlassian_site_url="https://example.atlassian.net/",
        ),
    )

    await adapter.find_issue("alice", "PROJ-1")

    assert factory.client.calls == [
        (
            "get_issue",
            {"issueKey": "PROJ-1", "cloudId": "https://example.atlassian.net"},
        ),
    ]


async def test_multiple_resources_without_site_match_is_rejected(tmp_path: Path) -> None:
    adapter, _, _ = make_adapter(
        tmp_path,
        tools=[
            tool(
                "getAccessibleAtlassianResources",
                "Returns the cloudId(s) available to the current user",
                {"type": "object", "properties": {}},
            ),
            tool("get_issue", "Get a Jira issue", CLOUD_ISSUE_SCHEMA),
        ],
        responses={
            "getAccessibleAtlassianResources": result(
                "getAccessibleAtlassianResources",
                structured={
                    "data": {
                        "resources": [
                            {"cloudId": "one", "url": "https://one.atlassian.net"},
                            {"cloudId": "two", "url": "https://two.atlassian.net"},
                        ]
                    }
                },
            )
        },
    )
    with pytest.raises(McpToolSelectionError):
        await adapter.find_issue("alice", "PROJ-1")


async def test_not_connected_when_no_tokens(tmp_path: Path) -> None:
    storage = JsonFileStorage(tmp_path / "storage")
    store = EncryptedTokenStore(storage, TokenCipher(TokenCipher.generate_key()))
    factory = FakeMcpFactory(FakeMcpClient([], {}))
    adapter = AtlassianJiraAdapter(
        Settings(_env_file=None, app_env="test"),
        DummyOAuth(),  # type: ignore[arg-type]
        store,
        factory,
    )
    with pytest.raises(IntegrationNotConnected):
        await adapter.find_issue("alice", "PROJ-1")


async def test_expired_token_with_failed_refresh_requires_reauth(tmp_path: Path) -> None:
    storage = JsonFileStorage(tmp_path / "storage")
    store = EncryptedTokenStore(storage, TokenCipher(TokenCipher.generate_key()))
    store.set(
        "atlassian",
        "alice",
        OAuthTokens(
            access_token="expired",
            refresh_token="refresh",
            expires_at=datetime.now(UTC) - timedelta(minutes=1),
        ),
    )
    adapter = AtlassianJiraAdapter(
        Settings(_env_file=None, app_env="test"),
        DummyOAuth(),  # type: ignore[arg-type]
        store,
        FakeMcpFactory(FakeMcpClient([], {})),
    )
    with pytest.raises(IntegrationReauthenticationRequired):
        await adapter.find_issue("alice", "PROJ-1")
    assert store.get("atlassian", "alice") is None


class RetryableOAuth(DummyOAuth):
    async def refresh(self, tokens: OAuthTokens) -> OAuthTokens:
        raise IntegrationUnavailable("temporary outage")


async def test_expired_token_preserves_bundle_after_retryable_refresh_failure(
    tmp_path: Path,
) -> None:
    storage = JsonFileStorage(tmp_path / "storage")
    store = EncryptedTokenStore(storage, TokenCipher(TokenCipher.generate_key()))
    store.set(
        "atlassian",
        "alice",
        OAuthTokens(
            access_token="expired",
            refresh_token="refresh",
            expires_at=datetime.now(UTC) - timedelta(minutes=1),
        ),
    )
    adapter = AtlassianJiraAdapter(
        Settings(_env_file=None, app_env="test"),
        RetryableOAuth(),  # type: ignore[arg-type]
        store,
        FakeMcpFactory(FakeMcpClient([], {})),
    )

    with pytest.raises(IntegrationUnavailable):
        await adapter.find_issue("alice", "PROJ-1")
    stored = store.get("atlassian", "alice")
    assert stored is not None
    assert stored.refresh_token == "refresh"


async def test_expired_token_refreshes_and_uses_new_token(tmp_path: Path) -> None:
    storage = JsonFileStorage(tmp_path / "storage")
    store = EncryptedTokenStore(storage, TokenCipher(TokenCipher.generate_key()))
    store.set(
        "atlassian",
        "alice",
        OAuthTokens(
            access_token="expired",
            refresh_token="refresh",
            expires_at=datetime.now(UTC) - timedelta(minutes=1),
        ),
    )
    factory = FakeMcpFactory(
        FakeMcpClient(
            [tool("get_issue", "Get a Jira issue", ISSUE_SCHEMA)],
            {"get_issue": result("get_issue", structured={"key": "PROJ-1"})},
        )
    )
    adapter = AtlassianJiraAdapter(
        Settings(_env_file=None, app_env="test"),
        RefreshingOAuth("new-atlassian"),  # type: ignore[arg-type]
        store,
        factory,
    )

    await adapter.find_issue("alice", "PROJ-1")

    stored = store.get("atlassian", "alice")
    assert stored is not None
    assert stored.access_token == "new-atlassian"
    assert factory.requests[0][1] == {"Authorization": "Bearer new-atlassian"}


LIST_TRANSITIONS_SCHEMA = {
    "type": "object",
    "properties": {"issueKey": {"type": "string"}},
    "required": ["issueKey"],
}
TRANSITION_SCHEMA = {
    "type": "object",
    "properties": {
        "issueKey": {"type": "string"},
        "transitionId": {"type": "string"},
    },
    "required": ["issueKey", "transitionId"],
}


async def test_transition_listing_and_execution_are_discovered_dynamically(
    tmp_path: Path,
) -> None:
    adapter, factory, _ = make_adapter(
        tmp_path,
        tools=[
            tool(
                "getTransitionsForJiraIssue",
                "Get available transitions for a Jira issue",
                LIST_TRANSITIONS_SCHEMA,
            ),
            tool(
                "transitionJiraIssue",
                "Transition a Jira issue",
                TRANSITION_SCHEMA,
            ),
        ],
        responses={
            "getTransitionsForJiraIssue": result(
                "getTransitionsForJiraIssue",
                structured={
                    "transitions": [
                        {"id": "31", "name": "In Review", "to": {"name": "In Review"}},
                        {"id": "41", "name": "On Hold"},
                    ]
                },
            ),
            "transitionJiraIssue": result("transitionJiraIssue", text="moved"),
        },
    )

    options = await adapter.list_transitions("alice", "proj-123")
    assert [(option.id, option.name) for option in options] == [
        ("31", "In Review"),
        ("41", "On Hold"),
    ]

    moved = await adapter.transition_issue(
        "alice",
        "PROJ-123",
        transition_id="31",
        transition_name="In Review",
    )

    assert moved.transition_id == "31"
    assert factory.client.calls[-1] == (
        "transitionJiraIssue",
        {"issueKey": "PROJ-123", "transitionId": "31"},
    )


async def test_comment_listing_remains_unsupported(tmp_path: Path) -> None:
    adapter, _, _ = make_adapter(tmp_path, tools=[], responses={})
    with pytest.raises(UnsupportedIntegrationOperation):
        await adapter.list_comments("alice", "PROJ-1")


async def test_transition_requires_a_discovered_value(tmp_path: Path) -> None:
    adapter, _, _ = make_adapter(tmp_path, tools=[], responses={})
    with pytest.raises(McpInvalidInputError):
        await adapter.transition_issue("alice", "PROJ-1")


async def test_transition_without_a_matching_tool_is_rejected(tmp_path: Path) -> None:
    adapter, _, _ = make_adapter(tmp_path, tools=[], responses={})
    with pytest.raises(McpToolSelectionError):
        await adapter.list_transitions("alice", "PROJ-1")


BOTH_TRANSITION_SCHEMA = {
    "type": "object",
    "properties": {
        "issueKey": {"type": "string"},
        "transitionId": {"type": "string"},
        "transitionName": {"type": "string"},
    },
    "required": ["issueKey"],
}


async def test_transition_prefers_name_when_tool_supports_both(tmp_path: Path) -> None:
    adapter, factory, _ = make_adapter(
        tmp_path,
        tools=[tool("transitionJiraIssue", "Transition a Jira issue", BOTH_TRANSITION_SCHEMA)],
        responses={"transitionJiraIssue": result("transitionJiraIssue", text="moved")},
    )

    moved = await adapter.transition_issue(
        "alice",
        "PROJ-123",
        transition_id="32",
        transition_name="In Review",
    )

    assert factory.client.calls[-1] == (
        "transitionJiraIssue",
        {"issueKey": "PROJ-123", "transitionName": "In Review"},
    )
    assert moved.transition_id == "32"
    assert moved.transition_name == "In Review"


DISCOVER_SCHEMA = {
    "type": "object",
    "properties": {"query": {"type": "string"}},
    "required": ["query"],
}
EXECUTE_READ_SCHEMA = {
    "type": "object",
    "properties": {
        "cloudId": {"type": "string"},
        "name": {"type": "string"},
        "inputs": {"type": "object"},
    },
    "required": ["name"],
}


def test_payload_from_result_tolerates_trailing_prose() -> None:
    payload = payload_from_result(
        result("discover", text='{"results": []}\n\nalso matched (15 more)...')
    )
    assert payload == {"results": []}


def test_edit_tool_is_not_a_transition_lister() -> None:
    with pytest.raises(McpToolSelectionError):
        select_transition_list_tool(
            [
                tool(
                    "editJiraIssue",
                    "Edit an existing Jira issue; change status with transitionJiraIssue.",
                    ISSUE_SCHEMA,
                ),
                tool("transitionJiraIssue", "Transition a Jira issue", TRANSITION_SCHEMA),
            ]
        )


async def test_transition_listing_uses_discover_execute_read_fallback(
    tmp_path: Path,
) -> None:
    adapter, factory, _ = make_adapter(
        tmp_path,
        tools=[
            tool("discover", "Discover Atlassian operations", DISCOVER_SCHEMA),
            tool("executeRead", "Run a read-only Atlassian operation", EXECUTE_READ_SCHEMA),
            tool(
                "editJiraIssue",
                "Edit an existing Jira issue; change status with transitionJiraIssue.",
                ISSUE_SCHEMA,
            ),
            tool("transitionJiraIssue", "Transition a Jira issue", TRANSITION_SCHEMA),
        ],
        responses={
            "discover": result(
                "discover",
                structured={
                    "results": [
                        {
                            "name": "listJiraIssueTransitions",
                            "description": (
                                "List the workflow transitions this issue can take right now."
                            ),
                            "product": "jira",
                            "executeTool": "executeRead",
                            "inputs": [
                                {"name": "cloudId", "required": True},
                                {"name": "issueIdOrKey", "required": True},
                                {"name": "expand", "required": False},
                            ],
                        }
                    ]
                },
            ),
            "executeRead": result(
                "executeRead",
                structured={
                    "data": {"transitions": [{"id": "31", "name": "Done", "to": {"name": "Done"}}]}
                },
            ),
        },
        settings=Settings(
            _env_file=None,
            app_env="test",
            atlassian_cloud_id="cloud-123",
        ),
    )

    options = await adapter.list_transitions("alice", "CALC-4")

    assert [(option.id, option.name) for option in options] == [("31", "Done")]
    discover_call, execute_call = factory.client.calls
    assert discover_call[0] == "discover"
    assert "transition" in discover_call[1]["query"]
    assert execute_call[0] == "executeRead"
    assert execute_call[1]["name"] == "listJiraIssueTransitions"
    assert execute_call[1]["cloudId"] == "cloud-123"
    assert execute_call[1]["inputs"]["issueIdOrKey"] == "CALC-4"
    assert execute_call[1]["inputs"]["expand"] == "transitions.fields"


class SequencedClient(FakeMcpClient):
    """Return queued results in order for repeated calls to the same tool."""

    def __init__(self, tools: list, results: list) -> None:
        super().__init__(tools, {})
        self.queued = list(results)

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.queued.pop(0)


async def test_transition_retries_object_shape_on_contract_mismatch(
    tmp_path: Path,
) -> None:
    tools = [tool("transitionJiraIssue", "Transition a Jira issue", BOTH_TRANSITION_SCHEMA)]
    contract_error = result(
        "transitionJiraIssue",
        text=(
            "MCP error -32602: Input validation error: Invalid arguments for tool "
            "transitionJiraIssue: Expected object, received string at targetStatus"
        ),
        is_error=True,
    )
    success = result("transitionJiraIssue", text="moved")
    client = SequencedClient(tools, [contract_error, success])
    adapter, factory, _ = make_adapter(tmp_path, tools=tools, responses={}, client=client)

    moved = await adapter.transition_issue(
        "alice",
        "PROJ-123",
        transition_id="32",
        transition_name="In Review",
    )

    assert factory.client.calls[0] == (
        "transitionJiraIssue",
        {"issueKey": "PROJ-123", "transitionName": "In Review"},
    )
    assert factory.client.calls[1] == (
        "transitionJiraIssue",
        {"issueKey": "PROJ-123", "targetStatus": {"name": "In Review"}},
    )
    assert moved.transition_id == "32"
    assert moved.transition_name == "In Review"


async def test_transition_does_not_retry_unrelated_errors(tmp_path: Path) -> None:
    tools = [tool("transitionJiraIssue", "Transition a Jira issue", BOTH_TRANSITION_SCHEMA)]
    denied = result("transitionJiraIssue", text="permission denied", is_error=True)
    client = SequencedClient(tools, [denied])
    adapter, factory, _ = make_adapter(tmp_path, tools=tools, responses={}, client=client)

    with pytest.raises(UpstreamError):
        await adapter.transition_issue(
            "alice",
            "PROJ-123",
            transition_id="32",
            transition_name="In Review",
        )
    assert len(factory.client.calls) == 1
