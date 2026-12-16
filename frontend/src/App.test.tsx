import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type {
  ExecutionRecord,
  ExecutionStatusValue,
  HealthResponse,
  InitRecord,
  LlmReadinessResponse,
  PlanRecord,
  PublicationResponse,
  ReadinessResponse,
  SessionResponse,
  WorkflowRecord,
  WorkerStatus,
} from './api/client'
import App from './App'
import { installStubFetch } from './test/stubFetch'
import type { StubHandler } from './test/stubFetch'

const SESSION: SessionResponse = {
  authenticated: true,
  user: { user_key: 'local-user', display_name: null, provider: 'local' },
  expires_at: '2026-12-09T00:00:00+00:00',
  csrf_token: 'csrf-token',
}

const HEALTH: HealthResponse = {
  status: 'ok',
  service: 'code-factory-backend',
  environment: 'test',
  version: '0.1.0',
}

const LLM: LlmReadinessResponse = {
  status: 'ok',
  available: true,
  reason: null,
  checks: {},
  model: 'deepseek-chat',
  checked_at: '2026-01-01T00:00:00+00:00',
}

const READY_ENABLED: ReadinessResponse = {
  status: 'ready',
  checks: { storage: { status: 'ok' } },
  identity: { mode: 'local', status: 'ok' },
  integrations: {
    atlassian: { status: 'configured' },
    github: { status: 'configured' },
    llm: { status: 'ok', reason: null, checked_at: '2026-01-01T00:00:00+00:00' },
  },
  execution_launch: { status: 'enabled', reason: null },
}

const READY_DISABLED: ReadinessResponse = {
  ...READY_ENABLED,
  integrations: {
    ...READY_ENABLED.integrations,
    llm: {
      status: 'unavailable',
      reason: 'Endpoint unreachable.',
      checked_at: '2026-01-01T00:00:00+00:00',
    },
  },
  execution_launch: {
    status: 'disabled',
    reason: 'The LLM endpoint is not available; new Executions are disabled.',
  },
}

function makeExecution(overrides: Partial<ExecutionRecord> = {}): ExecutionRecord {
  return {
    execution_id: 'exec-1',
    owner: { user_key: 'local-user', provider: 'local' },
    jira_issue_key: 'ABC-1',
    repository: { owner: 'org', name: 'repo', clone_url: 'https://github.com/org/repo.git' },
    source_branch: 'feature/ABC-1',
    base_commit_sha: 'a'.repeat(40),
    status: 'Running',
    phase: 'agent_workflow',
    created_at: '2026-01-01T10:00:00+00:00',
    started_at: '2026-01-01T10:00:01+00:00',
    finished_at: null,
    last_used_at: '2026-01-01T10:00:02+00:00',
    workspace_path: '/workspaces/exec-1',
    default_branch: 'main',
    task_branch: 'feature/ABC-1',
    base_branch: 'main',
    branch_created: false,
    init_id: 'init-1',
    init_status: 'completed',
    jira_issue_summary: 'Add the feature',
    plan_id: 'plan-1',
    plan_revision: 1,
    plan_status: 'valid',
    git_publication: null,
    jira_publication: null,
    error: null,
    diagnostics: [],
    ...overrides,
  }
}

function baseRoutes(
  overrides: Record<string, StubHandler> = {},
  options: { session?: boolean; readiness?: ReadinessResponse } = {},
): Record<string, StubHandler> {
  const routes: Record<string, StubHandler> = {
    'GET /api/readiness': () => ({ body: options.readiness ?? READY_ENABLED }),
    'GET /api/health': () => ({ body: HEALTH }),
    'GET /api/integrations/llm/readiness': () => ({ body: LLM }),
    'GET /api/worker': () => ({ body: { status: 'idle' } }),
    'GET /api/executions': () => ({ body: { executions: [] } }),
    'GET /api/integrations/atlassian/status': () => ({
      body: { provider: 'atlassian', status: 'not_connected' },
    }),
    'GET /api/integrations/github/status': () => ({
      body: { provider: 'github', status: 'connected' },
    }),
    'POST /api/auth/logout': () => ({ body: { authenticated: false } }),
    ...overrides,
  }
  if (options.session === false) {
    routes['GET /api/auth/session'] = () => ({
      status: 401,
      body: {
        error: {
          code: 'authentication_required',
          message: 'Authentication required.',
          details: null,
        },
      },
    })
  } else {
    routes['GET /api/auth/session'] = () => ({ body: SESSION })
  }
  return routes
}

function notFound(code: string): StubHandler {
  return () => ({ status: 404, body: { error: { code, message: 'Not found.', details: null } } })
}

function monitorRoutes(
  execution: ExecutionRecord,
  options: {
    publication?: PublicationResponse
    plan?: PlanRecord | null
    workflow?: WorkflowRecord | null
    init?: InitRecord | null
  } = {},
): Record<string, StubHandler> {
  const id = execution.execution_id
  return {
    [`GET /api/executions/${id}`]: () => ({ body: execution }),
    [`GET /api/executions/${id}/publication`]: () => ({
      body: options.publication ?? { execution_id: id, git: null, jira: null },
    }),
    [`GET /api/executions/${id}/configuration`]: () => ({
      body: {
        execution_id: id,
        status: execution.status,
        phase: execution.phase,
        requests: [],
      },
    }),
    [`GET /api/executions/${id}/history`]: () => ({
      body: { execution, events: [] },
    }),
    [`GET /api/executions/${id}/plan`]:
      options.plan === null ? notFound('plan_not_found') : () => ({ body: options.plan ?? null }),
    [`GET /api/executions/${id}/workflow`]:
      options.workflow === null
        ? notFound('workflow_not_found')
        : () => ({ body: options.workflow ?? null }),
    [`GET /api/executions/${id}/init`]:
      options.init === null ? notFound('init_not_found') : () => ({ body: options.init ?? null }),
  }
}

beforeEach(() => {
  window.localStorage.clear()
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('Code Factory UI', () => {
  it('shows local sign-in and establishes a session', async () => {
    const user = userEvent.setup()
    installStubFetch(
      baseRoutes(
        { 'POST /api/auth/local-login': () => ({ body: SESSION }) },
        { session: false },
      ),
    )

    render(<App pollIntervalMs={60_000} />)

    const signIn = await screen.findByRole('button', { name: 'Sign in as local user' })
    await user.click(signIn)

    expect(await screen.findByText('local-user')).toBeInTheDocument()
    expect(screen.getAllByText(/Signed in as/).length).toBeGreaterThan(0)
    expect(screen.queryByText(/Phase 10/)).not.toBeInTheDocument()
  })

  it('disables launches when the LLM is unavailable while history and settings stay usable', async () => {
    const user = userEvent.setup()
    installStubFetch(baseRoutes({}, { readiness: READY_DISABLED }))

    render(<App pollIntervalMs={60_000} />)

    expect(await screen.findByText(/New Executions are disabled/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Launch execution' })).toBeDisabled()

    await user.click(screen.getByRole('tab', { name: 'History' }))
    expect(screen.getByText('No executions yet.')).toBeInTheDocument()

    await user.click(screen.getByRole('tab', { name: 'Settings' }))
    expect(await screen.findByRole('heading', { name: /LLM readiness/i })).toBeInTheDocument()
  })

  it('leaves the loading state when the bootstrap requests fail', async () => {
    const routes = baseRoutes({
      'GET /api/readiness': () => {
        throw new Error('offline')
      },
    })
    // baseRoutes always installs a session route; replace it after the fact.
    routes['GET /api/auth/session'] = () => {
      throw new Error('offline')
    }
    installStubFetch(routes)

    render(<App pollIntervalMs={60_000} />)

    expect(
      await screen.findByRole('heading', { name: 'Sign in to Code Factory' }),
    ).toBeInTheDocument()
    expect(screen.queryByText('Checking your session…')).not.toBeInTheDocument()
    expect(
      (await screen.findAllByText(/Cannot reach the Code Factory backend/)).length,
    ).toBeGreaterThan(0)
  })

  it('rechecks integrations from Settings and offers reconnect after a failed check', async () => {
    const user = userEvent.setup()
    let atlassianStatus = 'reauth_required'
    const calls = installStubFetch(
      baseRoutes({
        'GET /api/integrations/atlassian/status': () => ({
          body: { provider: 'atlassian', status: atlassianStatus },
        }),
        'POST /api/integrations/llm/readiness/refresh': () => ({
          body: { ...LLM, checked_at: '2026-01-02T00:00:00+00:00' },
        }),
      }),
    )

    render(<App pollIntervalMs={60_000} />)
    await user.click(await screen.findByRole('tab', { name: 'Settings' }))

    expect(
      await screen.findByRole('button', { name: 'Reconnect Atlassian' }),
    ).toBeInTheDocument()

    atlassianStatus = 'connected'
    const atlassianRow = screen
      .getByRole('heading', { name: 'Atlassian' })
      .closest('.integration-row') as HTMLElement
    await user.click(within(atlassianRow).getByRole('button', { name: 'Refresh' }))

    await waitFor(() => {
      const row = screen
        .getByRole('heading', { name: 'Atlassian' })
        .closest('.integration-row') as HTMLElement
      expect(within(row).getByRole('button', { name: 'Disconnect' })).toBeInTheDocument()
    })
    expect(
      calls.some(
        (call) =>
          call.method === 'GET' && call.path === '/api/integrations/atlassian/status',
      ),
    ).toBe(true)

    const llmCard = screen
      .getByRole('heading', { name: /LLM readiness/i })
      .closest('section') as HTMLElement
    await user.click(within(llmCard).getByRole('button', { name: 'Refresh' }))

    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === 'POST' && call.path === '/api/integrations/llm/readiness/refresh',
        ),
      ).toBe(true),
    )
    const llmCall = calls.find(
      (call) =>
        call.method === 'POST' && call.path === '/api/integrations/llm/readiness/refresh',
    )
    expect(llmCall?.headers['x-csrf-token']).toBe('csrf-token')
  })

  it('shows the busy Worker issue and phase and disables launch with no queue', async () => {
    const execution = makeExecution({ execution_id: 'exec-busy' })
    const worker: WorkerStatus = {
      status: 'busy',
      execution: {
        execution_id: 'exec-busy',
        jira_issue_key: 'ABC-9',
        phase: 'agent_workflow',
        started_at: '2026-01-01T10:00:00+00:00',
      },
    }

    installStubFetch({
      ...baseRoutes({
        'GET /api/worker': () => ({ body: worker }),
        'GET /api/executions': () => ({ body: { executions: [execution] } }),
      }),
      ...monitorRoutes(execution),
    })

    render(<App pollIntervalMs={60_000} />)

    expect((await screen.findAllByText(/Worker is busy with ABC-9/)).length).toBeGreaterThan(0)
    expect(screen.getByRole('button', { name: 'Launch execution' })).toBeDisabled()
    expect(await screen.findByText('Execution: Running')).toBeInTheDocument()
    expect(screen.getByText('Phase: Agent workflow')).toBeInTheDocument()
  })

  it('submits the launch payload with a CSRF token and opens the monitor', async () => {
    const user = userEvent.setup()
    const execution = makeExecution({ execution_id: 'exec-new' })
    const calls = installStubFetch({
      ...baseRoutes({
        'POST /api/executions': () => ({ status: 201, body: execution }),
      }),
      ...monitorRoutes(execution),
    })

    render(<App pollIntervalMs={60_000} />)

    await user.type(await screen.findByLabelText('Jira issue key'), 'ABC-1')
    await user.type(screen.getByLabelText('Repository owner'), 'org')
    await user.type(screen.getByLabelText('Repository name'), 'repo')
    await user.click(screen.getByRole('button', { name: 'Launch execution' }))

    expect(await screen.findByText('Execution: Running')).toBeInTheDocument()
    const launchCall = calls.find(
      (call) => call.method === 'POST' && call.path === '/api/executions',
    )
    expect(launchCall?.headers['x-csrf-token']).toBe('csrf-token')
    expect(launchCall?.body).toMatchObject({
      jira_issue_key: 'ABC-1',
      repository: { owner: 'org', name: 'repo' },
    })
  })

  it('separates Execution state, phase, INIT, Git, and Jira, and cancels only while Running', async () => {
    const user = userEvent.setup()
    let status: ExecutionStatusValue = 'Running'
    const snapshot = (): ExecutionRecord =>
      makeExecution({
        execution_id: 'exec-monitor',
        status,
        phase: status === 'Running' ? 'publishing_jira' : 'completed',
        finished_at: status === 'Cancelled' ? '2026-01-01T10:05:00+00:00' : null,
      })

    const publication: PublicationResponse = {
      execution_id: 'exec-monitor',
      git: {
        status: 'published',
        branch: 'feature/ABC-1',
        base_commit_sha: 'a'.repeat(40),
        commit_sha: 'c'.repeat(40),
        remote_sha: 'c'.repeat(40),
        published_at: '2026-01-01T10:04:00+00:00',
        attempts: [
          {
            attempt: 1,
            outcome: 'succeeded',
            started_at: '2026-01-01T10:03:50+00:00',
            finished_at: '2026-01-01T10:04:00+00:00',
            error_code: null,
            message: null,
            remote_sha: 'c'.repeat(40),
          },
        ],
      },
      jira: {
        status: 'failed',
        mode: 'review',
        comment_posted: true,
        transition_status: 'unavailable',
        attempts: [
          {
            attempt: 1,
            outcome: 'transient_error',
            started_at: '2026-01-01T10:04:01+00:00',
            finished_at: '2026-01-01T10:04:02+00:00',
            error_code: 'upstream_error',
            message: null,
            remote_sha: null,
          },
          {
            attempt: 2,
            outcome: 'transient_error',
            started_at: '2026-01-01T10:04:04+00:00',
            finished_at: '2026-01-01T10:04:05+00:00',
            error_code: 'upstream_error',
            message: null,
            remote_sha: null,
          },
        ],
        next_action: 'retry',
        error: { code: 'jira_unavailable', message: 'Jira unavailable.' },
      },
    }

    const plan: PlanRecord = {
      plan_id: 'plan-1',
      execution_id: 'exec-monitor',
      revision: 1,
      status: 'valid',
      plan: {
        schema_version: 1,
        task: {
          jira_issue_key: 'ABC-1',
          jira_issue_summary: 'Add the feature',
          repository: 'org/repo',
          task_branch: 'feature/ABC-1',
        },
        agents: [
          { agent_id: 'ANALYST_AGENT', order: 1, outputs: [{ name: 'specification', kind: 'markdown' }] },
          { agent_id: 'DEVELOPER_AGENT', order: 2, outputs: [{ name: 'changes', kind: 'markdown' }] },
        ],
        stop_conditions: ['done'],
      },
      created_at: '2026-01-01T10:00:00+00:00',
      updated_at: '2026-01-01T10:01:00+00:00',
      change_note: null,
      attempts: 1,
      model: 'deepseek-chat',
      usage: {},
      generated_by: 'PLANNER_AGENT',
    }

    const workflow: WorkflowRecord = {
      workflow_id: 'wf-1',
      execution_id: 'exec-monitor',
      plan_id: 'plan-1',
      plan_revision: 1,
      status: 'completed',
      started_at: '2026-01-01T10:01:00+00:00',
      finished_at: '2026-01-01T10:02:00+00:00',
      review_rounds: 1,
      stages: [
        {
          agent_id: 'ANALYST_AGENT',
          order: 1,
          run_id: 'run-1',
          status: 'completed',
          summary: 'Analysis complete.',
          report_markdown: '## Analysis\nComplete.',
          structured_result: { role: 'analyst' },
          errors: [],
          requested_plan_revision: false,
          review_verdict: null,
          tests_passed: null,
          review_round: null,
          plan_revision: 1,
        },
      ],
      blocking_findings: [],
      error: null,
      generated_by: 'RUNTIME',
    }

    const init: InitRecord = {
      init_id: 'init-1',
      execution_id: 'exec-monitor',
      status: 'completed',
      trigger: 'missing',
      started_at: '2026-01-01T10:00:00+00:00',
      finished_at: '2026-01-01T10:00:30+00:00',
      profile_path: 'CODE_FACTORY.md',
      profile_last_updated: '2026-01-01',
      profile_sha256: 'b'.repeat(64),
      profile_bytes: 2048,
      error: null,
      diagnostics: [],
    }

    const monitor: Record<string, StubHandler> = {
      'GET /api/executions/exec-monitor': () => ({ body: snapshot() }),
      'GET /api/executions/exec-monitor/publication': () => ({ body: publication }),
      'GET /api/executions/exec-monitor/configuration': () => ({
        body: {
          execution_id: 'exec-monitor',
          status,
          phase: 'publishing_jira',
          requests: [],
        },
      }),
      'GET /api/executions/exec-monitor/history': () => ({
        body: { execution: snapshot(), events: [] },
      }),
      'GET /api/executions/exec-monitor/plan': () => ({ body: plan }),
      'GET /api/executions/exec-monitor/workflow': () => ({ body: workflow }),
      'GET /api/executions/exec-monitor/init': () => ({ body: init }),
      'POST /api/executions/exec-monitor/cancel': () => {
        status = 'Cancelled'
        return { body: snapshot() }
      },
    }

    installStubFetch({
      ...baseRoutes({
        'GET /api/worker': () => ({
          body:
            status === 'Running'
              ? {
                  status: 'busy',
                  execution: {
                    execution_id: 'exec-monitor',
                    jira_issue_key: 'ABC-1',
                    phase: 'publishing_jira',
                    started_at: '2026-01-01T10:00:00+00:00',
                  },
                }
              : { status: 'idle' },
        }),
        'GET /api/executions': () => ({ body: { executions: [snapshot()] } }),
      }),
      ...monitor,
    })

    render(<App pollIntervalMs={60_000} />)

    expect(await screen.findByText('Execution: Running')).toBeInTheDocument()
    expect(screen.getByText('Phase: Publishing Jira update')).toBeInTheDocument()
    expect(screen.getAllByText('INIT: completed').length).toBeGreaterThan(0)
    expect(screen.getByText('Git publication: published')).toBeInTheDocument()
    expect(screen.getByText('Jira publication: failed')).toBeInTheDocument()
    expect(screen.getByText(/Attempt 2/)).toBeInTheDocument()
    expect(screen.getByText(/retried after/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Cancel execution' })).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Cancel execution' }))

    expect(await screen.findByText('Execution: Cancelled')).toBeInTheDocument()
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: 'Cancel execution' })).not.toBeInTheDocument(),
    )
  })

  it('groups Execution History by Jira ticket with numbered attempts', async () => {
    const user = userEvent.setup()
    const attempt1 = makeExecution({
      execution_id: 'exec-abc1-1',
      jira_issue_key: 'ABC-1',
      status: 'Failed',
      phase: null,
      created_at: '2026-01-01T10:00:00+00:00',
      finished_at: '2026-01-01T10:05:00+00:00',
    })
    const attempt2 = makeExecution({
      execution_id: 'exec-abc1-2',
      jira_issue_key: 'ABC-1',
      status: 'Completed',
      phase: 'completed',
      created_at: '2026-01-02T10:00:00+00:00',
      finished_at: '2026-01-02T10:05:00+00:00',
    })
    const other = makeExecution({
      execution_id: 'exec-abc2-1',
      jira_issue_key: 'ABC-2',
      status: 'Completed',
      phase: 'completed',
      created_at: '2026-01-03T10:00:00+00:00',
      finished_at: '2026-01-03T10:05:00+00:00',
    })

    installStubFetch({
      ...baseRoutes({
        'GET /api/executions': () => ({ body: { executions: [attempt1, attempt2, other] } }),
      }),
      ...monitorRoutes(attempt1, { plan: null, workflow: null, init: null }),
      ...monitorRoutes(attempt2, { plan: null, workflow: null, init: null }),
      ...monitorRoutes(other, { plan: null, workflow: null, init: null }),
    })

    render(<App pollIntervalMs={60_000} />)

    await user.click(await screen.findByRole('tab', { name: 'History' }))

    expect(await screen.findByRole('heading', { name: 'ABC-1' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'ABC-2' })).toBeInTheDocument()
    expect(screen.getByText('2 attempts')).toBeInTheDocument()
    expect(screen.getByText('1 attempt')).toBeInTheDocument()
    expect(screen.getAllByText('Attempt 1')).toHaveLength(2)
    expect(screen.getAllByText('Attempt 2')).toHaveLength(1)

    await user.click(screen.getByRole('button', { name: 'Open ABC-1 attempt 2' }))
    expect(await screen.findByText('Execution: Completed')).toBeInTheDocument()
  })
})
