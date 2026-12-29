"""三段式调查的离线测试。

用脚本化假客户端代替真模型：它按顺序吐出预设的回复，
并且能断言"模型实际看到了什么" —— 真模型脚本做不到这一点。
"""

import asyncio
import json

from app.agent.investigator import CLAIMS_PROMPT, Investigator, _strip_fence
from app.agent.llm_client import LLMResponse, ToolCall
from app.harness.budget import ExecutionBudget
from app.harness.task_control import TaskControl
from app.harness.tool_registry import ToolRegistry
from app.tools.mock_log_tool import MockLogTool

CLAIMS_JSON = json.dumps(
    {"claims": ["根因是 Redis 不可达", "根因是慢查询拖垮了请求"]}, ensure_ascii=False
)

GOOD_REPORT = {
    "evidence": [
        {"evidence_id": "E1", "source": "query_logs",
         "observation": "10:08 connection refused to redis:6379",
         "claim_id": "C1", "stance": "supports"},
        {"evidence_id": "E2", "source": "query_metrics",
         "observation": "p95_latency_ms 180 -> 210",
         "claim_id": "C2", "stance": "refutes"},
        {"evidence_id": "E3", "source": "query_logs",
         "observation": "10:09 slow query took 1.9s",
         "claim_id": "C2", "stance": "supports"},
    ],
    "findings": [
        {"claim_id": "C1", "verdict": "accept", "evidence_ids": ["E1"],
         "confidence": "medium", "rationale": ""},
        {"claim_id": "C2", "verdict": "accept", "evidence_ids": ["E3", "E2"],
         "confidence": "low", "rationale": "p95 没涨说明慢查询不是主因"},
    ],
    "root_cause_id": "C1",
    "open_claim_ids": [],
}


# 第一份报告把 C2 列为待定（只交代了 C1），等续跑补齐
OPEN_REPORT = {
    "evidence": [
        {"evidence_id": "E1", "source": "query_logs",
         "observation": "10:08 connection refused to redis:6379",
         "claim_id": "C1", "stance": "supports"},
    ],
    "findings": [
        {"claim_id": "C1", "verdict": "accept", "evidence_ids": ["E1"],
         "confidence": "medium", "rationale": ""},
    ],
    "root_cause_id": "C1",
    "open_claim_ids": ["C2"],
}

# 续跑查完 C2 后的完整报告
RESOLVED_REPORT = {
    "evidence": [
        {"evidence_id": "E1", "source": "query_logs",
         "observation": "10:08 connection refused to redis:6379",
         "claim_id": "C1", "stance": "supports"},
        {"evidence_id": "E2", "source": "query_metrics",
         "observation": "p95_latency_ms 180 -> 210",
         "claim_id": "C2", "stance": "refutes"},
    ],
    "findings": [
        {"claim_id": "C1", "verdict": "accept", "evidence_ids": ["E1"],
         "confidence": "medium", "rationale": ""},
        {"claim_id": "C2", "verdict": "reject", "evidence_ids": ["E2"],
         "confidence": "high", "rationale": "p95 只从 180 升到 210，没有延迟暴涨"},
    ],
    "root_cause_id": "C1",
    "open_claim_ids": [],
}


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
    """按脚本一条条吐出回复；每次调用都记下模型当时看到的 messages 快照。"""

    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.seen: list[tuple[list, object]] = []

    async def complete(self, messages, tools=None) -> LLMResponse:
        self.seen.append((list(messages), tools))
        if not self._responses:
            raise AssertionError("脚本已用完，模型不应再被调用（说明多花了一次钱）")
        return self._responses.pop(0)


class CancellingClient(ScriptedClient):
    """第 N 次被调用时，模拟用户点了取消。"""

    def __init__(self, responses: list[LLMResponse], control: TaskControl,
                 cancel_at_call: int) -> None:
        super().__init__(responses)
        self._control = control
        self._cancel_at_call = cancel_at_call

    async def complete(self, messages, tools=None) -> LLMResponse:
        if len(self.seen) == self._cancel_at_call:
            self._control.cancel()
        return await super().complete(messages, tools)


class SlowScriptedClient(ScriptedClient):
    """每次回复前先磨蹭一会儿，用来触发任务级超时。"""

    async def complete(self, messages, tools=None) -> LLMResponse:
        await asyncio.sleep(0.05)
        return await super().complete(messages, tools)


def make_investigator(responses, control: TaskControl | None = None, client=None,
                      **budget) -> tuple[Investigator, ScriptedClient]:
    reg = ToolRegistry()
    reg.register(MockLogTool(dataset={"order-service": [
        {"ts": "10:08", "level": "ERROR", "message": "connection refused to redis:6379"},
    ]}))
    client = client or ScriptedClient(responses)
    limits = {"max_rounds": 10, "max_tool_calls": 100, "max_calls_per_tool": 100,
              "max_total_tokens": 10 ** 9}
    limits.update(budget)
    inv = Investigator(client=client, registry=reg, budget=ExecutionBudget(**limits),
                       control=control)
    return inv, client


async def test_valid_report_passes_without_any_repair():
    inv, client = make_investigator([
        text(CLAIMS_JSON),                                   # 第 1 段：列候选说法
        tool_call("query_logs", {"service": "order-service"}),  # 第 2 段：调工具
        text(json.dumps(GOOD_REPORT, ensure_ascii=False)),    # 第 3 段：交报告
    ])
    result = await inv.run("order-service 5xx 升高")

    assert result.stopped_by == "validated"
    assert result.repairs == 0
    assert result.report is not None
    assert result.report.root_cause_id == "C1"
    assert [c.claim_id for c in result.claims] == ["C1", "C2"]
    # 第 1 段不给工具（不许先查再编清单），第 2 段才给
    assert client.seen[0][1] is None
    assert client.seen[1][1] is not None


async def test_report_parses_extended_fields_and_evidence_metadata():
    report = json.loads(json.dumps(GOOD_REPORT, ensure_ascii=False))
    report["evidence"][0].update({
        "query": "service=order-service, level=ERROR",
        "time_range": "10:00-10:10",
        "raw_ref": "exec_0001",
    })
    report["timeline"] = [{"ts": "10:08", "event": "connection refused to redis"}]
    report["recommendations"] = [{
        "action": "检查 Redis 连接", "expected_effect": "恢复缓存访问",
        "risk": "低", "rollback": "回滚配置",
    }]
    report["limitations"] = ["未采集到网络层指标"]

    inv, _ = make_investigator([
        text(CLAIMS_JSON),
        text(json.dumps(report, ensure_ascii=False)),
    ])
    result = await inv.run("order-service 5xx 升高")

    assert result.stopped_by == "validated"
    assert result.report is not None
    assert result.report.evidence[0].query == "service=order-service, level=ERROR"
    assert result.report.evidence[0].time_range == "10:00-10:10"
    assert result.report.evidence[0].raw_ref == "exec_0001"
    assert result.report.timeline == (
        {"ts": "10:08", "event": "connection refused to redis"},
    )
    assert result.report.recommendations[0]["action"] == "检查 Redis 连接"
    assert result.report.recommendations[0]["rollback"] == "回滚配置"
    assert result.report.limitations == ("未采集到网络层指标",)


async def test_model_is_told_target_service_in_question():
    """模型必须知道目标服务名 —— 否则它会猜服务名，把预算烧在 NO_DATA 上。"""
    inv, client = make_investigator([
        text(CLAIMS_JSON),
        text(json.dumps(GOOD_REPORT, ensure_ascii=False)),
    ])
    await inv.run("账单任务积压", service="billing-service")

    first_user = client.seen[0][0][1]
    assert first_user["role"] == "user"
    assert "billing-service" in first_user["content"]
    assert "账单任务积压" in first_user["content"]


async def test_non_json_answer_is_fed_back_and_repaired():
    inv, client = make_investigator([
        text(CLAIMS_JSON),
        text("我检查了一下，根因应该是 Redis 连不上。"),        # 不是 JSON
        text(json.dumps(GOOD_REPORT, ensure_ascii=False)),
    ])
    result = await inv.run("order-service 5xx 升高")

    assert result.repairs == 1
    assert result.report is not None
    last_seen = client.seen[2][0][-1]
    assert last_seen["role"] == "user"
    assert "不是合法 JSON" in last_seen["content"]


async def test_hiding_refuting_evidence_gets_caught_and_fixed():
    """核心的失败场景：模型只引对自己有利的证据。

    不筛掉它的话，这份报告读起来比诚实版更有说服力。
    校验器要拦下，并把错误理由原样喂回模型，它才改得对。
    """
    bad = json.loads(json.dumps(GOOD_REPORT, ensure_ascii=False))
    bad["findings"][1]["evidence_ids"] = ["E3"]      # 把反驳 E2 藏了
    bad["findings"][1]["rationale"] = ""

    inv, client = make_investigator([
        text(CLAIMS_JSON),
        text(json.dumps(bad, ensure_ascii=False)),
        text(json.dumps(GOOD_REPORT, ensure_ascii=False)),
    ])
    result = await inv.run("order-service 5xx 升高")

    assert result.repairs == 1
    assert result.report is not None
    backfill = client.seen[2][0][-1]["content"]
    assert "只挑有利证据" in backfill and "E2" in backfill
    # 校验通过后 errors 会清空，但打回的历史必须还在
    assert result.errors == []
    assert len(result.repair_log) == 1
    assert any("只挑有利证据" in e for e in result.repair_log[0])


async def test_repairs_are_bounded():
    """模型死活写不对时，不能无限重试把钱烧光。"""
    inv, client = make_investigator([
        text(CLAIMS_JSON),
        text("{不是 JSON"), text("{不是 JSON"), text("{不是 JSON"),
    ])
    result = await inv.run("order-service 5xx 升高")

    assert result.stopped_by == "max_repairs"
    assert result.repairs == 2
    assert result.report is None
    assert client._responses == []      # 恰好用完，没多发请求


async def test_claims_failure_stops_before_any_tool_call():
    """第 1 段就拿不到清单的话，后面的调查根本不该开始。"""
    inv, client = make_investigator([text("抱歉，我不太确定。")])
    result = await inv.run("order-service 5xx 升高")

    assert result.stopped_by == "claims_failed"
    assert result.report is None
    assert len(client.seen) == 1        # 只问了一次，没去调查


async def test_budget_exhaustion_reports_no_answer_rather_than_bad_json():
    """轮数用完时 outcome.answer 是 None —— 那不是"报告写错了"，不该去重试。"""
    inv, client = make_investigator(
        [text(CLAIMS_JSON), text("{不是 JSON")],   # 只给两条：第 3 次绝不能被调用
        max_rounds=2,
    )
    result = await inv.run("order-service 5xx 升高")

    assert result.stopped_by == "budget_exhausted"
    assert result.report is None


async def test_rejecting_a_claim_with_only_refuting_evidence_passes():
    """真跑撞出来的那次失败：模型把被否掉的说法标成 reject，只有反驳证据。

    这完全合法 —— 本次候选 6 条，被否掉的比被采信的多。
    """
    reject_report = {
        "evidence": [
            {"evidence_id": "E1", "source": "query_logs", "observation": "redis refused",
             "claim_id": "C1", "stance": "supports"},
            {"evidence_id": "E2", "source": "query_metrics", "observation": "p95 180 -> 210",
             "claim_id": "C2", "stance": "refutes"},
        ],
        "findings": [
            {"claim_id": "C1", "verdict": "accept", "evidence_ids": ["E1"],
             "confidence": "medium", "rationale": ""},
            {"claim_id": "C2", "verdict": "reject", "evidence_ids": ["E2"],
             "confidence": "high", "rationale": "p95 没有上涨，排除慢查询"},
        ],
        "root_cause_id": "C1",
        "open_claim_ids": [],
    }
    inv, _ = make_investigator([
        text(CLAIMS_JSON),
        text(json.dumps(reject_report, ensure_ascii=False)),
    ])
    result = await inv.run("order-service 5xx 升高")

    assert result.stopped_by == "validated"
    assert result.repairs == 0
    assert result.report is not None


async def test_open_claim_triggers_continuation_then_resolves():
    """报告通过校验但把 C2 列为待定 -> 续跑一轮，点名 C2 再查，最后把 C2 定性。"""
    inv, client = make_investigator([
        text(CLAIMS_JSON),
        text(json.dumps(OPEN_REPORT, ensure_ascii=False)),
        tool_call("query_logs", {"service": "order-service"}),   # 续跑里还能调工具
        text(json.dumps(RESOLVED_REPORT, ensure_ascii=False)),
    ])
    result = await inv.run("order-service 5xx 升高")

    assert result.stopped_by == "validated"
    assert result.continuations == 1
    assert result.open_history == [("C2",), ()]
    assert result.report is not None and result.report.open_claim_ids == ()
    # 续跑提示点名了待定说法，且是接着原对话问的（模型看得到自己交过的报告）
    prompt = client.seen[2][0][-1]
    assert prompt["role"] == "user"
    assert "C2" in prompt["content"] and "待定" in prompt["content"]
    assert "根因是慢查询拖垮了请求" in prompt["content"]
    assert client.seen[2][1] is not None
    assert any(m.get("role") == "tool" for m in client.seen[3][0])


async def test_open_claim_stays_open_after_continuation_quota_exhausted():
    """续跑一轮后 C2 还是查不清 -> 如实交付待定，不再无限续下去。"""
    inv, client = make_investigator([
        text(CLAIMS_JSON),
        text(json.dumps(OPEN_REPORT, ensure_ascii=False)),
        text(json.dumps(OPEN_REPORT, ensure_ascii=False)),
    ])
    result = await inv.run("order-service 5xx 升高")

    assert result.stopped_by == "open_claims_remain"
    assert result.continuations == 1
    assert result.open_history == [("C2",), ("C2",)]
    assert result.report is not None and result.report.open_claim_ids == ("C2",)
    assert client._responses == []      # 没多发请求


async def test_budget_exhausted_during_continuation_keeps_last_report():
    """预算在续跑时用完 -> 交付上一份通过校验的报告（它诚实标着待定），不能扔掉。"""
    inv, client = make_investigator(
        [text(CLAIMS_JSON), text(json.dumps(OPEN_REPORT, ensure_ascii=False))],
        max_rounds=2,
    )
    result = await inv.run("order-service 5xx 升高")

    assert result.stopped_by == "budget_exhausted"
    assert result.report is not None
    assert result.report.open_claim_ids == ("C2",)
    assert result.open_history == [("C2",)]
    assert len(client.seen) == 2        # 续跑没真的发出请求


async def test_failed_continuation_falls_back_to_last_validated_report():
    """续跑交出的报告死活不合格 -> 沿用上一份通过校验的报告，并把错误留下给人看。"""
    inv, client = make_investigator([
        text(CLAIMS_JSON),
        text(json.dumps(OPEN_REPORT, ensure_ascii=False)),
        text("{不是 JSON"), text("{不是 JSON"), text("{不是 JSON"),
    ])
    result = await inv.run("order-service 5xx 升高")

    assert result.stopped_by == "max_repairs"
    assert result.report is not None
    assert result.report.open_claim_ids == ("C2",)
    assert result.repairs == 2
    assert result.continuations == 1
    assert any("不是合法 JSON" in e for e in result.errors)
    assert len(result.repair_log) == 2
    assert client._responses == []


async def test_cancelled_before_start_never_calls_the_model():
    control = TaskControl()
    control.cancel()
    inv, client = make_investigator([text(CLAIMS_JSON)], control=control)
    result = await inv.run("order-service 5xx 升高")

    assert result.stopped_by == "cancelled"
    assert result.report is None
    assert result.errors == ["任务已被取消"]
    assert client.seen == []            # 一次模型调用都没发


async def test_task_timeout_during_claims_stops_before_investigation():
    control = TaskControl(timeout_seconds=0.02)
    client = SlowScriptedClient([text(CLAIMS_JSON)])
    inv, _ = make_investigator([], control=control, client=client)
    result = await inv.run("order-service 5xx 升高")

    assert result.stopped_by == "timeout"
    assert result.report is None
    assert len(result.claims) == 2                # 已拿到的清单保留
    assert any("总时限" in e for e in result.errors)
    assert len(client.seen) == 1                  # 只调了一次模型（列清单），调查段没开始


async def test_cancel_during_continuation_delivers_last_validated_report():
    """续跑途中被取消 -> 沿用上一份通过校验的报告（它诚实地标着待定），不丢。"""
    control = TaskControl()
    responses = [
        text(CLAIMS_JSON),
        text(json.dumps(OPEN_REPORT, ensure_ascii=False)),
        tool_call("query_logs", {"service": "order-service"}),
    ]
    client = CancellingClient(responses, control, cancel_at_call=2)
    inv, _ = make_investigator([], control=control, client=client)
    result = await inv.run("order-service 5xx 升高")

    assert result.stopped_by == "cancelled"
    assert result.report is not None
    assert result.report.open_claim_ids == ("C2",)
    assert result.continuations == 1
    assert result.open_history == [("C2",)]
    # 取消后那次工具调用没被执行，但留下了 DENIED 记录
    assert result.execution_records[0].status.value == "DENIED"
    assert result.execution_records[0].error_code.value == "TASK_CANCELLED"


def test_claims_prompt_covers_common_fault_mechanisms():
    """候选清单阶段必须提醒模型覆盖各类内部机制，不能只停留在表面现象。"""
    for keyword in (
        "应用代码异常", "未捕获异常", "NullPointerException", "IllegalArgumentException",
        "数据库", "慢查询", "死锁", "连接池耗尽",
        "Redis", "CPU 饱和", "Full GC", "OOM",
        "线程池", "下游依赖", "毒消息", "反序列化", "重试循环",
        "发布与配置变更", "回滚",
        "实例重启", "消息积压",
    ):
        assert keyword in CLAIMS_PROMPT, f"CLAIMS_PROMPT 缺少机制覆盖：{keyword}"


def test_code_fence_is_stripped():
    assert _strip_fence('```json\n{"a": 1}\n```') == '{"a": 1}'
    assert _strip_fence('  {"a": 1}  ') == '{"a": 1}'
