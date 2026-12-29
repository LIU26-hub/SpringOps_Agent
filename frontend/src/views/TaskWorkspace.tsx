import { useState } from "react";
import type {
  EvidenceItem,
  Report,
  TaskDetail,
  TaskEvent,
  ToolExecution,
} from "../types";
import { StatusBadge, formatTime, isActiveStatus } from "../ui";
import { EventsPanel } from "./EventsPanel";
import { EvidencePanel } from "./EvidencePanel";
import { ExecutionsPanel } from "./ExecutionsPanel";
import { ReportPanel } from "./ReportPanel";

type TabId = "report" | "evidence" | "executions" | "events";

export function TaskWorkspace({
  detail,
  report,
  evidence,
  executions,
  events,
  loading,
  error,
  cancelPending,
  onCancel,
  onRefresh,
}: {
  detail: TaskDetail;
  report: Report | null;
  evidence: EvidenceItem[];
  executions: ToolExecution[];
  events: TaskEvent[];
  loading: boolean;
  error: string | null;
  cancelPending: boolean;
  onCancel: () => void;
  onRefresh: () => void;
}) {
  const [tab, setTab] = useState<TabId>("report");
  const task = detail.task;
  const active = isActiveStatus(task.status);
  const total = detail.progress.executions;
  const finished = detail.progress.finished;
  const percent = total > 0 ? Math.min(100, Math.round((finished / total) * 100)) : 0;

  const tabs: { id: TabId; label: string; count?: number }[] = [
    { id: "report", label: "诊断报告" },
    { id: "evidence", label: "证据", count: evidence.length },
    { id: "executions", label: "执行轨迹", count: executions.length },
    { id: "events", label: "事件", count: events.length },
  ];

  function handleCancel() {
    if (window.confirm("确认取消这个调查任务？取消后不会再发起新的工具调用。")) {
      onCancel();
    }
  }

  return (
    <div className="workspace">
      <section className="task-header panel">
        <div className="task-header__top">
          <div className="task-identity">
            <div className="task-kicker">
              <span className="service-chip">{task.service}</span>
              <span className="env-chip">{task.environment}</span>
              {active && <span className="live-dot" title="调查进行中" />}
            </div>
            <h1>{task.title || task.symptom}</h1>
            <p className="task-symptom">{task.symptom}</p>
          </div>
          <div className="task-actions">
            <StatusBadge value={task.status} kind="task" />
            <button
              type="button"
              className="icon-button"
              onClick={onRefresh}
              title="刷新"
              aria-label="刷新"
              disabled={loading}
            >
              <svg className={loading ? "spin" : ""} width="17" height="17" viewBox="0 0 24 24" fill="none">
                <path d="M20 11a8 8 0 1 0-2.34 6.34M20 4v7h-7" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
            </button>
            {active && (
              <button
                type="button"
                className="danger-button"
                onClick={handleCancel}
                disabled={cancelPending}
              >
                {cancelPending ? "取消中…" : "取消任务"}
              </button>
            )}
          </div>
        </div>

        <div className="task-meta-grid">
          <div>
            <span>任务 ID</span>
            <strong className="mono">{task.id}</strong>
          </div>
          <div>
            <span>创建时间</span>
            <strong className="mono">{formatTime(task.created_at)}</strong>
          </div>
          <div>
            <span>结束时间</span>
            <strong className="mono">{formatTime(task.finished_at)}</strong>
          </div>
          <div className="task-progress">
            <div className="task-progress__label">
              <span>工具执行进度</span>
              <strong className="mono">
                {finished} / {total}
              </strong>
            </div>
            <div className="progress-track">
              <span style={{ width: `${percent}%` }} />
            </div>
          </div>
        </div>
      </section>

      {error && <div className="alert alert--danger">{error}</div>}

      <nav className="tabs" aria-label="任务视图">
        {tabs.map((item) => (
          <button
            key={item.id}
            type="button"
            className={`tab ${tab === item.id ? "tab--active" : ""}`}
            onClick={() => setTab(item.id)}
          >
            {item.label}
            {item.count !== undefined && <span className="tab-count">{item.count}</span>}
          </button>
        ))}
      </nav>

      <div className="tab-content">
        {tab === "report" && (
          <ReportPanel
            report={report}
            taskStatus={task.status}
            executions={executions}
            onOpenEvidence={() => setTab("evidence")}
          />
        )}
        {tab === "evidence" && <EvidencePanel evidence={evidence} />}
        {tab === "executions" && <ExecutionsPanel executions={executions} />}
        {tab === "events" && <EventsPanel events={events} />}
      </div>
    </div>
  );
}
