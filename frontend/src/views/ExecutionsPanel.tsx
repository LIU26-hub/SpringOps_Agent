import type { ToolExecution } from "../types";
import {
  EmptyState,
  StatusBadge,
  formatDuration,
  formatTime,
  prettyJson,
} from "../ui";

export function ExecutionsPanel({ executions }: { executions: ToolExecution[] }) {
  if (executions.length === 0) {
    return (
      <div className="panel">
        <EmptyState
          title="还没有工具执行记录"
          description="Agent 决定调用工具后，每次调用都会在这里留下完整轨迹。"
        />
      </div>
    );
  }

  return (
    <div className="stack">
      <div className="list-summary">
        <span>
          共 <strong>{executions.length}</strong> 次工具调用。
        </span>
      </div>
      <div className="execution-list">
        {executions.map((item) => (
          <article key={item.execution_id} className="execution-card">
            <div className="execution-card__head">
              <div className="execution-card__title">
                <span className="mono muted">{item.execution_id}</span>
                <h3 className="mono">{item.tool_name}</h3>
              </div>
              <div className="execution-card__badges">
                {item.attempt > 1 && <span className="attempt-chip">第 {item.attempt} 次尝试</span>}
                <StatusBadge value={item.status} kind="execution" />
              </div>
            </div>

            <div className="execution-card__meta">
              <span>
                耗时 <strong className="mono">{formatDuration(item.duration_ms)}</strong>
              </span>
              <span>
                开始 <time className="mono">{formatTime(item.started_at)}</time>
              </span>
              <span>
                结束 <time className="mono">{formatTime(item.finished_at)}</time>
              </span>
              {item.error_code && (
                <span className="error-code mono">错误码 {item.error_code}</span>
              )}
            </div>

            {item.message && <p className="execution-card__message">{item.message}</p>}

            <details className="execution-details">
              <summary>查看输入参数与输出摘要</summary>
              <div className="execution-details__grid">
                <div>
                  <span className="detail-label">输入参数</span>
                  <pre>{prettyJson(item.input_json)}</pre>
                </div>
                <div>
                  <span className="detail-label">输出摘要</span>
                  <pre>{prettyJson(item.output_json)}</pre>
                </div>
              </div>
            </details>
          </article>
        ))}
      </div>
    </div>
  );
}
