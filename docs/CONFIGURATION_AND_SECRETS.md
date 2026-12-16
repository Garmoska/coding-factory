# Configuration and Secrets — Phase 8

Phase 8 lets an agent identify missing configuration without ever receiving a
secret value. Only the Backend writes values, only inside the current Execution
Workspace, and only after an authorized user submits them.

## Data flow

```mermaid
sequenceDiagram
    participant Model as Agent model
    participant Tool as Agent Tool (Runtime)
    participant Config as Configuration Service
    participant User as Authorized user
    participant WS as Execution Workspace

    Model->>Tool: inspect_configuration(path)
    Tool-->>Model: names, types, has_value, templates (never secret values)

    Model->>Tool: request_configuration(target, template, field metadata)
    Tool->>Config: request_and_wait(...)
    Config->>Config: validate paths/format/fields; classify secret/non-secret
    Config->>Config: persist request metadata (no values)
    Config-->>User: phase awaiting_configuration + GET request metadata
    User->>Config: POST values (CSRF + ownership)
    Config->>Config: validate values; reject tracked secret target
    Config->>WS: atomic write (template copy when needed)
    Config->>WS: chmod 0600 + .git/info/exclude for secret files
    Config->>Config: register secret values with the redactor
    Config-->>Tool: applied metadata (names/status only)
    Tool-->>Model: request_id, applied parameter names (never values)
```

If no working file and no template exist, no format is invented. The tool raises
a fatal `configuration_unavailable`; the Execution becomes `Failed` with an
actionable message. `ExecutionManager` also exposes a
`configuration_failure_notifier` hook so Phase 9 can publish the Jira comment and
On Hold transition.

## Secret classification

A target file is **secret-bearing** when any rule applies:

| Rule | Example |
|---|---|
| Well-known secret file name/suffix | `.env`, `.env.local`, `credentials.json`, `auth.json`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.jks` |
| Any requested field has `secret: true` | `API_KEY` |
| An existing target/template key looks sensitive | `PASSWORD`, `API_KEY`, `CLIENT_SECRET`, `TOKEN` |

`.env.example`, `.env.sample`, and `.env.template` are explicitly safe templates
by name. The classification and its reasons are persisted with the request and
returned by the API.

## Redaction and Git exclusion

- Request records, API responses, logs, diagnostics, History events, and workflow
  reports contain parameter names, status, and classification only.
- Submitted secret values are added to the shared in-process `SecretRedactor`,
  so later tool output (for example a command that prints the config file) is
  redacted before it reaches the model.
- A secret file must be **untracked**. A secret field targeting an already
  tracked file is rejected before any write, so the value cannot appear in
  `git diff` or a commit tree.
- Secret files are added to `.git/info/exclude` and recorded with
  `excluded_from_git: true`. Phase 9 commit/push must also filter these paths.
- Secrets are written with POSIX mode `0600` (best effort on Windows) and are
  deleted with the Workspace after the 14-day retention period. Request metadata
  and History survive.
- No separate vault is introduced. OAuth credentials remain in the encrypted
  token store from Phase 2.

## Supported formats

The Backend edits only an existing working file or an existing template:

| Format | Detection | Notes |
|---|---|---|
| dotenv | `.env`, `.env.*`, `*.env` | Comments and order preserved; missing keys appended |
| properties | `*.properties` | `key=value`; comments preserved |
| JSON | `*.json` | Top-level scalar keys |
| YAML | `*.yaml`, `*.yml` | Top-level scalar keys |
| TOML | `*.toml` | Top-level scalar keys; nested table keys are rejected |

Unsupported extensions, malformed existing files, non-scalar keys, and
template/working format mismatches fail explicitly. Template discovery supports
conventional `name.example.ext`, `name.sample.ext`, and `name.template.ext`
variants, plus `.env.example`, `.env.sample`, and `.env.template`.

## Agent tools

| Tool | Roles | Effect |
|---|---|---|
| `inspect_configuration` | all MVP roles | Read names, types, presence, and templates. Secret values are never returned. |
| `request_configuration` | Developer, Tester, E2E Tester | Blocks until the user submits values; Runtime writes them. Returns names/status only. |

`request_configuration` accepts configuration files only (dotenv, properties,
JSON, YAML, TOML). An existing source, test, or executable path is rejected with
a recoverable tool error so the agent can correct itself instead of aborting the
Execution.

`ToolFatalError` outcomes (`configuration_unavailable`,
`configuration_timeout`, `configuration_secret_target_tracked`,
`git_exclusion_unavailable`, and related codes) fail the Execution rather than
inviting the model to retry with invented configuration. A request for a target
with no working file or discoverable template is still fatal by design.

## API

```text
GET  /api/executions/{execution_id}/configuration
POST /api/executions/{execution_id}/configuration/{request_id}
```

- Both routes require an authenticated session and enforce ownership server-side.
- `POST` also requires the CSRF token and an allowed origin.
- `GET` returns request metadata and field descriptors:
  `input_type` is `password` for secret fields, `number` for integers,
  `checkbox` for booleans, otherwise `text`.
- `POST` accepts `{"values": {"NAME": "value"}}` and returns only
  `request_id`, status, target/template, applied parameter names, classification,
  and `excluded_from_git`. Values are never echoed.

The React UI is Phase 10; Phase 8 supplies the backend-rendered form contract.

## Timeout and cancellation

- `CODE_FACTORY_CONFIGURATION_REQUEST_TIMEOUT_SECONDS` (default 1800) bounds the
  wait. On timeout the request becomes `expired`, the Execution fails with
  `configuration_timeout`, and the user is told to start a new Execution.
- `POST /api/executions/{id}/cancel` cancels a pending request through the
  CancellationController; the tool is released and the Execution becomes
  `Cancelled`.
- On server restart, recovery marks Running Executions `Interrupted` and expires
  stale pending requests.

## Verification

The Phase 8 canary suite (`backend/tests/test_configuration_canaries.py`) inserts
a unique secret canary and verifies it is absent from:

- every LLM message and tool schema captured by the provider double;
- agent reports and persisted agent-run envelopes;
- logs (`caplog`);
- diagnostics and History events;
- all JSON storage (including configuration request records);
- `git diff HEAD`, `git show HEAD`, `git log -p`, and `git ls-tree` of a real
  local commit;
- API responses.

The same suite also verifies template copy, existing-file updates, absent-template
failure, path traversal and symlink escape, restrictive permissions, tracked-secret
rejection, and that ordinary non-secret configuration changes are commit-eligible.
