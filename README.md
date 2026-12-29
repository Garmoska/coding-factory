# Code Factory 🌿

**Turn a Jira ticket into a reviewed change in your GitHub repository.** Code
Factory gives a team of focused AI agents a fresh copy of the codebase, helps
them plan and implement the requested work, and keeps the result connected to
the original Jira issue.

The interface lets you choose a Jira issue and a GitHub repository, follow the
work as it progresses, and review the final outcome. The goal is a clear path
from “this needs doing” to a tested change on a task branch—with the work and
its outcome visible along the way.

## How it works

![Ticket execution flow: from Jira launch through planning, agent work, review, Git publication, and Jira update](docs/infographics/ticket-execution-preview.png)

The Planner chooses the roles and order that fit the ticket. Agents work in
sequence and pass named results to the next step. If a review or mandatory test
finds a problem, the Runtime routes the work back for a bounded fix-and-recheck
cycle. Once the required checks pass, the Runtime handles Git and Jira
publication; agents do not publish changes themselves.

### The short version

![Code Factory at a glance: choose a ticket, prepare a workspace, plan and build with agents, test and review, then publish. Findings loop back to development for a fix and retest.](docs/infographics/ticket-flow-at-a-glance.svg)

## The agent team

| Agent | What it does |
|---|---|
| `PLANNER_AGENT` | Creates and revises the validated plan for the ticket. |
| `CODEBASE_ANALYST_AGENT` | Maps the relevant parts of the repository and reports useful context. |
| `ANALYST_AGENT` | Turns the ticket into clear requirements, acceptance criteria, and risks. |
| `DEVELOPER_AGENT` | Implements the planned code changes and addresses review findings. |
| `TESTER_AGENT` | Runs or inspects the planned checks and reports whether they pass. |
| `E2E_TESTER_AGENT` | Checks end-to-end scenarios when the plan calls for them. |
| `REVIEWER_AGENT` | Reviews the result and returns a verdict with any blocking findings. |

Not every ticket needs every role. The Planner selects from the available agents
and defines their order, handoffs, expected outputs, and quality gates. The
Reviewer is read-only. Only the Developer can change application code; testers
have a narrower test-file writing role.

## What you get

- **Ticket-based work:** launch from a Jira issue and a selected GitHub repository.
- **A fresh workspace:** each execution gets an isolated clone and task branch.
- **A plan before implementation:** the Planner builds a structured plan, and
  the Runtime checks it before the team starts.
- **Visible progress:** follow execution status, agent stages, reports, findings,
  and history in the web interface.
- **Review and repair:** findings can go through a limited Developer → Tester →
  Reviewer cycle before the execution completes or reports a failure.
- **Runtime-owned publication:** after required gates pass, the Runtime creates
  one commit and pushes it to the task branch. It then posts a summary to Jira
  and attempts a suitable workflow transition.
- **Separate Git and Jira outcomes:** if the push succeeds but Jira publication
  has a problem, the Git result remains intact and Jira can be retried on its own.
- **Configuration requests:** when a task needs project configuration, an agent
  can pause and request values through the interface. Secret values are not
  included in agent reports or shown again after submission.

## A few useful boundaries

- Executions run one at a time; there is no queue. A second launch is rejected
  while the Worker is busy.
- Work is performed on a task branch. Code Factory does not open pull requests,
  merge branches, or rebase them.
- A finished execution is not resumed after a server restart. History remains
  available, and a new attempt starts as a new execution.
- The current open-source identity option is local sign-in; enterprise SSO is
  not implemented.

## Technology

The application has a **Python 3.13+ / FastAPI backend** and a **React,
TypeScript, and Vite frontend**. The backend connects to Jira through Atlassian
Remote MCP, GitHub through OAuth and its API, and one configurable
OpenAI-compatible LLM endpoint. DeepSeek is the development default.

Agent planning, tool access, workflow state, validation, and review cycles are
managed by Code Factory's own Runtime and workflow services. **LangChain and
LangGraph are not currently used or declared as project dependencies.**

## Run locally

### Prerequisites

- Python 3.13 or newer and [uv](https://docs.astral.sh/uv/)
- Node.js and npm
- Git

### Start the backend

```powershell
cd backend
uv sync
Copy-Item .env.example .env
uv run uvicorn --factory code_factory.main:create_app --reload --reload-dir src --port 8000
```

Configure the required values in `backend/.env`, including the session secret,
token-encryption key, LLM endpoint, and the Jira/GitHub OAuth settings you plan
to use. See [`backend/.env.example`](backend/.env.example) and the
[operations runbook](docs/OPERATIONS_RUNBOOK.md) for setup details. Keep `.env`
and real credentials private.

### Start the frontend

In a second terminal:

```powershell
cd frontend
npm install
npm run dev
```

Open [http://localhost:5173](http://localhost:5173). The frontend development
server proxies API requests to the backend on port 8000.

## MCP interface

Code Factory also exposes its launch workflow as an MCP server: a local STDIO
entry point (`python -m code_factory.mcp_server.stdio`) and a remote OAuth 2.1
protected Streamable HTTP endpoint (`/mcp`). The single tool
`create_from_ticket(ticket, repository)` resolves the authenticated user's own
Jira and GitHub connections internally and returns a structured Execution
result. See [`docs/mcp/README.md`](docs/mcp/README.md) for setup, authentication,
deployment, and security documentation.

## Project map

```text
backend/     FastAPI application, integrations, agent workflow, and Runtime
frontend/    Web interface for sign-in, launch, monitoring, and history
.claude/agents/  Agent role definitions used by the registry
docs/        Workflow, operations, architecture, and limitations
ai-specs/    Architecture and implementation specifications
```

For more on how the workflow and individual roles operate, see
[`docs/AGENT_WORKFLOW.md`](docs/AGENT_WORKFLOW.md). For setup and operational
guidance, see [`docs/OPERATIONS_RUNBOOK.md`](docs/OPERATIONS_RUNBOOK.md) and
[`docs/KNOWN_LIMITATIONS.md`](docs/KNOWN_LIMITATIONS.md).

