"""评估集与打分逻辑的离线测试：假模型跑真实 runner，验证指标口径。"""

import json

from app.agent.llm_client import LLMResponse, ToolCall
from app.evaluation.datasets.cases import CASES
from app.evaluation.metrics import summarize
from app.evaluation.runner import build_investigator, run_case, run_suite
from app.tools.base import METRIC_NAMES


def text(content: str) -> LLMResponse:
    return LLMResponse(content=content, tool_calls=[], finish_reason="stop",
                       model="fake", usage={"total_tokens": 50},
                       raw_message={"role": "assistant", "content": content})


def tool_call(name: str, arguments: dict) -> LLMResponse:
    args = json.dumps(arguments, ensure_ascii=False)
    return LLMResponse(
        content="", tool_calls=[ToolCall(id="call_1", name=name, arguments=args)],
        finish_reason="tool_calls", model="fake", usage={"total_tokens": 50},
        raw_message={"role": "assistant", "content": "", "tool_calls": [{
            "id": "call_1", "type": "function",
            "function": {"name": name, "arguments": args},
        }]},
    )


class ScriptedClient:
    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)

    async def complete(self, messages, tools=None) -> LLMResponse:
        return self._responses.pop(0)


def scripted_report(case, claim: str, observation: str) -> list[LLMResponse]:
    """一段最简单的模型脚本：列 1 条说法 -> 调一次日志工具 -> 交一份合格报告。"""
    claims = json.dumps({"claims": [claim]}, ensure_ascii=False)
    report = json.dumps({
        "evidence": [{"evidence_id": "E1", "source": "query_logs",
                      "observation": observation, "claim_id": "C1",
                      "stance": "supports"}],
        "findings": [{"claim_id": "C1", "verdict": "accept", "evidence_ids": ["E1"],
                      "confidence": "high", "rationale": ""}],
        "root_cause_id": "C1",
        "open_claim_ids": [],
    }, ensure_ascii=False)
    return [text(claims), tool_call("query_logs", {"service": case.service}),
            text(report)]


def test_cases_are_well_formed():
    assert 10 <= len(CASES) <= 15
    assert len({c.case_id for c in CASES}) == len(CASES)
    for case in CASES:
        assert case.symptom and case.expected_root_cause_terms
        assert case.expected_evidence_terms
        assert case.forbidden_conclusions, f"{case.case_id}: 缺少禁止结论"
        for bad in case.forbidden_conclusions:
            low = bad.lower()
            assert not any(
                term.lower() in low or low in term.lower()
                for term in case.expected_root_cause_terms
            ), f"{case.case_id}: 禁止结论 {bad!r} 与预期根因词重叠"
        assert (case.service, "error_rate") in case.metrics or any(
            s == case.service for s, _ in case.metrics)
        assert case.logs.get(case.service)
        for _, metric in case.metrics:
            assert metric in METRIC_NAMES, f"{case.case_id}: 指标 {metric} 不在工具白名单"
    assert any(c.deployments for c in CASES), "至少要有部署回归类案例"
    assert any(c.git_changes for c in CASES), "部署回归类案例应带代码提交记录"


def test_every_case_expected_evidence_appears_in_its_dataset():
    for case in CASES:
        corpus = " ".join(
            [str(e.get("message", "")) for entries in case.logs.values() for e in entries]
            + [str(d.get("summary", "")) for entries in case.deployments.values() for d in entries]
            + [str(g.get("message", "")) for entries in case.git_changes.values() for g in entries]
        ).lower()
        for term in case.expected_evidence_terms:
            assert term.lower() in corpus, f"{case.case_id}: 预期证据 {term!r} 在数据里找不到"


async def test_poison_message_case_accepts_paraphrased_root_cause():
    case = next(c for c in CASES if c.case_id == "mq_poison_message")
    row = await run_case(case, ScriptedClient(scripted_report(
        case,
        "消费者处理单条消息时发生未捕获异常并进入无限重试循环，同一条消息反复投递占满消费能力",
        "MessageProcessingException: invalid JSON payload, retried 50000 times",
    )))
    assert row.root_cause_hit is True
    assert row.evidence_coverage == 1.0


async def test_run_case_scores_hit_with_full_evidence_coverage():
    case = CASES[0]
    client = ScriptedClient(scripted_report(
        case, "根因是 Redis 不可达",
        "10:08 Unable to connect to redis: Connection refused",
    ))

    row = await run_case(case, client)

    assert row.structure_ok is True
    assert row.root_cause_hit is True
    assert row.root_cause_id == "C1"
    assert row.root_cause_claim == "根因是 Redis 不可达"
    assert row.evidence_coverage == 1.0
    assert row.forbidden_conclusion_hit is False
    assert row.forbidden_conclusion_matches == ()
    assert row.tool_calls == 1
    assert row.tokens == 150                        # 3 次模型调用 * 50
    assert row.stopped_by == "validated"
    assert row.rounds >= 2
    assert row.duration_ms >= 0


async def test_wrong_root_cause_and_partial_evidence_are_scored_fairly():
    wrong = CASES[0]
    row = await run_case(wrong, ScriptedClient(scripted_report(
        wrong, "根因是数据库慢查询", "slow query took 1.9s",
    )))
    assert row.structure_ok is True
    assert row.root_cause_hit is False
    assert row.evidence_coverage == 0.0

    # db_slow_query 有两个关键证据词：命中一个算 0.5
    partial = CASES[1]
    row2 = await run_case(partial, ScriptedClient(scripted_report(
        partial, "数据库慢查询导致支付延迟", "slow query took 1.9s",
    )))
    assert row2.root_cause_hit is True
    assert row2.evidence_coverage == 0.5


async def test_no_report_counts_as_failure_not_skipped():
    case = CASES[0]
    row = await run_case(case, ScriptedClient([text("这不是 JSON")]))

    assert row.structure_ok is False
    assert row.root_cause_hit is None
    assert row.root_cause_id is None
    assert row.root_cause_claim == ""
    assert row.evidence_coverage == 0.0
    assert row.tool_calls == 0
    assert row.stopped_by == "claims_failed"
    assert row.forbidden_conclusion_hit is False
    summary = summarize([row])
    assert summary["task_success_rate"] == 0.0
    assert summary["root_cause_accuracy"] == 0.0
    assert summary["forbidden_conclusion_rate"] == 0.0


async def test_run_suite_aggregates_metrics_across_cases():
    clients = iter([
        ScriptedClient(scripted_report(
            CASES[0], "根因是 Redis 不可达", "redis: Connection refused")),
        ScriptedClient(scripted_report(
            CASES[1], "数据库慢查询导致支付延迟", "slow query took 1.9s")),
    ])
    rows = await run_suite([CASES[0], CASES[1]], lambda: next(clients))

    summary = summarize(rows)
    assert summary["cases"] == 2
    assert summary["task_success_rate"] == 1.0
    assert summary["root_cause_accuracy"] == 1.0
    assert summary["evidence_coverage"] == 0.75      # (1.0 + 0.5) / 2
    assert summary["forbidden_conclusion_rate"] == 0.0
    assert summary["avg_tool_calls"] == 1.0
    assert summary["avg_tokens"] == 150.0
    assert summarize([]) == {"cases": 0}


async def test_forbidden_conclusion_hit_is_flagged_and_aggregated():
    """采信了禁止结论 -> 单案例标记命中，汇总负向指标上升。"""
    case = next(c for c in CASES if c.case_id == "high_latency_thread_pool")
    forbidden = case.forbidden_conclusions[0]
    row = await run_case(case, ScriptedClient(scripted_report(
        case, f"根因是{forbidden}导致请求超时",
        "RejectedExecutionException thread pool",
    )))

    assert row.structure_ok is True
    assert row.root_cause_hit is False
    assert row.forbidden_conclusion_hit is True
    assert row.forbidden_conclusion_matches == (forbidden,)
    summary = summarize([row])
    assert summary["forbidden_conclusion_rate"] == 1.0


async def test_forbidden_term_in_rejected_claim_and_rationale_is_not_penalized():
    """只在被否掉的说法或 rationale 里提到禁止词，不算采信禁止结论。"""
    case = next(c for c in CASES if c.case_id == "high_latency_thread_pool")
    forbidden = case.forbidden_conclusions[0]
    claims = json.dumps(
        {"claims": ["Tomcat 线程池被慢请求占满", f"{forbidden}导致请求变慢"]},
        ensure_ascii=False,
    )
    report = json.dumps({
        "evidence": [
            {"evidence_id": "E1", "source": "query_logs",
             "observation": "RejectedExecutionException thread pool",
             "claim_id": "C1", "stance": "supports"},
            {"evidence_id": "E2", "source": "query_logs",
             "observation": "no db pool evidence",
             "claim_id": "C2", "stance": "refutes"},
        ],
        "findings": [
            {"claim_id": "C1", "verdict": "accept", "evidence_ids": ["E1"],
             "confidence": "high", "rationale": f"不是{forbidden}"},
            {"claim_id": "C2", "verdict": "reject", "evidence_ids": ["E2"],
             "confidence": "medium", "rationale": ""},
        ],
        "root_cause_id": "C1",
        "open_claim_ids": [],
    }, ensure_ascii=False)
    row = await run_case(case, ScriptedClient([text(claims), text(report)]))

    assert row.structure_ok is True
    assert row.root_cause_hit is True
    assert row.forbidden_conclusion_hit is False
    assert row.forbidden_conclusion_matches == ()
    assert summarize([row])["forbidden_conclusion_rate"] == 0.0


def test_build_investigator_uses_case_specific_dataset():
    investigator = build_investigator(CASES[0], ScriptedClient([]))
    metrics_tool = investigator.registry.lookup("query_metrics")
    logs_tool = investigator.registry.lookup("query_logs")
    deployments_tool = investigator.registry.lookup("query_deployments")
    git_tool = investigator.registry.lookup("query_git_changes")
    assert metrics_tool.dataset == CASES[0].metrics
    assert logs_tool.dataset == CASES[0].logs
    assert deployments_tool.dataset == {CASES[0].service: []}
    assert git_tool.dataset == {CASES[0].service: []}
    assert investigator.policy.allowed_tools == {
        "query_metrics", "query_logs", "query_deployments", "query_git_changes"}


def test_deployment_regression_case_mounts_change_records():
    case = next(c for c in CASES if c.case_id == "deploy_regression_order")
    investigator = build_investigator(case, ScriptedClient([]))
    assert investigator.registry.lookup("query_deployments").dataset == case.deployments
    assert investigator.registry.lookup("query_git_changes").dataset == case.git_changes
