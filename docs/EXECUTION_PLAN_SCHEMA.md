# Execution Plan Schema — v1

Every Ticket Execution must have a validated, machine-readable Execution Plan
before agent work begins. The Planner (`PLANNER_AGENT`) authors the plan; Runtime
validates and persists it. The schema is version **1**.

Implementation: `backend/src/code_factory/planner/schema.py`.

## Plan content

```json
{
  "schema_version": 1,
  "task": {
    "jira_issue_key": "ABC-123",
    "jira_issue_summary": "Fix login",
    "repository": "org/repo",
    "task_branch": "feature/ABC-123-fix-login"
  },
  "agents": [
    {
      "agent_id": "ANALYST_AGENT",
      "order": 1,
      "depends_on": [],
      "tools": ["read_file", "search_text"],
      "inputs": [
        {"name": "profile", "source": "runtime:code_factory_profile"}
      ],
      "outputs": [
        {"name": "specification", "kind": "markdown"}
      ],
      "allowed_handoffs": ["DEVELOPER_AGENT"],
      "quality_gates": [
        {
          "id": "spec_complete",
          "description": "Acceptance criteria are explicit.",
          "blocking": true
        }
      ],
      "retry_policy": {
        "max_attempts": 5,
        "delays_seconds": [2, 4, 8, 16]
      }
    },
    {
      "agent_id": "DEVELOPER_AGENT",
      "order": 2,
      "depends_on": ["ANALYST_AGENT"],
      "tools": ["read_file", "write_file", "search_text"],
      "inputs": [
        {"name": "spec", "source": "agent:ANALYST_AGENT:specification"}
      ],
      "outputs": [
        {"name": "implementation", "kind": "markdown"},
        {
          "name": "result",
          "kind": "json",
          "schema": {
            "type": "object",
            "properties": {"ok": {"type": "boolean"}},
            "required": ["ok"]
          }
        }
      ],
      "allowed_handoffs": ["TESTER_AGENT"],
      "quality_gates": [
        {
          "id": "tests_pass",
          "description": "Local tests pass.",
          "blocking": true
        }
      ],
      "retry_policy": {
        "max_attempts": 5,
        "delays_seconds": [2, 4, 8, 16]
      }
    }
  ],
  "stop_conditions": ["requirements_contradictory"],
  "notes": "Minimal plan."
}
```

## Fields

| Field | Required | Rules |
|---|---|---|
| `schema_version` | Yes | Must be `1`. |
| `task` | Yes | Must copy the execution's Jira key, summary (string or null), repository (`owner/name`), and task branch exactly. |
| `agents` | Yes | At least one agent. Listed in ascending `order`. |
| `agents[].agent_id` | Yes | Case-insensitive Agent Registry ID; the Planner itself is not selectable. Canonicalized on validation. |
| `agents[].order` | Yes | Unique positive integer; dependencies must have a lower order. |
| `agents[].depends_on` | No | Planned agents only; no self/cycles; each dependency has a lower order. |
| `agents[].tools` | No | Must be a subset of the agent definition's allowlist. Omitted means the full definition allowlist is used. |
| `agents[].inputs` | No | `runtime:<artifact>` or `agent:<id>:<output>`. Agent producers must be earlier and declare the named output. Runtime artifacts: `code_factory_profile`, `jira_issue`, `repository`, `execution_context`. |
| `agents[].outputs` | Yes | At least one uniquely named output. `kind` is `markdown` or `json`. JSON outputs require a valid Draft 2020-12 `schema`; Markdown outputs must not declare one. |
| `agents[].allowed_handoffs` | No | Planned agents only; no self. Backward handoffs are permitted so later roles can return work for correction. |
| `agents[].quality_gates` | No | Unique IDs, non-empty descriptions, boolean `blocking`. The plan must contain at least one blocking gate overall. |
| `agents[].retry_policy` | No | `max_attempts` 1–5 and the corresponding `2/4/8/16` delay prefix. Omitted means 5 attempts with `[2,4,8,16]`. |
| `stop_conditions` | Yes | At least one non-empty, unique task-specific stop condition. System stop conditions remain Runtime-owned. |
| `notes` | No | Up to 2000 characters; assumptions, gaps, or risks. |

Extra properties are rejected. A plan larger than 200,000 JSON characters is
rejected as a safety bound.

## Validation order

1. **Structural:** Draft 2020-12 schema (types, required fields, no extras).
2. **Task identity:** exact match with the execution context, preventing the
   Planner from changing requirements.
3. **Agents/tools:** registry existence, Planner exclusion, duplicates, order.
4. **Dependencies:** known agents, no self/cycles, lower order.
5. **Handoffs:** known agents, no self.
6. **Inputs:** runtime artifacts, earlier producer, existing output.
7. **Outputs:** uniqueness, JSON schema validity, Markdown/schema consistency.
8. **Quality gates:** duplicates, blanks, at least one blocking gate.
9. **Stop conditions:** non-empty and unique.
10. **Retry policies:** standard bounded prefix.
11. **Normalization:** canonical agent IDs, effective tools, default retry
    policies, consistent reference spellings.

Invalid plans are returned to the Planner with structured
`{code, path, message}` issues.

## Planning retry behavior

- Maximum 5 attempts total.
- Delays before attempts 2–5: 2, 4, 8, 16 seconds.
- Retries cover malformed JSON, schema/semantic validation failures, tool-call
  responses, and transient LLM errors.
- Authentication/configuration failures and cancellation are not retried.
- After the fifth invalid plan, the Execution becomes `Failed` with
  `plan_invalid`; the Worker is released and the Workspace is preserved. Jira
  reporting is Phase 9 work.
- A missing Planner definition (`planner_not_registered`) or no executable
  agents (`no_plan_agents`) fails before any LLM call.

## Plan record and revision

The validated plan content is wrapped in a `PlanRecord`:

- `plan_id`, `execution_id`, `owner_key`
- `revision` (1 initially)
- `plan`, `status` (`valid`)
- timestamps, `change_note`, `attempts`, `model`, `usage`
- `generated_by` (`PLANNER_AGENT`)

Only the current plan is stored, at
`storage/plans/<owner_hash>/<execution_id>.json`; there is no plan-version
history. A revision replaces the plan content, keeps the same `plan_id`,
increments `revision`, and records the change note.

An agent in the current plan may request a revision through Runtime with a
reason. The requester cannot edit the plan; the Planner alone produces the
revised plan, and Runtime validates it before replacing the current plan. An
invalid revision leaves the current plan in force.

## Phase 6 registry caveat

Phase 6 adds only `PLANNER_AGENT` to `.claude/agents/`. Until Phase 7 adds the
engineering roles, a real launch fails fast with `no_plan_agents` after INIT.
Tests use temporary fixture agents to exercise valid planning. The plan endpoint
is `GET /api/executions/{id}/plan`.
