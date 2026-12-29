import type { Report, ToolExecution } from "../types";
import { EmptyState, StatusBadge, formatTime, isActiveStatus } from "../ui";

export function ReportPanel({
  report,
  taskStatus,
  executions,
  onOpenEvidence,
}: {
  report: Report | null;
  taskStatus: string;
  executions: ToolExecution[];
  onOpenEvidence: () => void;
}) {
  if (!report) {
    if (isActiveStatus(taskStatus)) {
      return (
        <div className="panel loading-panel">
          <div className="scan-ring" aria-hidden="true">
            <span />
          </div>
          <span className="kicker">INVESTIGATION IN PROGRESS</span>
          <h2>Agent 正在调查，报告生成后会自动出现</h2>
          <p className="muted">
            已记录 {executions.length} 次工具执行。调查由后台任务运行，页面会自动轮询进度。
          </p>
          <div className="mini-trace">
            {executions.slice(-4).map((item) => (
              <div key={item.execution_id} className="mini-trace__item">
                <span className="mono muted">{item.execution_id}</span>
                <span className="mono">{item.tool_name}</span>
                <StatusBadge value={item.status} kind="execution" />
              </div>
            ))}
          </div>
        </div>
      );
    }
    return (
      <div className="panel">
        <EmptyState
          title="这次任务没有生成诊断报告"
          description={`任务最终状态为 ${taskStatus}。可以到「事件」和「执行轨迹」查看中断原因。`}
        />
      </div>
    );
  }

  const rootHypothesis = report.root_cause_id
    ? report.hypotheses.find((item) => item.claim_id === report.root_cause_id)
    : undefined;
  const rootClaim = report.root_cause_id
    ? report.claims.find((item) => item.claim_id === report.root_cause_id)
    : undefined;
  const rootText = rootHypothesis?.text || rootClaim?.text || "";

  function exportReport() {
    if (!report) return;
    const blob = new Blob([JSON.stringify(report, null, 2)], {
      type: "application/json;charset=utf-8",
    });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `${report.task_id}-report.json`;
    link.click();
    URL.revokeObjectURL(url);
  }

  return (
    <div className="report-panel">
      <div className="report-toolbar">
        <div className="report-toolbar__meta">
          <span className="kicker">DIAGNOSIS REPORT</span>
          <span className="muted">
            stopped_by：<span className="mono">{report.meta?.stopped_by ?? "—"}</span>
          </span>
        </div>
        <button type="button" className="ghost-button" onClick={exportReport}>
          导出 JSON
        </button>
      </div>

      {report.root_cause_id ? (
        <section className="root-cause-card">
          <div className="root-cause-card__top">
            <span className="root-label">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                <circle cx="12" cy="12" r="8" stroke="currentColor" strokeWidth="1.8" />
                <circle cx="12" cy="12" r="3" fill="currentColor" />
              </svg>
              根因判断 · <span className="mono">{report.root_cause_id}</span>
            </span>
            {rootHypothesis?.confidence && (
              <span className="confidence">置信度 {rootHypothesis.confidence}</span>
            )}
          </div>
          <h2>{rootText || "已确认根因"}</h2>
          {rootHypothesis?.rationale && (
            <p className="root-cause-card__rationale">{rootHypothesis.rationale}</p>
          )}
          {rootHypothesis && rootHypothesis.evidence_ids.length > 0 && (
            <div className="evidence-chip-row">
              <span className="muted">引用证据</span>
              {rootHypothesis.evidence_ids.map((id) => (
                <span key={id} className="evidence-chip mono">
                  {id}
                </span>
              ))}
              <button type="button" className="text-button" onClick={onOpenEvidence}>
                查看全部证据 →
              </button>
            </div>
          )}
        </section>
      ) : (
        <section className="root-cause-card root-cause-card--unknown">
          <span className="root-label">根因尚未确认</span>
          <h2>当前证据不足以锁定单一根因</h2>
          <p className="muted">请结合待定假设、证据列表与限制说明判断下一步排查方向。</p>
        </section>
      )}

      <div className="report-grid">
        <div className="report-main">
          <section className="section-block">
            <div className="section-heading">
              <h3>根因假设</h3>
              <span className="count-badge">{report.hypotheses.length}</span>
            </div>
            <div className="hypothesis-list">
              {report.hypotheses.map((item) => (
                <article
                  key={item.claim_id}
                  className={`hypothesis-card hypothesis-card--${item.status}`}
                >
                  <div className="hypothesis-card__head">
                    <span className="mono claim-id">{item.claim_id}</span>
                    <StatusBadge value={item.status} kind="hypothesis" />
                  </div>
                  <h4>{item.text}</h4>
                  {item.rationale && <p className="hypothesis-card__rationale">{item.rationale}</p>}
                  {item.evidence_ids.length > 0 && (
                    <div className="evidence-chip-row evidence-chip-row--small">
                      {item.evidence_ids.map((id) => (
                        <span key={id} className="evidence-chip mono">
                          {id}
                        </span>
                      ))}
                    </div>
                  )}
                </article>
              ))}
            </div>
          </section>

          <section className="section-block">
            <div className="section-heading">
              <h3>处置建议</h3>
              <span className="count-badge">{report.recommendations.length}</span>
            </div>
            {report.recommendations.length === 0 ? (
              <p className="muted">模型未给出额外建议。</p>
            ) : (
              <div className="recommendation-list">
                {report.recommendations.map((item, index) => (
                  <article key={`${index}-${item.action}`} className="recommendation-card">
                    <span className="recommendation-index">{String(index + 1).padStart(2, "0")}</span>
                    <div className="recommendation-body">
                      <h4>{item.action}</h4>
                      <p>{item.expected_effect}</p>
                      <dl className="recommendation-meta">
                        <div>
                          <dt>风险</dt>
                          <dd>{item.risk || "—"}</dd>
                        </div>
                        <div>
                          <dt>回滚</dt>
                          <dd>{item.rollback || "—"}</dd>
                        </div>
                      </dl>
                    </div>
                  </article>
                ))}
              </div>
            )}
          </section>
        </div>

        <aside className="report-side">
          <section className="section-block">
            <div className="section-heading">
              <h3>故障时间线</h3>
              <span className="count-badge">{report.timeline.length}</span>
            </div>
            {report.timeline.length === 0 ? (
              <p className="muted">暂无时间线事件。</p>
            ) : (
              <ol className="timeline">
                {report.timeline.map((item, index) => (
                  <li key={`${index}-${item.ts}`}>
                    <span className="timeline-dot" />
                    <time className="mono">{item.ts}</time>
                    <p>{item.event}</p>
                  </li>
                ))}
              </ol>
            )}
          </section>

          <section className="section-block">
            <div className="section-heading">
              <h3>证据摘要</h3>
              <span className="count-badge">{report.evidence.length}</span>
            </div>
            <div className="evidence-overview">
              {report.evidence.slice(0, 5).map((item) => (
                <div key={item.evidence_id} className="evidence-overview__row">
                  <span className="mono strong">{item.evidence_id}</span>
                  <span className="muted">{item.source}</span>
                  <StatusBadge value={item.stance} kind="stance" />
                </div>
              ))}
            </div>
            {report.evidence.length > 5 && (
              <button type="button" className="text-button" onClick={onOpenEvidence}>
                还有 {report.evidence.length - 5} 条证据 →
              </button>
            )}
          </section>

          <section className="section-block">
            <div className="section-heading">
              <h3>调查限制</h3>
              <span className="count-badge">{report.limitations.length}</span>
            </div>
            {report.limitations.length === 0 ? (
              <p className="muted">未声明额外限制。</p>
            ) : (
              <ul className="limitations">
                {report.limitations.map((item, index) => (
                  <li key={index}>{item}</li>
                ))}
              </ul>
            )}
          </section>

          <section className="section-block report-meta">
            <div className="meta-row">
              <span>报告生成时间</span>
              <time className="mono">{formatTime(report.created_at)}</time>
            </div>
            <div className="meta-row">
              <span>调查轮数</span>
              <span className="mono">{report.meta?.rounds ?? "—"}</span>
            </div>
            <div className="meta-row">
              <span>补充调查</span>
              <span className="mono">{report.meta?.continuations ?? 0}</span>
            </div>
            <div className="meta-row">
              <span>报告修复</span>
              <span className="mono">{report.meta?.repairs ?? 0}</span>
            </div>
          </section>
        </aside>
      </div>
    </div>
  );
}
