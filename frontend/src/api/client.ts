/**
 * Typed client for the Code Factory backend API.
 *
 * The backend enforces authentication, ownership, CSRF, and origin checks on
 * every protected route. This client only carries the session cookie and the
 * CSRF token; it never stores or displays credentials.
 */

export interface ApiErrorBody {
  code: string
  message: string
  details?: unknown
}

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly details: unknown

  constructor(status: number, code: string, message: string, details?: unknown) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.details = details
  }
}

export function isAbortError(error: unknown): boolean {
  return error instanceof Error && error.name === 'AbortError'
}

export function isUnauthorized(error: unknown): boolean {
  return error instanceof ApiError && error.status === 401
}

export function isNotFound(error: unknown): boolean {
  return error instanceof ApiError && error.status === 404
}

function detailString(details: unknown, key: string): string | null {
  if (details && typeof details === 'object' && key in details) {
    const value = (details as Record<string, unknown>)[key]
    return typeof value === 'string' ? value : null
  }
  return null
}

/** Turn a thrown error into a safe, actionable user-facing sentence. */
export function describeError(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.code === 'worker_busy') {
      const issue = detailString(error.details, 'jira_issue_key')
      const phase = detailString(error.details, 'phase')
      if (issue) {
        return `${error.message} Current issue: ${issue}${phase ? ` (phase ${phase})` : ''}.`
      }
    }
    return error.message
  }
  if (error instanceof Error && error.message) {
    return error.message
  }
  return 'An unexpected error occurred.'
}

// ---- Response contracts ----------------------------------------------------

export interface HealthResponse {
  status: string
  service: string
  environment: string
  version: string
}

export interface UserView {
  user_key: string
  display_name: string | null
  provider: string
}

export interface SessionResponse {
  authenticated: true
  user: UserView
  expires_at: string
  csrf_token: string
}

export interface ReadinessResponse {
  status: 'ready' | 'not_ready'
  checks: Record<string, { status: string }>
  identity: { mode: string; status: string }
  integrations: {
    atlassian: { status: string }
    github: { status: string }
    llm: { status: string; reason: string | null; checked_at: string | null }
  }
  execution_launch: { status: 'enabled' | 'disabled'; reason: string | null }
}

export interface LlmReadinessResponse {
  status: string
  available: boolean
  reason: string | null
  checks: Record<string, { status: string; detail: string | null }>
  model: string | null
  checked_at: string | null
}

export type ExecutionStatusValue =
  | 'Running'
  | 'Completed'
  | 'Failed'
  | 'Cancelled'
  | 'Interrupted'

export interface ErrorInfo {
  code?: string
  message?: string
  details?: unknown
}

export interface PublicationAttempt {
  attempt: number
  outcome: string
  started_at: string
  finished_at: string
  error_code: string | null
  message: string | null
  remote_sha: string | null
}

export interface GitPublicationView {
  status: string
  branch?: string | null
  base_commit_sha?: string | null
  commit_sha?: string | null
  remote_sha?: string | null
  commit_message?: string | null
  published_at?: string | null
  excluded_paths?: string[]
  attempts?: PublicationAttempt[] | number
  error?: ErrorInfo | null
}

export interface JiraPublicationView {
  status: string
  mode?: string | null
  issue_key?: string | null
  comment_posted?: boolean
  comment_tool?: string | null
  transition_status?: string | null
  transition_id?: string | null
  transition_name?: string | null
  transition_reason?: string | null
  next_action?: string | null
  finished_at?: string | null
  attempts?: PublicationAttempt[] | number
  error?: ErrorInfo | null
}

export interface PublicationResponse {
  execution_id: string
  git: GitPublicationView | null
  jira: JiraPublicationView | null
}

export interface RepositoryRef {
  owner: string
  name: string
  clone_url: string
}

export interface ExecutionRecord {
  execution_id: string
  owner: { user_key: string; provider: string }
  jira_issue_key: string
  repository: RepositoryRef
  source_branch: string
  base_commit_sha: string | null
  status: ExecutionStatusValue
  phase: string | null
  created_at: string
  started_at: string | null
  finished_at: string | null
  last_used_at: string
  workspace_path: string | null
  default_branch: string | null
  task_branch: string | null
  base_branch: string | null
  branch_created: boolean
  init_id: string | null
  init_status: string | null
  jira_issue_summary: string | null
  jira_issue_title?: string | null
  plan_id: string | null
  plan_revision: number | null
  plan_status: string | null
  git_publication: GitPublicationView | null
  jira_publication: JiraPublicationView | null
  error: ErrorInfo | null
  diagnostics: string[]
}

export interface ExecutionListResponse {
  executions: ExecutionRecord[]
}

export interface HistoryEvent {
  schema_version: number
  event_type: string
  execution_id: string
  owner: Record<string, string>
  jira_issue_key: string
  status: string
  phase: string | null
  recorded_at: string
  details: Record<string, unknown>
}

export interface HistoryResponse {
  execution: ExecutionRecord
  events: HistoryEvent[]
}

export interface InitRecord {
  init_id: string
  execution_id: string
  status: string
  trigger: string | null
  started_at: string
  finished_at: string | null
  profile_path: string | null
  profile_last_updated: string | null
  profile_sha256: string | null
  profile_bytes: number | null
  error: ErrorInfo | null
  diagnostics: string[]
}

export interface PlanOutput {
  name: string
  kind: string
}

export interface PlanQualityGate {
  id: string
  description: string
  blocking: boolean
}

export interface PlanAgent {
  agent_id: string
  order: number
  outputs?: PlanOutput[]
  quality_gates?: PlanQualityGate[]
}

export interface PlanTask {
  jira_issue_key: string
  jira_issue_summary: string | null
  repository: string
  task_branch: string
}

export interface ExecutionPlan {
  schema_version: number
  task: PlanTask
  agents: PlanAgent[]
  stop_conditions: string[]
  notes?: string
}

export interface PlanRecord {
  plan_id: string
  execution_id: string
  revision: number
  status: string
  plan: ExecutionPlan
  created_at: string
  updated_at: string
  change_note: string | null
  attempts: number
  model: string | null
  usage: Record<string, number>
  generated_by: string
}

export interface WorkflowStage {
  agent_id: string
  order: number
  run_id: string | null
  status: string
  summary: string
  report_markdown: string
  structured_result: Record<string, unknown>
  errors: string[]
  requested_plan_revision: boolean
  review_verdict: string | null
  tests_passed: boolean | null
  review_round: number | null
  plan_revision: number
}

export interface WorkflowRecord {
  workflow_id: string
  execution_id: string
  plan_id: string
  plan_revision: number
  status: string
  started_at: string
  finished_at: string | null
  review_rounds: number
  stages: WorkflowStage[]
  blocking_findings: Record<string, unknown>[]
  error: ErrorInfo | null
  generated_by: string
}

export interface ConfigField {
  name: string
  description: string
  secret: boolean
  required: boolean
  type: string
  has_value: boolean
  input_type: string
}

export interface ConfigRequest {
  request_id: string
  execution_id: string
  target_file: string
  template_file: string | null
  reason: string
  status: string
  secret_bearing: boolean
  classification_reasons: string[]
  applied_parameters: string[]
  excluded_from_git: boolean
  parameters: ConfigField[]
  created_at: string
  updated_at: string
  resolved_at: string | null
  error: ErrorInfo | null
  generated_by: string
}

export interface ConfigurationResponse {
  execution_id: string
  status: string
  phase: string | null
  requests: ConfigRequest[]
}

export interface ConfigurationSubmitResponse {
  request_id: string
  execution_id: string
  status: string
  target_file: string
  template_file: string | null
  applied_parameters: string[]
  secret_bearing: boolean
  excluded_from_git: boolean
}

export interface IssueField {
  label: string
  value: string
}

export interface IssueResponse {
  issue_key: string
  fields: IssueField[]
  structured: boolean
}

export interface RepositoryItem {
  owner: string
  name: string
  full_name: string
  default_branch: string | null
  private: boolean | null
  url: string | null
}

export interface RepositoryListResponse {
  tool: string
  repositories: RepositoryItem[]
}

export interface AuthMethodsResponse {
  local_login: boolean
  local_accounts: boolean
}

export interface SessionInfo {
  ref: string
  current: boolean
  provider: string
  display_name: string | null
  created_at: string
  last_seen_at: string
  expires_at: string
}

export interface SessionsResponse {
  sessions: SessionInfo[]
}

export interface McpAuthorization {
  id: string
  client_id: string
  client_name: string
  scopes: string[]
  created_at: string
  last_used_at: string | null
  expires_at: string
  active: boolean
  revoked: boolean
}

export interface McpAuthorizationsResponse {
  oauth_enabled: boolean
  authorizations: McpAuthorization[]
}

export interface AtlassianSite {
  cloud_id: string
  url: string
  name: string
  scopes?: string[]
}

export interface AtlassianSitesResponse {
  mode: string
  sites: AtlassianSite[]
  selected_site: AtlassianSite | null
}

export interface IntegrationOverview {
  jira: {
    mode: string
    status: string
    selected_site: AtlassianSite | null
    sites: AtlassianSite[]
    account: string | null
    site_url: string | null
    last_connected_at: string | null
    available: boolean
  }
  github: {
    mode: string
    status: string
    account: string | null
    account_name: string | null
    installations: {
      id: number
      account: string | null
      account_type: string | null
      repository_selection: string | null
      suspended_at: string | null
    }[]
    install_url: string | null
    last_connected_at: string | null
    available: boolean
    required_permissions: Record<string, string>
  }
}

export interface IntegrationStatusResponse {
  provider: string
  status: string
  attempt_completed?: boolean
}

export interface ConnectResponse {
  authorization_url: string
  attempt: string
}

export interface WorkerExecution {
  execution_id: string
  jira_issue_key: string
  phase: string | null
  started_at: string
}

export interface WorkerStatus {
  status: 'idle' | 'busy' | 'unavailable'
  execution?: WorkerExecution
}

export interface LaunchPayload {
  jira_issue_key: string
  repository: { owner: string; name: string }
  source_branch?: string | null
}

// ---- Client ----------------------------------------------------------------

const DEFAULT_GET_TIMEOUT_MS = 15_000

export interface ApiClientOptions {
  /**
   * Abort GET requests that do not answer within this many milliseconds.
   * POST requests are never timed out: launching an Execution runs the whole
   * workflow inside the request and legitimately takes many minutes.
   */
  getTimeoutMs?: number
}

export class ApiClient {
  private csrfToken: string | null = null
  private readonly getTimeoutMs: number

  constructor(options: ApiClientOptions = {}) {
    this.getTimeoutMs = options.getTimeoutMs ?? DEFAULT_GET_TIMEOUT_MS
  }

  setCsrf(token: string | null): void {
    this.csrfToken = token
  }

  private async request<T>(
    path: string,
    init: RequestInit = {},
    acceptStatuses: number[] = [],
    signal?: AbortSignal,
  ): Promise<T> {
    const method = (init.method ?? 'GET').toUpperCase()
    const headers = new Headers(init.headers)
    headers.set('Accept', 'application/json')
    if (init.body !== undefined) {
      headers.set('Content-Type', 'application/json')
    }
    if (method !== 'GET' && this.csrfToken) {
      headers.set('X-CSRF-Token', this.csrfToken)
    }

    const externalSignal = signal ?? init.signal
    const timeoutMs = method === 'GET' ? this.getTimeoutMs : 0
    let timedOut = false
    let timeoutId: ReturnType<typeof setTimeout> | undefined
    let relayAbort: (() => void) | undefined
    let requestSignal = externalSignal
    if (timeoutMs > 0) {
      const controller = new AbortController()
      relayAbort = () => controller.abort()
      if (externalSignal) {
        if (externalSignal.aborted) {
          controller.abort()
        } else {
          externalSignal.addEventListener('abort', relayAbort, { once: true })
        }
      }
      timeoutId = setTimeout(() => {
        timedOut = true
        controller.abort()
      }, timeoutMs)
      requestSignal = controller.signal
    }

    let response: Response
    let text: string
    try {
      response = await fetch(path, {
        ...init,
        method,
        headers,
        credentials: 'same-origin',
        signal: requestSignal,
      })
      text = await response.text()
    } catch (error) {
      if (timedOut) {
        throw new ApiError(
          0,
          'network_timeout',
          'The Code Factory backend did not respond in time. Check the server and try again.',
        )
      }
      if (isAbortError(error)) {
        throw error
      }
      throw new ApiError(
        0,
        'network_error',
        'Cannot reach the Code Factory backend. Check the server and try again.',
      )
    } finally {
      if (timeoutId !== undefined) {
        clearTimeout(timeoutId)
      }
      if (externalSignal && relayAbort) {
        externalSignal.removeEventListener('abort', relayAbort)
      }
    }
    let body: unknown = null
    if (text) {
      try {
        body = JSON.parse(text)
      } catch {
        body = null
      }
    }
    if (!response.ok && !acceptStatuses.includes(response.status)) {
      const detail = (body as { error?: ApiErrorBody } | null)?.error
      throw new ApiError(
        response.status,
        detail?.code ?? 'http_error',
        detail?.message ?? `Request failed (HTTP ${response.status}).`,
        detail?.details,
      )
    }
    return body as T
  }

  // ---- session ---------------------------------------------------------

  async health(signal?: AbortSignal): Promise<HealthResponse> {
    return this.request<HealthResponse>('/api/health', {}, [], signal)
  }

  async session(signal?: AbortSignal): Promise<SessionResponse> {
    const result = await this.request<SessionResponse>('/api/auth/session', {}, [], signal)
    this.setCsrf(result.csrf_token)
    return result
  }

  async login(): Promise<SessionResponse> {
    const result = await this.request<SessionResponse>('/api/auth/local-login', {
      method: 'POST',
    })
    this.setCsrf(result.csrf_token)
    return result
  }

  async authMethods(signal?: AbortSignal): Promise<AuthMethodsResponse> {
    return this.request<AuthMethodsResponse>('/api/auth/methods', {}, [], signal)
  }

  async loginAccount(username: string, password: string): Promise<SessionResponse> {
    const result = await this.request<SessionResponse>('/api/auth/account-login', {
      method: 'POST',
      body: JSON.stringify({ username, password }),
    })
    this.setCsrf(result.csrf_token)
    return result
  }

  async sessions(signal?: AbortSignal): Promise<SessionsResponse> {
    return this.request<SessionsResponse>('/api/auth/sessions', {}, [], signal)
  }

  async revokeSession(ref: string): Promise<{ revoked: boolean; current_revoked: boolean }> {
    return this.request<{ revoked: boolean; current_revoked: boolean }>(
      '/api/auth/sessions/revoke',
      { method: 'POST', body: JSON.stringify({ ref }) },
    )
  }

  async revokeAllSessions(keepCurrent: boolean): Promise<{ revoked: number }> {
    return this.request<{ revoked: number }>('/api/auth/sessions/revoke-all', {
      method: 'POST',
      body: JSON.stringify({ keep_current: keepCurrent }),
    })
  }

  async mcpAuthorizations(signal?: AbortSignal): Promise<McpAuthorizationsResponse> {
    return this.request<McpAuthorizationsResponse>('/api/mcp/authorizations', {}, [], signal)
  }

  async revokeMcpAuthorization(familyId: string): Promise<McpAuthorizationsResponse> {
    return this.request<McpAuthorizationsResponse>(
      `/api/mcp/authorizations/${encodeURIComponent(familyId)}/revoke`,
      { method: 'POST' },
    )
  }

  async atlassianSites(signal?: AbortSignal): Promise<AtlassianSitesResponse> {
    return this.request<AtlassianSitesResponse>('/api/integrations/atlassian/sites', {}, [], signal)
  }

  async selectAtlassianSite(cloudId: string): Promise<AtlassianSitesResponse> {
    return this.request<AtlassianSitesResponse>('/api/integrations/atlassian/sites/select', {
      method: 'POST',
      body: JSON.stringify({ cloud_id: cloudId }),
    })
  }

  async integrationOverview(signal?: AbortSignal): Promise<IntegrationOverview> {
    return this.request<IntegrationOverview>('/api/integrations/overview', {}, [], signal)
  }

  async logout(): Promise<void> {
    try {
      await this.request<{ authenticated: boolean }>('/api/auth/logout', { method: 'POST' })
    } finally {
      this.setCsrf(null)
    }
  }

  // ---- readiness ------------------------------------------------------

  async readiness(signal?: AbortSignal): Promise<ReadinessResponse> {
    return this.request<ReadinessResponse>('/api/readiness', {}, [200, 503], signal)
  }

  async llmReadiness(signal?: AbortSignal): Promise<LlmReadinessResponse> {
    return this.request<LlmReadinessResponse>('/api/integrations/llm/readiness', {}, [], signal)
  }

  async refreshLlmReadiness(): Promise<LlmReadinessResponse> {
    return this.request<LlmReadinessResponse>('/api/integrations/llm/readiness/refresh', {
      method: 'POST',
    })
  }

  // ---- worker / executions -------------------------------------------

  async worker(signal?: AbortSignal): Promise<WorkerStatus> {
    return this.request<WorkerStatus>('/api/worker', {}, [], signal)
  }

  async executions(signal?: AbortSignal): Promise<ExecutionListResponse> {
    return this.request<ExecutionListResponse>('/api/executions', {}, [], signal)
  }

  async execution(executionId: string, signal?: AbortSignal): Promise<ExecutionRecord> {
    return this.request<ExecutionRecord>(
      `/api/executions/${encodeURIComponent(executionId)}`,
      {},
      [],
      signal,
    )
  }

  async launch(payload: LaunchPayload): Promise<ExecutionRecord> {
    return this.request<ExecutionRecord>('/api/executions', {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  }

  async cancel(executionId: string): Promise<ExecutionRecord> {
    return this.request<ExecutionRecord>(
      `/api/executions/${encodeURIComponent(executionId)}/cancel`,
      { method: 'POST' },
    )
  }

  async history(executionId: string, signal?: AbortSignal): Promise<HistoryResponse> {
    return this.request<HistoryResponse>(
      `/api/executions/${encodeURIComponent(executionId)}/history`,
      {},
      [],
      signal,
    )
  }

  async init(executionId: string, signal?: AbortSignal): Promise<InitRecord | null> {
    return this.optional<InitRecord>(
      `/api/executions/${encodeURIComponent(executionId)}/init`,
      signal,
    )
  }

  async plan(executionId: string, signal?: AbortSignal): Promise<PlanRecord | null> {
    return this.optional<PlanRecord>(
      `/api/executions/${encodeURIComponent(executionId)}/plan`,
      signal,
    )
  }

  async workflow(executionId: string, signal?: AbortSignal): Promise<WorkflowRecord | null> {
    return this.optional<WorkflowRecord>(
      `/api/executions/${encodeURIComponent(executionId)}/workflow`,
      signal,
    )
  }

  async publication(executionId: string, signal?: AbortSignal): Promise<PublicationResponse> {
    return this.request<PublicationResponse>(
      `/api/executions/${encodeURIComponent(executionId)}/publication`,
      {},
      [],
      signal,
    )
  }

  async retryJiraPublication(executionId: string): Promise<PublicationResponse> {
    return this.request<PublicationResponse>(
      `/api/executions/${encodeURIComponent(executionId)}/publication/jira/retry`,
      { method: 'POST' },
    )
  }

  // ---- configuration --------------------------------------------------

  async configuration(executionId: string, signal?: AbortSignal): Promise<ConfigurationResponse> {
    return this.request<ConfigurationResponse>(
      `/api/executions/${encodeURIComponent(executionId)}/configuration`,
      {},
      [],
      signal,
    )
  }

  async submitConfiguration(
    executionId: string,
    requestId: string,
    values: Record<string, string>,
  ): Promise<ConfigurationSubmitResponse> {
    return this.request<ConfigurationSubmitResponse>(
      `/api/executions/${encodeURIComponent(executionId)}/configuration/${encodeURIComponent(requestId)}`,
      { method: 'POST', body: JSON.stringify({ values }) },
    )
  }

  // ---- integrations ---------------------------------------------------

  async atlassianStatus(
    signal?: AbortSignal,
    attempt?: string,
  ): Promise<IntegrationStatusResponse> {
    const suffix = attempt ? `?attempt=${encodeURIComponent(attempt)}` : ''
    return this.request<IntegrationStatusResponse>(
      `/api/integrations/atlassian/status${suffix}`,
      {},
      [],
      signal,
    )
  }

  async connectAtlassian(): Promise<ConnectResponse> {
    return this.request<ConnectResponse>('/api/integrations/atlassian/connect', {
      method: 'POST',
    })
  }

  async disconnectAtlassian(): Promise<IntegrationStatusResponse> {
    return this.request<IntegrationStatusResponse>('/api/integrations/atlassian/disconnect', {
      method: 'POST',
    })
  }

  async issue(issueKey: string, signal?: AbortSignal): Promise<IssueResponse> {
    return this.request<IssueResponse>(
      `/api/integrations/atlassian/issues/${encodeURIComponent(issueKey)}`,
      {},
      [],
      signal,
    )
  }

  async githubStatus(
    signal?: AbortSignal,
    attempt?: string,
  ): Promise<IntegrationStatusResponse> {
    const suffix = attempt ? `?attempt=${encodeURIComponent(attempt)}` : ''
    return this.request<IntegrationStatusResponse>(
      `/api/integrations/github/status${suffix}`,
      {},
      [],
      signal,
    )
  }

  async connectGitHub(): Promise<ConnectResponse> {
    return this.request<ConnectResponse>('/api/integrations/github/connect', {
      method: 'POST',
    })
  }

  async disconnectGitHub(): Promise<IntegrationStatusResponse> {
    return this.request<IntegrationStatusResponse>('/api/integrations/github/disconnect', {
      method: 'POST',
    })
  }

  async repositories(query?: string, signal?: AbortSignal): Promise<RepositoryListResponse> {
    const suffix = query ? `?query=${encodeURIComponent(query)}` : ''
    return this.request<RepositoryListResponse>(
      `/api/integrations/github/repositories${suffix}`,
      {},
      [],
      signal,
    )
  }

  // ---- helpers --------------------------------------------------------

  private async optional<T>(path: string, signal?: AbortSignal): Promise<T | null> {
    try {
      return await this.request<T>(path, {}, [], signal)
    } catch (error) {
      if (isNotFound(error)) {
        return null
      }
      throw error
    }
  }
}
