import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { api } from "./api";
import type {
  EvidenceItem,
  IncidentTask,
  Report,
  TaskDetail,
  TaskEvent,
  ToolExecution,
} from "./types";
import { StatusBadge, isActiveStatus } from "./ui";
import { HomeView } from "./views/HomeView";
import { TaskWorkspace } from "./views/TaskWorkspace";

const STORAGE_KEY = "springops.recent.v1";

interface RecentTask {
  id: string;
  service: string;
  symptom: string;
  status: string;
  updatedAt: string;
}

function loadRecent(): RecentTask[] {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw) as unknown;
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter((item): item is RecentTask =>
        Boolean(item) && typeof item === "object" && typeof (item as RecentTask).id === "string",
      )
      .slice(0, 12);
  } catch {
    return [];
  }
}

function saveRecent(items: RecentTask[]) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(items));
  } catch {
    // localStorage 不可用时只影响最近任务侧栏
  }
}

function errorMessage(err: unknown, fallback: string): string {
  if (err instanceof TypeError) return "无法连接后端服务，请确认 FastAPI 已启动在 8000 端口。";
  if (err instanceof Error) return err.message;
  return fallback;
}

export default function App() {
  const [recent, setRecent] = useState<RecentTask[]>(loadRecent);
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [lookupId, setLookupId] = useState("");
  const [detail, setDetail] = useState<TaskDetail | null>(null);
  const [report, setReport] = useState<Report | null>(null);
  const [evidence, setEvidence] = useState<EvidenceItem[]>([]);
  const [executions, setExecutions] = useState<ToolExecution[]>([]);
  const [events, setEvents] = useState<TaskEvent[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [cancelPending, setCancelPending] = useState(false);
  const [refreshTick, setRefreshTick] = useState(0);
  const [health, setHealth] = useState<"checking" | "online" | "offline">("checking");

  const rememberTask = useCallback((task: IncidentTask) => {
    setRecent((prev) => {
      const next: RecentTask[] = [
        {
          id: task.id,
          service: task.service,
          symptom: task.symptom,
          status: task.status,
          updatedAt: new Date().toISOString(),
        },
        ...prev.filter((item) => item.id !== task.id),
      ].slice(0, 12);
      saveRecent(next);
      return next;
    });
  }, []);

  useEffect(() => {
    let cancelled = false;
    async function checkHealth() {
      try {
        await api.health();
        if (!cancelled) setHealth("online");
      } catch {
        if (!cancelled) setHealth("offline");
      }
    }
    void checkHealth();
    const timer = window.setInterval(checkHealth, 15000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, []);

  useEffect(() => {
    if (!selectedTaskId) return;
    const taskId = selectedTaskId;
    let cancelled = false;
    let timer: number | undefined;

    async function load() {
      setLoading(true);
      try {
        const taskDetail = await api.getIncident(taskId);
        const active = isActiveStatus(taskDetail.task.status);
        const [reportData, evidenceData, executionData, eventData] = await Promise.all([
          active ? Promise.resolve(null) : api.getReport(taskId),
          api.getEvidence(taskId),
          api.getExecutions(taskId),
          api.getEvents(taskId),
        ]);
        if (cancelled) return;
        setDetail(taskDetail);
        setReport(reportData);
        setEvidence(evidenceData);
        setExecutions(executionData);
        setEvents(eventData);
        setError(null);
        rememberTask(taskDetail.task);
        if (isActiveStatus(taskDetail.task.status)) {
          timer = window.setTimeout(() => {
            void load();
          }, 2500);
        }
      } catch (err) {
        if (!cancelled) setError(errorMessage(err, "加载任务失败"));
      } finally {
        if (!cancelled) setLoading(false);
      }
    }

    void load();
    return () => {
      cancelled = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [selectedTaskId, refreshTick, rememberTask]);

  function selectTask(taskId: string | null) {
    setDetail(null);
    setReport(null);
    setEvidence([]);
    setExecutions([]);
    setEvents([]);
    setError(null);
    setSelectedTaskId(taskId);
  }

  function handleLookupSubmit(event: FormEvent) {
    event.preventDefault();
    const taskId = lookupId.trim();
    if (!taskId) return;
    selectTask(taskId);
    setLookupId("");
  }

  async function handleCancel() {
    if (!selectedTaskId) return;
    setCancelPending(true);
    setError(null);
    try {
      await api.cancelIncident(selectedTaskId);
      setRefreshTick((tick) => tick + 1);
    } catch (err) {
      setError(errorMessage(err, "取消任务失败"));
    } finally {
      setCancelPending(false);
    }
  }

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark" aria-hidden="true">
            <svg width="22" height="22" viewBox="0 0 24 24" fill="none">
              <path d="M12 3 4.5 7.2v8.1L12 19.5l7.5-4.2V7.2L12 3Z" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" />
              <path d="M8.2 12.2h2.2l1.2-2.7 1.5 5 1.1-2.3h1.6" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </div>
          <div>
            <strong>SpringOps</strong>
            <span>Fault Investigation Console</span>
          </div>
        </div>

        <button type="button" className="new-task-button" onClick={() => selectTask(null)}>
          <span>新建调查</span>
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
            <path d="M12 5v14M5 12h14" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
          </svg>
        </button>

        <form className="lookup-form" onSubmit={handleLookupSubmit}>
          <label htmlFor="lookup-task">打开已有任务</label>
          <div className="lookup-input">
            <input
              id="lookup-task"
              value={lookupId}
              onChange={(event) => setLookupId(event.target.value)}
              placeholder="task_xxxxxxxxxxxx"
              autoComplete="off"
            />
            <button type="submit" aria-label="打开任务">
              →
            </button>
          </div>
        </form>

        <div className="sidebar-section-head">
          <span>最近任务</span>
          <span className="count-badge">{recent.length}</span>
        </div>

        <nav className="recent-list" aria-label="最近任务">
          {recent.length === 0 ? (
            <p className="recent-empty">还没有最近任务，从一次新的调查开始。</p>
          ) : (
            recent.map((item) => (
              <button
                key={item.id}
                type="button"
                className={`recent-item ${selectedTaskId === item.id ? "recent-item--active" : ""}`}
                onClick={() => selectTask(item.id)}
              >
                <div className="recent-item__top">
                  <span className="recent-service">{item.service}</span>
                  <StatusBadge value={item.status} kind="task" />
                </div>
                <p>{item.symptom}</p>
                <span className="mono recent-id">{item.id}</span>
              </button>
            ))
          )}
        </nav>

        <div className="sidebar-footer">
          <span className={`health-dot health-dot--${health}`} />
          <div>
            <strong>
              {health === "online" ? "API 在线" : health === "offline" ? "API 离线" : "检查连接中"}
            </strong>
            <span>FastAPI · 127.0.0.1:8000</span>
          </div>
        </div>
      </aside>

      <main className="main">
        {!selectedTaskId ? (
          <HomeView onCreated={selectTask} />
        ) : detail ? (
          <TaskWorkspace
            key={detail.task.id}
            detail={detail}
            report={report}
            evidence={evidence}
            executions={executions}
            events={events}
            loading={loading}
            error={error}
            cancelPending={cancelPending}
            onCancel={handleCancel}
            onRefresh={() => setRefreshTick((tick) => tick + 1)}
          />
        ) : error ? (
          <div className="panel load-state">
            <span className="kicker">LOAD FAILED</span>
            <h2>任务加载失败</h2>
            <p>{error}</p>
            <div className="load-state__actions">
              <button type="button" className="primary-button" onClick={() => setRefreshTick((tick) => tick + 1)}>
                重试
              </button>
              <button type="button" className="ghost-button" onClick={() => selectTask(null)}>
                返回首页
              </button>
            </div>
          </div>
        ) : (
          <div className="panel load-state">
            <span className="spinner spinner--large" />
            <h2>正在载入任务…</h2>
            <p className="muted mono">{selectedTaskId}</p>
          </div>
        )}
      </main>
    </div>
  );
}
