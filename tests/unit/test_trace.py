"""评估 trace 的离线测试：保证失败复盘需要的字段都在，且可 JSON 序列化。"""

import json

from app.agent.llm_client import LLMResponse, ToolCall
from app.evaluation.datasets.cases import CASES
from app.evaluation.runner import run_case_with_trace
from app.evaluation.trace import build_trace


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


async def test_build_trace_contains_claims_findings_evidence_and_tools():
    case = CASES[0]
    claim = "根因是 Redis 不可达"
    report = json.dumps({
        "evidence": [{"evidence_id": "E1", "source": "query_logs",
                      "observation": "10:08 Connection refused", "claim_id": "C1",
                      "stance": "supports"}],
        "findings": [{"claim_id": "C1", "verdict": "accept", "evidence_ids": ["E1"],
                      "confidence": "high", "rationale": ""}],
        "root_cause_id": "C1",
        "open_claim_ids": [],
    }, ensure_ascii=False)
    client = ScriptedClient([
        text(json.dumps({"claims": [claim]}, ensure_ascii=False)),
        tool_call("query_logs", {"service": case.service}),
        text(report),
    ])

    metrics, result = await run_case_with_trace(case, client)
    trace = build_trace(result)

    assert metrics.root_cause_hit is True
    assert trace["stopped_by"] == "validated"
    assert trace["root_cause_id"] == "C1"
    assert trace["claims"] == [{"claim_id": "C1", "text": claim}]
    assert trace["findings"][0]["verdict"] == "accept"
    assert trace["findings"][0]["evidence_ids"] == ["E1"]
    assert trace["evidence"][0]["observation"] == "10:08 Connection refused"
    assert trace["tool_calls"][0]["tool"] == "query_logs"
    assert trace["tool_calls"][0]["status"] == "SUCCEEDED"
    json.dumps(trace, ensure_ascii=False)


async def test_build_trace_for_failed_claims_is_serializable():
    metrics, result = await run_case_with_trace(CASES[0], ScriptedClient([text("不是 JSON")]))
    trace = build_trace(result)

    assert metrics.structure_ok is False
    assert trace["stopped_by"] == "claims_failed"
    assert trace["root_cause_id"] is None
    assert trace["findings"] == []
    assert trace["tool_calls"] == []
    json.dumps(trace, ensure_ascii=False)
