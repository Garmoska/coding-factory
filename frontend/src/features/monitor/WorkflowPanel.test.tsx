import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'

import type { ExecutionRecord, PlanRecord, WorkflowRecord } from '../../api/client'
import { WorkflowPanel } from './WorkflowPanel'

const execution = {
  execution_id: 'exec-1',
  status: 'Running',
  phase: 'agent_workflow',
} as ExecutionRecord

const plan = {
  plan_id: 'plan-1',
  execution_id: 'exec-1',
  revision: 1,
  status: 'valid',
  plan: {
    schema_version: 1,
    task: {
      jira_issue_key: 'ABC-1',
      jira_issue_summary: 'Add subtraction',
      repository: 'org/repo',
      task_branch: 'feature/ABC-1',
    },
    agents: [
      { agent_id: 'ANALYST_AGENT', order: 1 },
      { agent_id: 'DEVELOPER_AGENT', order: 2 },
      { agent_id: 'TESTER_AGENT', order: 3 },
      { agent_id: 'REVIEWER_AGENT', order: 4 },
    ],
    stop_conditions: [],
  },
  created_at: '2026-01-01T10:00:00+00:00',
  updated_at: '2026-01-01T10:00:00+00:00',
  change_note: null,
  attempts: 1,
  model: 'deepseek-chat',
  usage: {},
  generated_by: 'PLANNER_AGENT',
} as PlanRecord

const runningWorkflow: WorkflowRecord = {
  workflow_id: 'wf-1',
  execution_id: 'exec-1',
  plan_id: 'plan-1',
  plan_revision: 1,
  status: 'running',
  started_at: '2026-01-01T10:01:00+00:00',
  finished_at: null,
  review_rounds: 0,
  stages: [
    {
      agent_id: 'ANALYST_AGENT',
      order: 1,
      run_id: 'run-1',
      status: 'completed',
      summary: 'Analysis complete.',
      report_markdown: '## Analysis',
      structured_result: {},
      errors: [],
      requested_plan_revision: false,
      review_verdict: null,
      tests_passed: null,
      review_round: null,
      plan_revision: 1,
    },
    {
      agent_id: 'DEVELOPER_AGENT',
      order: 2,
      run_id: null,
      status: 'running',
      summary: '',
      report_markdown: '',
      structured_result: {},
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

afterEach(cleanup)

describe('WorkflowPanel', () => {
  it('renders live progress while the workflow is running', () => {
    render(<WorkflowPanel execution={execution} plan={plan} workflow={runningWorkflow} />)

    expect(screen.getByText('Workflow: running')).toBeInTheDocument()
    expect(
      screen.getByText('1 of 4 stages completed; the workflow is still running.'),
    ).toBeInTheDocument()
    expect(screen.getByText('Agent is running…')).toBeInTheDocument()
    expect(screen.getByText('Analysis complete.')).toBeInTheDocument()
  })

  it('shows full completion when a finished workflow includes a plan-revision stage', () => {
    const needsInputStage = {
      ...runningWorkflow.stages[0],
      agent_id: 'DEVELOPER_AGENT',
      order: 2,
      status: 'needs_input',
      summary: 'Plan revision requested.',
    }
    const completedStage = {
      ...runningWorkflow.stages[0],
      status: 'completed',
    }
    const completedWorkflow: WorkflowRecord = {
      ...runningWorkflow,
      status: 'completed',
      finished_at: '2026-01-01T10:05:00+00:00',
      stages: [
        completedStage,
        needsInputStage,
        { ...completedStage, agent_id: 'DEVELOPER_AGENT', order: 2, review_round: 2 },
        { ...completedStage, agent_id: 'TESTER_AGENT', order: 3, review_round: 2 },
        { ...completedStage, agent_id: 'REVIEWER_AGENT', order: 4, review_round: 2 },
      ],
    }
    const completedExecution = {
      ...execution,
      status: 'Completed',
      phase: 'completed',
    } as ExecutionRecord

    render(
      <WorkflowPanel
        execution={completedExecution}
        plan={null}
        workflow={completedWorkflow}
      />,
    )

    expect(screen.getByText('Workflow: completed')).toBeInTheDocument()
    expect(screen.getByText('5 of 5 stages completed.')).toBeInTheDocument()
    const progressbar = screen.getByRole('progressbar')
    expect(progressbar).toHaveAttribute('aria-valuenow', '5')
    expect(progressbar.firstElementChild).toHaveStyle({ width: '100%' })
  })
})
