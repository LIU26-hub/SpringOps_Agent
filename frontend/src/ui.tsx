import type { EvidenceItem } from "./types";

export function isActiveStatus(status: string): boolean {
  return status === "CREATED" || status === "RUNNING" || status === "WAITING_APPROVAL";
}

const TASK_LABELS: Record<string, string> = {
  CREATED: "已创建",
  RUNNING: "调查中",
  WAITING_APPROVAL: "等待审批",
  COMPLETED: "已完成",
  FAILED: "失败",
  TIMEOUT: "超时",
  CANCELLED: "已取消",
};

const EXECUTION_LABELS: Record<string, string> = {
  RUNNING: "执行中",
  SUCCEEDED: "成功",
  FAILED: "失败",
  TIMEOUT: "超时",
  DENIED: "已拒绝",
  NO_DATA: "无数据",
  UNKNOWN: "结果未知",
};

const HYPOTHESIS_LABELS: Record<string, string> = {
  accepted: "已采信",
  rejected: "已排除",
  open: "待定",
  untested: "未验证",
};

const STANCE_LABELS: Record<string, string> = {
  supports: "支持",
  refutes: "反驳",
};

const TONES: Record<string, string> = {
  CREATED: "info",
  RUNNING: "info",
  WAITING_APPROVAL: "warn",
  COMPLETED: "success",
  FAILED: "danger",
  TIMEOUT: "warn",
  CANCELLED: "muted",
  SUCCEEDED: "success",
  DENIED: "muted",
  NO_DATA: "warn",
  UNKNOWN: "violet",
  accepted: "success",
  rejected: "danger",
  open: "warn",
  untested: "muted",
  supports: "success",
  refutes: "danger",
  accept: "success",
  reject: "danger",
};

export function StatusBadge({ value, kind }: { value: string; kind?: "task" | "execution" | "hypothesis" | "stance" | "verdict" }) {
  let label = value;
  if (kind === "task") label = TASK_LABELS[value] ?? value;
  if (kind === "execution") label = EXECUTION_LABELS[value] ?? value;
  if (kind === "hypothesis") label = HYPOTHESIS_LABELS[value] ?? value;
  if (kind === "stance") label = STANCE_LABELS[value] ?? value;
  if (kind === "verdict") label = value === "accept" ? "采信" : value === "reject" ? "排除" : value;
  const tone = TONES[value] ?? "muted";
  return (
    <span className={`badge tone-${tone}`} title={value}>
      <span className="badge-dot" />
      {label}
    </span>
  );
}

export function formatTime(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(date);
}

export function formatDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return "—";
  if (ms < 1000) return `${ms} ms`;
  return `${(ms / 1000).toFixed(2)} s`;
}

export function prettyJson(raw: string | null | undefined): string {
  if (!raw) return "—";
  try {
    return JSON.stringify(JSON.parse(raw), null, 2);
  } catch {
    return raw;
  }
}

export function formatReportPayload(payload: Record<string, unknown> | null): string {
  if (!payload || Object.keys(payload).length === 0) return "—";
  return JSON.stringify(payload, null, 2);
}

export function EvidenceCard({ item, compact = false }: { item: EvidenceItem; compact?: boolean }) {
  return (
    <article className={`evidence-card ${compact ? "evidence-card--compact" : ""}`}>
      <div className="evidence-card__head">
        <div className="evidence-card__id">
          <span className="mono strong">{item.evidence_id}</span>
          <span className="muted">→ {item.claim_id}</span>
        </div>
        <div className="evidence-card__badges">
          <StatusBadge value={item.stance} kind="stance" />
          <span className="source-chip">{item.source}</span>
        </div>
      </div>
      <p className="evidence-card__observation">{item.observation}</p>
      <dl className="evidence-card__meta">
        <div>
          <dt>查询</dt>
          <dd className="mono">{item.query || "—"}</dd>
        </div>
        <div>
          <dt>时间范围</dt>
          <dd className="mono">{item.time_range || "—"}</dd>
        </div>
        <div>
          <dt>原始引用</dt>
          <dd className="mono">{item.raw_ref || "—"}</dd>
        </div>
      </dl>
    </article>
  );
}

export function EmptyState({ title, description }: { title: string; description: string }) {
  return (
    <div className="empty-state">
      <div className="empty-state__mark" aria-hidden="true">
        <svg width="28" height="28" viewBox="0 0 24 24" fill="none">
          <path d="M4 7.5h16M4 12h16M4 16.5h10" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
          <circle cx="18.5" cy="16.5" r="2.2" stroke="currentColor" strokeWidth="1.6" />
        </svg>
      </div>
      <h3>{title}</h3>
      <p>{description}</p>
    </div>
  );
}
