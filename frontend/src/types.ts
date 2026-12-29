export type TaskStatus =
  | "CREATED"
  | "RUNNING"
  | "WAITING_APPROVAL"
  | "COMPLETED"
  | "FAILED"
  | "TIMEOUT"
  | "CANCELLED";

export interface IncidentTask {
  id: string;
  title: string;
  service: string;
  environment: string;
  symptom: string;
  status: TaskStatus;
  created_by: string;
  version: number;
  created_at: string;
  finished_at: string | null;
}

export interface TaskDetail {
  task: IncidentTask;
  progress: {
    executions: number;
    finished: number;
  };
}

export interface CreateIncidentPayload {
  service: string;
  symptom: string;
  environment: string;
  title?: string;
}

export interface CreateIncidentResponse {
  taskId: string;
  status: string;
}

export interface CancelIncidentResponse {
  taskId: string;
  status: string;
}

export interface EvidenceItem {
  evidence_id: string;
  source: string;
  observation: string;
  claim_id: string;
  stance: string;
  query: string;
  time_range: string;
  raw_ref: string;
  created_at?: string | null;
}

export interface Hypothesis {
  claim_id: string;
  text: string;
  status: "accepted" | "rejected" | "open" | "untested";
  verdict: string | null;
  confidence: string | null;
  evidence_ids: string[];
  rationale: string;
}

export interface Finding {
  claim_id: string;
  verdict: string;
  evidence_ids: string[];
  confidence: string;
  rationale: string;
}

export interface TimelineItem {
  ts: string;
  event: string;
}

export interface Recommendation {
  action: string;
  expected_effect: string;
  risk: string;
  rollback: string;
}

export interface ExecutionTraceItem {
  execution_id: string;
  tool_name: string;
  arguments: unknown;
  status: string;
  error_code: string | null;
  message: string | null;
  attempt: number;
  started_at: string | null;
  finished_at: string | null;
  duration_ms: number | null;
}

export interface Report {
  task_id: string;
  service: string;
  incident_summary: {
    task_id: string;
    service: string;
    environment: string;
    symptom: string;
    status: string | null;
    time_range: {
      start: string | null;
      end: string | null;
    };
  };
  root_cause_id: string | null;
  timeline: TimelineItem[];
  findings: Finding[];
  hypotheses: Hypothesis[];
  evidence: EvidenceItem[];
  recommendations: Recommendation[];
  limitations: string[];
  execution_trace: ExecutionTraceItem[];
  claims: { claim_id: string; text: string }[];
  open_claim_ids: string[];
  meta: {
    stopped_by?: string;
    repairs?: number;
    continuations?: number;
    rounds?: number;
    total_tokens?: number;
    open_history?: string[][];
  } | null;
  created_at: string | null;
}

export interface ToolExecution {
  task_id: string;
  execution_id: string;
  tool_name: string;
  status: string;
  attempt: number;
  error_code: string | null;
  message: string | null;
  input_json: string | null;
  output_json: string | null;
  started_at: string | null;
  finished_at: string | null;
  duration_ms: number | null;
  version: number;
}

export interface TaskEvent {
  id: number;
  event_type: string;
  from_status: string | null;
  to_status: string | null;
  payload: Record<string, unknown> | null;
  created_at: string | null;
}

export interface HealthStatus {
  status: string;
  db: string;
}
