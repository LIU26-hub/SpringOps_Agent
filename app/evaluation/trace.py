"""评估 trace：把一次调查的候选说法、裁决、证据和工具调用整理成可读结构。

失败案例只看分数看不出原因：是没查数据、查了但没下结论，还是报告被校验打回。
trace 把当次调查的中间结果留下来，供人工复盘和后续调提示词。
"""

import json
from typing import Any

from app.agent.investigator import InvestigationResult


def _final_report_obj(result: InvestigationResult) -> dict[str, Any]:
    for msg in reversed(result.messages):
        if msg.get("role") != "assistant":
            continue
        content = msg.get("content")
        if not isinstance(content, str) or "{" not in content:
            continue
        text = content.strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[1] if "\n" in text else ""
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
        try:
            obj = json.loads(text.strip())
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(obj, dict) and "evidence" in obj:
            return obj
    return {}


def build_trace(result: InvestigationResult) -> dict[str, Any]:
    report = result.report
    report_obj = _final_report_obj(result)
    return {
        "stopped_by": result.stopped_by,
        "errors": list(result.errors),
        "repairs": result.repairs,
        "repair_log": [list(errs) for errs in result.repair_log],
        "continuations": result.continuations,
        "open_history": [list(ids) for ids in result.open_history],
        "claims": [{"claim_id": c.claim_id, "text": c.text} for c in result.claims],
        "root_cause_id": report.root_cause_id if report else None,
        "open_claim_ids": list(report.open_claim_ids) if report else [],
        "findings": [
            {
                "claim_id": f.claim_id,
                "verdict": f.verdict.value,
                "evidence_ids": list(f.evidence_ids),
                "confidence": f.confidence.value,
                "rationale": f.rationale,
            }
            for f in (report.findings if report else ())
        ],
        "evidence": [
            {
                "evidence_id": e.get("evidence_id"),
                "source": e.get("source"),
                "observation": e.get("observation"),
                "claim_id": e.get("claim_id"),
                "stance": e.get("stance"),
            }
            for e in (report_obj.get("evidence") or [])
            if isinstance(e, dict)
        ],
        "tool_calls": [
            {
                "execution_id": r.execution_id,
                "tool": r.tool_name,
                "arguments": r.arguments,
                "status": r.status.value,
                "error_code": r.error_code.value if r.error_code else None,
                "message": r.message,
            }
            for r in result.execution_records
        ],
    }
