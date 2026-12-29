import type {
  CancelIncidentResponse,
  CreateIncidentPayload,
  CreateIncidentResponse,
  EvidenceItem,
  HealthStatus,
  Report,
  TaskDetail,
  TaskEvent,
  ToolExecution,
} from "./types";

const API_BASE = (import.meta.env.VITE_API_BASE_URL ?? "").replace(/\/$/, "");

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
  });
  if (!response.ok) {
    let detail = `请求失败（HTTP ${response.status}）`;
    try {
      const body = (await response.json()) as { detail?: string };
      if (body.detail) detail = body.detail;
    } catch {
      // 保留默认错误信息
    }
    throw new ApiError(detail, response.status);
  }
  return (await response.json()) as T;
}

export const api = {
  health: () => request<HealthStatus>("/health/ready"),

  createIncident: (payload: CreateIncidentPayload) =>
    request<CreateIncidentResponse>("/api/v1/incidents", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  getIncident: (taskId: string) =>
    request<TaskDetail>(`/api/v1/incidents/${encodeURIComponent(taskId)}`),

  cancelIncident: (taskId: string) =>
    request<CancelIncidentResponse>(
      `/api/v1/incidents/${encodeURIComponent(taskId)}/cancel`,
      { method: "POST" },
    ),

  getReport: async (taskId: string): Promise<Report | null> => {
    try {
      return await request<Report>(
        `/api/v1/incidents/${encodeURIComponent(taskId)}/report`,
      );
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) return null;
      throw error;
    }
  },

  getEvidence: (taskId: string) =>
    request<EvidenceItem[]>(
      `/api/v1/incidents/${encodeURIComponent(taskId)}/evidence`,
    ),

  getExecutions: (taskId: string) =>
    request<ToolExecution[]>(
      `/api/v1/incidents/${encodeURIComponent(taskId)}/executions`,
    ),

  getEvents: (taskId: string) =>
    request<TaskEvent[]>(
      `/api/v1/incidents/${encodeURIComponent(taskId)}/events`,
    ),
};
