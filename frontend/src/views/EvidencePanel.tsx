import type { EvidenceItem } from "../types";
import { EmptyState, EvidenceCard } from "../ui";

export function EvidencePanel({ evidence }: { evidence: EvidenceItem[] }) {
  if (evidence.length === 0) {
    return (
      <div className="panel">
        <EmptyState
          title="暂无证据记录"
          description="调查仍在进行，或者本次任务没有产出可引用的证据。"
        />
      </div>
    );
  }

  return (
    <div className="stack">
      <div className="list-summary">
        <span>
          共 <strong>{evidence.length}</strong> 条证据，按报告引用顺序排列。
        </span>
      </div>
      <div className="evidence-list">
        {evidence.map((item) => (
          <EvidenceCard key={item.evidence_id} item={item} />
        ))}
      </div>
    </div>
  );
}
