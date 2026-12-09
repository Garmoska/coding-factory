import type {
  ConfigRequest,
  ConfigurationResponse,
  ExecutionRecord,
  HistoryEvent,
  InitRecord,
  PlanRecord,
  PublicationResponse,
  WorkflowRecord,
} from '../../api/client'

export interface MonitorBundle {
  execution: ExecutionRecord
  publication: PublicationResponse | null
  configuration: ConfigurationResponse | null
  plan: PlanRecord | null
  workflow: WorkflowRecord | null
  init: InitRecord | null
  events: HistoryEvent[]
}

export type { ConfigRequest }
