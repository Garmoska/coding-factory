# Tool Permission Matrix — Phase 4

The LLM never executes an operation. It may request an **Agent Tool**; Runtime
validates the agent allowlist, JSON Schema arguments, execution context, and
timeout before invoking it. **System Operations** are Runtime-only and have no
agent-visible schema.

## Agent Tools

| Tool | Effect | Constraints |
|---|---|---|
| `list_files` | List repository files | Workspace-confined; excludes `.git`, build/VCS caches, and secret-bearing files. |
| `read_file` | Read UTF-8 text | Workspace-confined; `.git` and secret files denied; size-capped; truncated output. |
| `search_text` | Literal substring search | Workspace-confined; skips binary/large files; result-capped. |
| `write_file` | Create/replace UTF-8 file | Workspace-confined; `.git` and secret files denied; size-capped; atomic replace. |
| `delete_file` | Delete one file | Workspace-confined; `.git` and secret files denied; Tester/E2E Tester may delete only conventional test files. |
| `run_command` | Run an approved argv prefix | No shell; empty allowlist by default; cwd is the Workspace; minimal environment with no application secrets; timeout, output cap, cancellation. |
| `inspect_configuration` | Inspect a config file/template | Workspace-confined; secret files are allowed for metadata only; values of secret keys/files are never returned. |
| `request_configuration` | Request user-supplied values | Developer/Tester/E2E only; blocks until an authorized user submits; Backend writes values; result contains parameter names/status only. |
| `cf_probe_echo`, `cf_probe_note` | Capability probe only | No repository or external effect; rejected in every agent allowlist. |

Per-agent allowlists come from the agent definition's `tools` field. Omitted
`tools` means **no tools**. Runtime passes only the allowlisted schemas to the
model.

## System Operations (Runtime-only, inaccessible to agents)

| Operation | Owner |
|---|---|
| `worker.lifecycle` | Worker/Execution service |
| `workspace.create`, `workspace.delete` | Workspace Manager |
| `secrets.write` | Configuration/secret handling |
| `git.commit`, `git.push` | Runtime/Publication service |
| `jira.publish`, `jira.transition` | Runtime/Jira publication |
| `persistence.privileged` | Execution History/privileged storage |

Aliases such as `commit`, `push`, `create_pr`, `merge`, and `transition_jira`
are also blocked from registration and allowlists. No Tool Registry entry
performs a System Operation.

## Enforcement

1. Execution context: non-empty Execution ID/owner/agent, existing Workspace
   under the configured workspace root, and cancellation state.
2. Per-agent allowlist and rejection of probe-only/System Operation names.
3. JSON Schema validation (`jsonschema`, Draft 2020-12) before invocation.
4. Timeout and bounded result; command tool uses no shell and an explicit
   executable-prefix allowlist.
5. Result redaction for configured secrets, authorization values, and
   secret-like assignments; audit logs record agent, execution, tool, outcome,
   and duration — never arguments.
6. The Runtime, not the model, invokes the tool and feeds the result back.
7. `request_configuration` is a blocking Runtime-owned request, not a write by
   the model. Missing templates, timeouts, unsafe secret targets, and unsupported
   formats raise a fatal tool outcome that fails the Execution instead of
   returning an invitation to invent configuration.

Phase 7 defines the concrete per-role allowlists for Analyst, Codebase Analyst,
Developer, Tester, Reviewer, and E2E Tester; Developer, Tester, and E2E Tester
may also delete files they created with `delete_file` (test-only for the two
test roles) so no scratch or placeholder files remain in the tree. Phase 8 adds
`inspect_configuration` to every role and `request_configuration` to Developer,
Tester, and E2E Tester. The Phase 4 matrix defines the available coarse tools and
the non-negotiable boundary.
