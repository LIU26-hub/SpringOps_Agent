import type { TaskEvent } from "../types";
import { EmptyState, StatusBadge, formatReportPayload, formatTime } from "../ui";

const EVENT_LABELS: Record<string, string> = {
  status_changed: "任务状态变化",
  report_saved: "诊断报告已保存",
};

export function EventsPanel({ events }: { events: TaskEvent[] }) {
  if (events.length === 0) {
    return (
      <div className="panel">
        <EmptyState
          title="暂无任务事件"
          description="任务状态变化和审计事件会按时间顺序出现在这里。"
        />
      </div>
    );
  }

  return (
    <div className="stack">
      <div className="list-summary">
        <span>
          共 <strong>{events.length}</strong> 条事件，按发生顺序排列。
        </span>
      </div>
      <ol className="event-timeline">
        {events.map((event) => (
          <li key={event.id} className="event-item">
            <span className={`event-marker event-marker--${event.event_type}`} />
            <div className="event-card">
              <div className="event-card__head">
                <div>
                  <span className="kicker">{event.event_type}</span>
                  <h4>{EVENT_LABELS[event.event_type] ?? event.event_type}</h4>
                </div>
                <time className="mono muted">{formatTime(event.created_at)}</time>
              </div>
              {event.from_status || event.to_status ? (
                <div className="event-transition">
                  {event.from_status ? (
                    <StatusBadge value={event.from_status} kind="task" />
                  ) : (
                    <span className="muted">开始</span>
                  )}
                  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                    <path d="M5 12h14M13 6l6 6-6 6" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" />
                  </svg>
                  {event.to_status && <StatusBadge value={event.to_status} kind="task" />}
                </div>
              ) : null}
              {event.payload && Object.keys(event.payload).length > 0 && (
                <details className="event-details">
                  <summary>查看事件详情</summary>
                  <pre>{formatReportPayload(event.payload)}</pre>
                </details>
              )}
            </div>
          </li>
        ))}
      </ol>
    </div>
  );
}
