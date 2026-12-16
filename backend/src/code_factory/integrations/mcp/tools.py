"""Schema-driven MCP tool selection and sanitized result mapping.

No tool name or Jira transition id is hardcoded as an assumption. Candidates are
scored from the names, descriptions, and JSON schemas the server advertises.
Ambiguous or missing candidates fail explicitly.
"""

from __future__ import annotations

import json
import re
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from ..errors import UpstreamError
from ..models import RepositoryInfo
from .client import McpTool, McpToolResult


class McpToolSelectionError(UpstreamError):
    code = "integration_tool_selection"


class McpInvalidInputError(UpstreamError):
    code = "integration_invalid_input"
    status_code = 422


ISSUE_KEY_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{0,254}-[1-9][0-9]{0,9}$")
ISSUE_KEY_PROPERTY = re.compile(r"(?i)^(issue_?key|issueidorkey|issue_?id_?or_?key|key|issueid)$")
COMMENT_BODY_PROPERTY = re.compile(r"(?i)^(comment_?body|body|comment|text)$")
WRITE_VERB = re.compile(
    r"(?:^|[^a-z0-9])"
    r"(create|update|delete|remove|transition|comment|add|edit|link|assign|set|move|log)"
    r"(?=[^a-z0-9]|$)"
)
# CamelCase tool names (for example ``editJiraIssue``) do not expose a word
# boundary before the verb, so a name-only write check needs substrings.
_WRITE_NAME = re.compile(r"(?i)(create|update|delete|remove|add|edit|link|assign|move)")
SEARCH_VERB = re.compile(r"(?:^|[^a-z0-9])(search|list|find|query)(?=[^a-z0-9]|$)")
MAX_COMMENT_LENGTH = 32767


def validate_issue_key(raw: str | None) -> str:
    if raw is None:
        raise McpInvalidInputError("Enter a Jira issue key, e.g. PROJ-123.")
    key = raw.strip().upper()
    if not ISSUE_KEY_PATTERN.match(key):
        raise McpInvalidInputError(
            f"'{raw.strip()}' is not a valid Jira issue key (expected e.g. PROJ-123)."
        )
    return key


def validate_comment(raw: str | None) -> str:
    if raw is None or not raw.strip():
        raise McpInvalidInputError("Enter a comment before adding it.")
    if len(raw) > MAX_COMMENT_LENGTH:
        raise McpInvalidInputError(
            f"The comment is too long (maximum {MAX_COMMENT_LENGTH} characters)."
        )
    return raw


def _properties(schema: dict[str, Any] | None) -> dict[str, Any]:
    if not schema:
        return {}
    properties = schema.get("properties")
    return properties if isinstance(properties, dict) else {}


def _required(schema: dict[str, Any] | None) -> list[str]:
    if not schema:
        return []
    required = schema.get("required")
    return [str(item) for item in required] if isinstance(required, list) else []


def _find_property(schema: dict[str, Any] | None, wanted: re.Pattern[str]) -> str | None:
    for name in _properties(schema):
        if wanted.match(str(name)):
            return str(name)
    return None


def find_issue_key_property(schema: dict[str, Any] | None) -> str | None:
    return _find_property(schema, ISSUE_KEY_PROPERTY)


def _text(tool: McpTool) -> str:
    return f"{tool.name} {tool.description or ''}".lower()


def _select(tools: list[McpTool], scorer: Any, purpose: str) -> tuple[McpTool, Any]:
    scored: list[tuple[int, McpTool, Any]] = []
    for tool in tools:
        extra = scorer(tool)
        if extra is None:
            continue
        score, payload = extra
        if score <= 0:
            continue
        scored.append((score, tool, payload))

    if not scored:
        raise McpToolSelectionError(f"No discovered tool looks like a {purpose} tool.")

    scored.sort(key=lambda item: item[0], reverse=True)
    top_score = scored[0][0]
    winners = [item for item in scored if item[0] == top_score]
    if len(winners) > 1:
        names = ", ".join(item[1].name for item in winners)
        raise McpToolSelectionError(
            f"Several discovered tools could serve as the {purpose} tool equally well: {names}. "
            "Refusing to guess."
        )
    return scored[0][1], scored[0][2]


def score_issue_tool(tool: McpTool) -> tuple[int, str] | None:
    key_property = find_issue_key_property(tool.input_schema)
    if key_property is None:
        return None
    name = tool.name.lower()
    text = _text(tool)
    score = 0
    if "issue" in text:
        score += 3
    if "jira" in text:
        score += 1
    if any(verb in name for verb in ("get", "fetch", "read", "retrieve", "view")):
        score += 2
    if WRITE_VERB.search(name):
        score -= 10
    if SEARCH_VERB.search(name):
        score -= 3
    return score, key_property


def select_issue_tool(tools: list[McpTool]) -> tuple[McpTool, str]:
    tool, key_property = _select(tools, score_issue_tool, "Jira issue retrieval")
    return tool, str(key_property)


def score_comment_tool(tool: McpTool) -> tuple[int, tuple[str, str]] | None:
    name = tool.name.lower()
    if "comment" not in name or any(
        verb in name for verb in ("get", "list", "search", "delete", "remove")
    ):
        return None
    key_property = find_issue_key_property(tool.input_schema)
    body_property = _find_property(tool.input_schema, COMMENT_BODY_PROPERTY)
    if key_property is None or body_property is None:
        return None
    score = 1
    if "add" in name:
        score += 2
    if "jira" in name:
        score += 1
    return score, (key_property, body_property)


def select_comment_tool(tools: list[McpTool]) -> tuple[McpTool, str, str]:
    tool, properties = _select(tools, score_comment_tool, "Jira comment creation")
    key_property, body_property = properties
    return tool, str(key_property), str(body_property)


def _fill_required(
    tool: McpTool,
    provided: dict[str, str],
    *,
    cloud_id: str | None = None,
) -> dict[str, Any]:
    arguments: dict[str, Any] = dict(provided)
    schema = tool.input_schema
    unfilled: list[str] = []
    for required in _required(schema):
        if required in arguments:
            continue
        property_schema = _properties(schema).get(required)
        default = property_schema.get("default") if isinstance(property_schema, dict) else None
        if default is not None:
            arguments[required] = default
        elif cloud_id and "cloud" in required.lower():
            arguments[required] = cloud_id
        else:
            unfilled.append(required)
    if unfilled:
        raise McpToolSelectionError(
            f"Tool '{tool.name}' requires arguments this integration cannot supply: "
            f"{', '.join(unfilled)}."
        )
    return arguments


def build_issue_arguments(
    tool: McpTool, key_property: str, issue_key: str, cloud_id: str | None
) -> dict[str, Any]:
    return _fill_required(tool, {key_property: issue_key}, cloud_id=cloud_id)


def build_comment_arguments(
    tool: McpTool,
    key_property: str,
    body_property: str,
    issue_key: str,
    comment: str,
    cloud_id: str | None,
) -> dict[str, Any]:
    return _fill_required(
        tool,
        {key_property: issue_key, body_property: comment},
        cloud_id=cloud_id,
    )


def tool_requires_cloud_id(tool: McpTool) -> bool:
    """Whether the tool requires an argument whose name mentions cloud."""
    return any("cloud" in name.lower() for name in _required(tool.input_schema))


def score_accessible_resources_tool(tool: McpTool) -> tuple[int, None] | None:
    name = tool.name.lower()
    if "accessible" not in name or not any(marker in name for marker in ("resource", "cloud")):
        return None
    if WRITE_VERB.search(name):
        return None
    if _required(tool.input_schema):
        return None
    score = 3
    if "get" in name:
        score += 2
    return score, None


def select_accessible_resources_tool(tools: list[McpTool]) -> McpTool:
    tool, _ = _select(tools, score_accessible_resources_tool, "Atlassian accessible resources")
    return tool


# ---- Jira transition tools --------------------------------------------------

TRANSITION_ID_PROPERTY = re.compile(
    r"(?i)^(transition_?id|transition|to_?transition_?id|target_?status_?id|status_?id)$"
)
TRANSITION_NAME_PROPERTY = re.compile(
    r"(?i)^(transition_?name|target_?status|status_?name|to_?status)$"
)
_TRANSITION_READ_VERB = re.compile(
    r"(?:^|[^a-z0-9])(get|list|search|find|available|read)(?=[^a-z0-9]|$)",
    re.IGNORECASE,
)


def find_transition_id_property(schema: dict[str, Any] | None) -> str | None:
    return _find_property(schema, TRANSITION_ID_PROPERTY)


def find_transition_name_property(schema: dict[str, Any] | None) -> str | None:
    return _find_property(schema, TRANSITION_NAME_PROPERTY)


def score_transition_list_tool(tool: McpTool) -> tuple[int, str] | None:
    """Select a tool that lists the transitions available for one issue."""
    text = _text(tool)
    if "transition" not in text:
        return None
    key_property = find_issue_key_property(tool.input_schema)
    if key_property is None:
        return None
    # An execution tool names one concrete transition; it is not a listing.
    if (
        find_transition_id_property(tool.input_schema) is not None
        or find_transition_name_property(tool.input_schema) is not None
    ):
        return None
    name = tool.name.lower()
    # A listing operation is read-only. Never treat a write/edit tool as a
    # transition lister, even if its description mentions transitions.
    if _WRITE_NAME.search(name) and not _TRANSITION_READ_VERB.search(name):
        return None
    score = 3
    if _TRANSITION_READ_VERB.search(name):
        score += 3
    if "jira" in text or "issue" in text:
        score += 1
    return score, key_property


def select_transition_list_tool(tools: list[McpTool]) -> tuple[McpTool, str]:
    tool, key_property = _select(
        tools,
        score_transition_list_tool,
        "Jira transition listing",
    )
    return tool, str(key_property)


def score_transition_execute_tool(tool: McpTool) -> tuple[int, tuple[str, str, str]] | None:
    """Select a tool that applies one discovered transition to an issue."""
    if "transition" not in _text(tool):
        return None
    key_property = find_issue_key_property(tool.input_schema)
    if key_property is None:
        return None
    transition_id = find_transition_id_property(tool.input_schema)
    transition_name = find_transition_name_property(tool.input_schema)
    if transition_id is None and transition_name is None:
        return None
    name = tool.name.lower()
    if _TRANSITION_READ_VERB.search(name) and not WRITE_VERB.search(name):
        return None
    score = 3
    # Prefer the transition name when the tool supports both. The live
    # Atlassian server's transitionId path currently rejects the value; the
    # name is the transition's own discovered name, which the tool documents.
    if transition_name is not None:
        return score + 3, (key_property, transition_name, "name")
    if transition_id is not None:
        return score + 2, (key_property, transition_id, "id")
    return None


def select_transition_execute_tool(tools: list[McpTool]) -> tuple[McpTool, str, str, str]:
    tool, properties = _select(
        tools,
        score_transition_execute_tool,
        "Jira transition execution",
    )
    key_property, transition_property, kind = properties
    return tool, str(key_property), str(transition_property), str(kind)


# ---- MCP discover/executeRead fallback ------------------------------------


@dataclass(frozen=True)
class DiscoveredOperation:
    """A transition-listing operation found through the server's discover tool."""

    name: str
    issue_key_property: str
    supports_expand: bool


def score_discover_tool(tool: McpTool) -> tuple[int, None] | None:
    name = tool.name.casefold()
    if name != "discover" and "discover" not in name:
        return None
    if "query" not in _properties(tool.input_schema):
        return None
    if WRITE_VERB.search(name):
        return None
    return 5, None


def select_discover_tool(tools: list[McpTool]) -> McpTool:
    tool, _ = _select(tools, score_discover_tool, "Atlassian operation discovery")
    return tool


def score_execute_read_tool(tool: McpTool) -> tuple[int, None] | None:
    name = tool.name.casefold()
    if name not in {"executeread", "execute_read"} and not ("execute" in name and "read" in name):
        return None
    properties = _properties(tool.input_schema)
    if "name" not in properties or "inputs" not in properties:
        return None
    if WRITE_VERB.search(name):
        return None
    return 5, None


def select_execute_read_tool(tools: list[McpTool]) -> McpTool:
    tool, _ = _select(tools, score_execute_read_tool, "Atlassian read operation runner")
    return tool


def build_discover_arguments(query: str) -> dict[str, Any]:
    return {"query": query}


def _discover_operations(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict):
        for key in ("results", "data", "items", "operations"):
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
            if isinstance(value, dict):
                found = _discover_operations(value)
                if found:
                    return found
        if "name" in payload and "inputs" in payload:
            return [payload]
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    return []


def _discovered_property(inputs: Any, pattern: re.Pattern[str]) -> str | None:
    if not isinstance(inputs, list):
        return None
    for entry in inputs:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if isinstance(name, str) and pattern.match(name):
            return name
    return None


def find_transition_list_operation(payload: Any) -> DiscoveredOperation | None:
    """Find a transition-listing operation in a discover response."""
    scored: list[tuple[int, DiscoveredOperation]] = []
    for item in _discover_operations(payload):
        name = str(item.get("name") or "")
        description = str(item.get("description") or "")
        product = str(item.get("product") or "")
        execute_tool = str(item.get("executeTool") or "")
        text = f"{name} {description}".casefold()
        if "transition" not in text:
            continue
        if "read" not in execute_tool.casefold():
            continue
        issue_key_property = _discovered_property(item.get("inputs"), ISSUE_KEY_PROPERTY)
        if issue_key_property is None:
            continue
        score = 3
        if "list" in name.casefold():
            score += 3
        if "available" in text:
            score += 1
        if product.casefold() == "jira":
            score += 1
        supports_expand = any(
            isinstance(entry, dict) and entry.get("name") == "expand"
            for entry in item.get("inputs") or []
        )
        scored.append(
            (
                score,
                DiscoveredOperation(
                    name=name,
                    issue_key_property=issue_key_property,
                    supports_expand=supports_expand,
                ),
            )
        )
    if not scored:
        return None
    scored.sort(key=lambda item: item[0], reverse=True)
    if len(scored) > 1 and scored[0][0] == scored[1][0]:
        return None
    return scored[0][1]


def build_discovered_transition_list_arguments(
    operation: DiscoveredOperation,
    issue_key: str,
    cloud_id: str | None,
) -> dict[str, Any]:
    inputs: dict[str, Any] = {operation.issue_key_property: issue_key}
    if operation.supports_expand:
        inputs["expand"] = "transitions.fields"
    arguments: dict[str, Any] = {"name": operation.name, "inputs": inputs}
    if cloud_id is not None:
        arguments["cloudId"] = cloud_id
    return arguments


def build_transition_list_arguments(
    tool: McpTool,
    key_property: str,
    issue_key: str,
    cloud_id: str | None,
) -> dict[str, Any]:
    return _fill_required(tool, {key_property: issue_key}, cloud_id=cloud_id)


def build_transition_execute_arguments(
    tool: McpTool,
    key_property: str,
    transition_property: str,
    issue_key: str,
    transition_value: str,
    cloud_id: str | None,
) -> dict[str, Any]:
    return _fill_required(
        tool,
        {key_property: issue_key, transition_property: transition_value},
        cloud_id=cloud_id,
    )


@dataclass(frozen=True)
class TransitionOption:
    """One transition the issue currently permits."""

    id: str
    name: str
    target_status: str | None = None

    @property
    def display_name(self) -> str:
        if self.target_status and self.target_status.casefold() != self.name.casefold():
            return f"{self.name} -> {self.target_status}"
        return self.name


def _looks_like_transition(raw: dict[str, Any]) -> bool:
    identifier = raw.get("id") or raw.get("transitionId") or raw.get("transition_id")
    name = raw.get("name") or raw.get("label") or raw.get("to")
    return isinstance(identifier, str) and bool(identifier) and name is not None


def _find_transition_list(value: Any, depth: int = 0) -> list[dict[str, Any]]:
    if depth > 6:
        return []
    if isinstance(value, list):
        candidates = [item for item in value if isinstance(item, dict)]
        if candidates and any(_looks_like_transition(item) for item in candidates):
            return [item for item in candidates if _looks_like_transition(item)]
        for item in value:
            found = _find_transition_list(item, depth + 1)
            if found:
                return found
        return []
    if isinstance(value, dict):
        for key in ("transitions", "items", "data", "results", "values"):
            if key in value:
                found = _find_transition_list(value[key], depth + 1)
                if found:
                    return found
        for item in value.values():
            found = _find_transition_list(item, depth + 1)
            if found:
                return found
    return []


def _transition_text(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, dict):
        for key in ("name", "value", "displayName", "status"):
            inner = value.get(key)
            if isinstance(inner, str) and inner.strip():
                return inner.strip()
    return None


def map_transition_options(payload: Any) -> list[TransitionOption]:
    """Map a discovered transition listing without assuming a fixed shape."""
    options: list[TransitionOption] = []
    for raw in _find_transition_list(payload):
        identifier = raw.get("id") or raw.get("transitionId") or raw.get("transition_id")
        name = _transition_text(raw.get("name") or raw.get("label")) or str(identifier)
        target = _transition_text(raw.get("to")) or _transition_text(
            raw.get("targetStatus") or raw.get("target_status")
        )
        if target and target.casefold() == name.casefold():
            target = None
        options.append(TransitionOption(id=str(identifier), name=name, target_status=target))
    return options


# ---- GitHub repository tools ------------------------------------------------


def _has_owner_repo(schema: dict[str, Any] | None) -> bool:
    names = {str(name).lower() for name in _properties(schema)}
    return "owner" in names and any(name in names for name in ("repo", "repository"))


def score_repository_list_tool(tool: McpTool) -> tuple[int, None] | None:
    name = tool.name.lower()
    text = _text(tool)
    if "repo" not in text:
        return None
    if WRITE_VERB.search(name):
        return None
    has_query = "query" in _properties(tool.input_schema)
    is_listing_verb = any(verb in name for verb in ("list", "search"))
    if not has_query and not is_listing_verb:
        return None
    score = 3
    if is_listing_verb:
        score += 2
    if has_query:
        score += 1
    return score, None


def select_repository_list_tool(tools: list[McpTool]) -> McpTool:
    tool, _ = _select(tools, score_repository_list_tool, "GitHub repository listing")
    return tool


def score_repository_tool(tool: McpTool) -> tuple[int, None] | None:
    name = tool.name.lower()
    text = _text(tool)
    if "repo" not in text:
        return None
    if WRITE_VERB.search(name):
        return None
    score = 3
    if any(verb in name for verb in ("get", "find", "view", "read", "fetch")):
        score += 2
    if _has_owner_repo(tool.input_schema):
        score += 2
    return score, None


def select_repository_tool(tools: list[McpTool]) -> McpTool:
    tool, _ = _select(tools, score_repository_tool, "GitHub repository metadata")
    return tool


def build_repository_arguments(tool: McpTool, *, owner: str, repo: str) -> dict[str, Any]:
    properties = _properties(tool.input_schema)
    provided: dict[str, str] = {}
    for name in properties:
        lowered = str(name).lower()
        if lowered in {"owner", "org", "organization"}:
            provided[str(name)] = owner
        elif lowered in {"repo", "repository", "name"}:
            provided[str(name)] = repo
    return _fill_required(tool, provided)


def build_repository_query_arguments(tool: McpTool, *, query: str) -> dict[str, Any]:
    properties = _properties(tool.input_schema)
    provided: dict[str, str] = {}
    for name in properties:
        lowered = str(name).lower()
        if lowered in {"query", "q", "search"}:
            provided[str(name)] = query
    return _fill_required(tool, provided)


# ---- Result mapping ---------------------------------------------------------


def payload_from_result(result: McpToolResult) -> Any:
    if result.is_error:
        raise UpstreamError(
            "The MCP tool reported an error: "
            + (result.text[:300] if result.text else "no details")
        )
    if result.structured_content is not None:
        return result.structured_content
    text = result.text.strip()
    if text.startswith("{") or text.startswith("["):
        try:
            # Some MCP tools append human-readable prose after the JSON value
            # (for example the discover tool's "also matched" list). Parse the
            # leading value and ignore the trailing text.
            value, _ = json.JSONDecoder().raw_decode(text)
            return value
        except json.JSONDecodeError:
            return None
    return None


JIRA_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "Issue Key": ("key", "issueKey", "issue_key"),
    "Summary": ("summary",),
    "Description": ("description",),
    "Status": ("status",),
    "Priority": ("priority",),
    "Issue Type": ("issuetype", "issueType", "issue_type", "type"),
    "Assignee": ("assignee",),
    "Reporter": ("reporter",),
    "Created": ("created",),
    "Updated": ("updated",),
    "Jira URL": ("url", "self", "webUrl", "web_url", "link", "href"),
}


@dataclass(frozen=True)
class IssueView:
    fields: list[tuple[str, str]] = field(default_factory=list)
    raw_text: str = ""
    structured: bool = False
    status: str | None = None


@dataclass(frozen=True)
class AtlassianResource:
    """An Atlassian Cloud site returned by the MCP server."""

    cloud_id: str
    url: str | None = None
    name: str | None = None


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
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return str(value)


def _lookup(mapping: dict[str, Any], aliases: tuple[str, ...]) -> str | None:
    lowered = {str(key).lower(): value for key, value in mapping.items()}
    for alias in aliases:
        if alias.lower() in lowered:
            return _display(lowered[alias.lower()])
    return None


def _looks_like_issue(mapping: dict[str, Any]) -> bool:
    if isinstance(mapping.get("fields"), dict):
        return True
    has_key = _lookup(mapping, ("key", "issueKey", "issue_key")) is not None
    has_summary = _lookup(mapping, ("summary", "status")) is not None
    return has_key and has_summary


def _locate_issue(root: dict[str, Any]) -> dict[str, Any]:
    queue: deque[dict[str, Any]] = deque([root])
    visited = 0
    while queue and visited < 50:
        current = queue.popleft()
        visited += 1
        if _looks_like_issue(current):
            return current
        for value in current.values():
            if isinstance(value, dict):
                queue.append(value)
    return root


def map_issue_result(result: McpToolResult) -> IssueView:
    payload = payload_from_result(result)
    if not isinstance(payload, dict):
        return IssueView(raw_text=result.text, structured=False)
    issue = _locate_issue(payload)
    fields: list[tuple[str, str]] = []
    for label, aliases in JIRA_FIELD_ALIASES.items():
        value = _lookup(issue, aliases)
        if value is None and isinstance(issue.get("fields"), dict):
            value = _lookup(issue["fields"], aliases)
        if value is not None:
            fields.append((label, value))
    status = _lookup(issue, ("status",))
    if status is None and isinstance(issue.get("fields"), dict):
        status = _lookup(issue["fields"], ("status",))
    return IssueView(
        fields=fields,
        raw_text=result.text or json.dumps(payload, ensure_ascii=False),
        structured=True,
        status=status,
    )


def _repository_from_dict(raw: dict[str, Any]) -> RepositoryInfo | None:
    owner = raw.get("owner")
    if isinstance(owner, dict):
        owner = owner.get("login") or owner.get("name")
    if not isinstance(owner, str) or not owner:
        full_name = raw.get("full_name") or raw.get("fullName")
        if isinstance(full_name, str) and "/" in full_name:
            owner, _, name = full_name.partition("/")
            return RepositoryInfo(
                owner=owner,
                name=name,
                default_branch=raw.get("default_branch") or raw.get("defaultBranch"),
                private=raw.get("private") if isinstance(raw.get("private"), bool) else None,
                url=raw.get("html_url") or raw.get("url"),
            )
        return None
    name = raw.get("name") or raw.get("repo") or raw.get("repository")
    if not isinstance(name, str) or not name:
        return None
    return RepositoryInfo(
        owner=owner,
        name=name,
        default_branch=raw.get("default_branch") or raw.get("defaultBranch"),
        private=raw.get("private") if isinstance(raw.get("private"), bool) else None,
        url=raw.get("html_url") or raw.get("url"),
    )


def _iter_repository_dicts(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in ("items", "repositories", "repos", "data", "results"):
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
        if "repository" in payload and isinstance(payload["repository"], dict):
            return [payload["repository"]]
    return []


def map_repository_list(payload: Any) -> list[RepositoryInfo]:
    repositories: list[RepositoryInfo] = []
    for raw in _iter_repository_dicts(payload):
        repository = _repository_from_dict(raw)
        if repository is not None:
            repositories.append(repository)
    return repositories


def map_repository(payload: Any) -> RepositoryInfo:
    if isinstance(payload, dict):
        repository = _repository_from_dict(payload)
        if repository is not None:
            return repository
        for nested_key in ("repository", "repo", "data", "result"):
            nested = payload.get(nested_key)
            if isinstance(nested, dict):
                repository = _repository_from_dict(nested)
                if repository is not None:
                    return repository
    repositories = map_repository_list(payload)
    if len(repositories) == 1:
        return repositories[0]
    raise UpstreamError("The GitHub MCP tool did not return repository metadata.")


def _find_resources_list(value: Any, depth: int = 0) -> list[dict[str, Any]]:
    if depth > 6:
        return []
    if isinstance(value, list):
        if any(
            isinstance(item, dict) and any(key in item for key in ("cloudId", "cloud_id", "id"))
            for item in value
        ):
            return [item for item in value if isinstance(item, dict)]
        for item in value:
            found = _find_resources_list(item, depth + 1)
            if found:
                return found
        return []
    if isinstance(value, dict):
        for key in ("resources", "items", "data", "results"):
            if key in value:
                found = _find_resources_list(value[key], depth + 1)
                if found:
                    return found
        for item in value.values():
            found = _find_resources_list(item, depth + 1)
            if found:
                return found
    return []


def map_accessible_resources(payload: Any) -> list[AtlassianResource]:
    resources: list[AtlassianResource] = []
    for raw in _find_resources_list(payload):
        cloud_id = raw.get("cloudId") or raw.get("cloud_id") or raw.get("id")
        if not isinstance(cloud_id, str) or not cloud_id:
            continue
        url = raw.get("url") or raw.get("siteUrl") or raw.get("site_url")
        name = raw.get("name") or raw.get("displayName")
        resources.append(
            AtlassianResource(
                cloud_id=cloud_id,
                url=url if isinstance(url, str) else None,
                name=name if isinstance(name, str) else None,
            )
        )
    return resources


def tool_names(tools: list[McpTool]) -> list[str]:
    return [tool.name for tool in tools]
