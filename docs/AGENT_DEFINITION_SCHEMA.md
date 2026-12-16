# Agent Definition Schema — v1

Code Factory loads agent definitions **only** from native Claude Code files:
`.claude/agents/*.md` with YAML frontmatter. There is no alternative agent
platform, command framework, `.github/agents` loader, or prompt marketplace.

Schema version **1** is implemented by `code_factory.agents.definition` and
validated by `AgentRegistry` in Phase 4. The schema was defined after reviewing
the supplied agent library at `C:\temp\demos\agents` (17 `.claude/agents/*.md`
files, each with `name` and `description` frontmatter and a body pointing to
CRTKU role cards). Production role definitions are authored in **Phase 7**;
Phase 4 ships the loader, validation, and schema only.

## File format

```markdown
---
name: DEVELOPER_AGENT
description: Implements the approved task and reports results.
tools: read_file, search_text, write_file, run_command
model: inherit
schema_version: 1
---

Instructions for the agent. This body becomes the agent's system prompt.
```

## Fields

| Field | Required | Type | Rules |
|---|---|---|---|
| `name` | Yes | string | Agent ID. Begins with a letter; letters, digits, `.`, `_`, `-`; max 64. Unique case-insensitively. |
| `description` | Yes | string | Non-empty, max 2000 characters. |
| body | Yes | Markdown | Non-empty instructions after the closing `---`. |
| `tools` | No | list or string | Explicit Code Factory Tool Registry names. A comma/whitespace-separated string or a YAML list. Omitted means **no tools** (deny-all), not "all tools". |
| `model` | No | string | Omitted or `inherit` uses the one configured model. Any other value must exactly equal the configured model; MVP uses one model for all agents. |
| `schema_version` | No | integer | Omission means 1. Any value other than 1 is rejected. |

Unknown frontmatter keys are tolerated so native Claude Code files are not
rejected for fields Code Factory does not use. They are not interpreted.

`tools` entries must use Code Factory's lowercase coarse tool names
(`read_file`, `list_files`, `search_text`, `write_file`, `run_command`).
Native Claude Code tool names such as `Read`/`Grep` are not Code Factory tools;
Phase 7 adapts role definitions to the registry names.

## Validation and failure behavior

The registry validates:

- malformed/missing frontmatter or body;
- missing or invalid `name` / `description`;
- unsupported `schema_version`;
- duplicate IDs (case-insensitive);
- unknown or unavailable tools;
- probe-only tools and System Operation names;
- invalid `model` settings.

Invalid definitions are logged, excluded, and reported in
`AgentRegistry.errors`. They never prevent the server from starting. A missing
`.claude/agents` directory yields an empty registry and a diagnostic; Phase 7
adds the approved role definitions.

## Versioning

`AGENT_SCHEMA_VERSION = 1` is the only accepted version. A future incompatible
change increments the constant and documents the migration. Definitions may
omit `schema_version` for native compatibility; an explicit unsupported version
is rejected rather than guessed.
