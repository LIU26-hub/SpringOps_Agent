"""评估指标（文档 13.3）：把一次调查结果和案例的预期答案对比，算成分数。

每个指标回答一个问题：
  structure_ok       报告是不是通过校验了？（Task Success Rate 的分子）
  root_cause_hit     根因说法的文字有没有命中预期关键词？
  evidence_coverage  关键预期证据被报告引用了几成？
  forbidden_conclusion_hit  报告采信的说法有没有命中案例的禁止结论？（负向指标）
  tool_calls/tokens  这次调查花了多少代价？
纯函数，不连库、不调模型，方便单测和复用。
"""

import json
from dataclasses import dataclass

from app.agent.investigator import InvestigationResult
from app.domain.report import Verdict
from app.evaluation.datasets.cases import EvalCase


@dataclass
class CaseMetrics:
    case_id: str
    structure_ok: bool
    root_cause_hit: bool | None      # None = 没产出报告，无从判断
    root_cause_id: str | None
    root_cause_claim: str            # 模型选中的根因说法原文，用于人工复核命中与否
    evidence_coverage: float         # 0~1
    tool_calls: int
    rounds: int
    tokens: int
    stopped_by: str
    duration_ms: int
    forbidden_conclusion_hit: bool = False
    forbidden_conclusion_matches: tuple[str, ...] = ()


def _contains_any(text: str, terms: tuple[str, ...]) -> bool:
    low = text.lower()
    return any(t.lower() in low for t in terms)


def _final_evidence_observations(result: InvestigationResult) -> list[str]:
    """从对话里最后一条模型回复中取出报告 JSON 的 evidence.observation 原文。"""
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
            return [
                str(e.get("observation", ""))
                for e in (obj.get("evidence") or [])
                if isinstance(e, dict)
            ]
    return []


def _root_cause_claim(result: InvestigationResult) -> tuple[str | None, str]:
    if result.report is None or result.report.root_cause_id is None:
        return (result.report.root_cause_id if result.report else None), ""
    rid = result.report.root_cause_id
    claim = next((c for c in result.report.candidate_claims if c.claim_id == rid), None)
    return rid, claim.text if claim is not None else ""


def _root_cause_hit(case: EvalCase, result: InvestigationResult) -> bool | None:
    if result.report is None:
        return None
    _, claim_text = _root_cause_claim(result)
    if not claim_text:
        return False
    return _contains_any(claim_text, case.expected_root_cause_terms)


def _evidence_coverage(case: EvalCase, result: InvestigationResult) -> float:
    if result.report is None or not case.expected_evidence_terms:
        return 0.0
    observations = _final_evidence_observations(result)
    hit = sum(
        1 for term in case.expected_evidence_terms
        if any(term.lower() in obs.lower() for obs in observations)
    )
    return hit / len(case.expected_evidence_terms)


def _forbidden_conclusion_matches(
    case: EvalCase, result: InvestigationResult
) -> tuple[str, ...]:
    """报告采信的说法是否包含案例禁止的结论。

    只看 accept 的 finding（含 root_cause），不看被否掉的说法、evidence 原文和 rationale，
    避免模型在“排除某方向”的说明里提到这些词时被误伤。
    """
    report = result.report
    if report is None or not case.forbidden_conclusions:
        return ()
    accepted = {f.claim_id for f in report.findings if f.verdict is Verdict.ACCEPT}
    texts = [c.text for c in report.candidate_claims if c.claim_id in accepted]
    if report.root_cause_id:
        root = next(
            (c.text for c in report.candidate_claims if c.claim_id == report.root_cause_id),
            None,
        )
        if root and root not in texts:
            texts.append(root)
    return tuple(
        term for term in case.forbidden_conclusions
        if any(term.lower() in text.lower() for text in texts)
    )


def score_case(case: EvalCase, result: InvestigationResult, duration_ms: int = 0) -> CaseMetrics:
    rid, claim_text = _root_cause_claim(result)
    forbidden_matches = _forbidden_conclusion_matches(case, result)
    return CaseMetrics(
        case_id=case.case_id,
        structure_ok=result.report is not None,
        root_cause_hit=_root_cause_hit(case, result),
        root_cause_id=rid,
        root_cause_claim=claim_text,
        evidence_coverage=_evidence_coverage(case, result),
        tool_calls=len(result.execution_records),
        rounds=result.rounds,
        tokens=result.total_tokens,
        stopped_by=result.stopped_by,
        duration_ms=duration_ms,
        forbidden_conclusion_hit=bool(forbidden_matches),
        forbidden_conclusion_matches=forbidden_matches,
    )


def summarize(rows: list[CaseMetrics]) -> dict[str, float | int]:
    """把多个案例的结果汇总成一组总指标；没产出报告算失败，不跳过。"""
    total = len(rows)
    if total == 0:
        return {"cases": 0}
    hits = sum(1 for r in rows if r.root_cause_hit is True)
    return {
        "cases": total,
        "task_success_rate": round(sum(r.structure_ok for r in rows) / total, 3),
        "root_cause_accuracy": round(hits / total, 3),
        "evidence_coverage": round(sum(r.evidence_coverage for r in rows) / total, 3),
        "forbidden_conclusion_rate": round(
            sum(r.forbidden_conclusion_hit for r in rows) / total, 3
        ),
        "avg_tool_calls": round(sum(r.tool_calls for r in rows) / total, 2),
        "avg_rounds": round(sum(r.rounds for r in rows) / total, 2),
        "avg_tokens": round(sum(r.tokens for r in rows) / total, 1),
        "avg_duration_ms": round(sum(r.duration_ms for r in rows) / total, 1),
    }
