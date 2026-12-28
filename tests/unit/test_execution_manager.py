"""PolicyEngine 与 ExecutionManager 的离线测试。

覆盖第 4 周验收的两条：越权工具被拒绝、超时被记录。
还有一条常被漏掉的：被拒和失败的调用同样要留下执行记录 —— 审计不能只记成功。
"""

import asyncio
import json

from app.agent.llm_client import LLMResponse, ToolCall
from app.agent.loop import AgentLoop
from app.domain.enums import ErrorCode, ExecutionStatus, ToolStatus
from app.harness.budget import ExecutionBudget
from app.harness.execution_manager import ExecutionManager
from app.harness.policy_engine import PolicyEngine
from app.harness.tool_registry import ToolRegistry
from app.tools.base import AgentTool, MockMetricsTool, ToolResult

METRICS_ARGS = json.dumps({"service": "order-service", "metric": "error_rate", "window_minutes": 10})


class SpyTool(AgentTool):
    name = "query_logs"
    description = "数自己被调了几次"
    input_schema = {"type": "object", "properties": {}}

    def __init__(self) -> None:
        self.calls = 0

    async def execute(self, **kwargs):
        self.calls += 1
        return ToolResult(status=ToolStatus.SUCCEEDED, data={"rows": []})


class SlowTool(AgentTool):
    name = "slow_query"
    description = "很慢的查询"
    input_schema = {"type": "object", "properties": {}}

    async def execute(self, **kwargs):
        await asyncio.sleep(1)
        return ToolResult(status=ToolStatus.SUCCEEDED)


class BoomTool(AgentTool):
    name = "boom_query"
    description = "一调就炸"
    input_schema = {"type": "object", "properties": {}}

    async def execute(self, **kwargs):
        raise RuntimeError("boom")


def make_manager(tools=(), allowed=(), timeout: float = 15.0, **budget) -> ExecutionManager:
    registry = ToolRegistry()
    for tool in tools:
        registry.register(tool)
    limits = {"max_rounds": 10, "max_tool_calls": 100, "max_calls_per_tool": 100,
              "max_total_tokens": 10 ** 9}
    limits.update(budget)
    return ExecutionManager(
        registry=registry,
        # 测试里不为退避真等：只关心重试次数和分类
        policy=PolicyEngine.of(*allowed, tool_timeout_seconds=timeout,
                               retry_base_delay_seconds=0.0),
        budget=ExecutionBudget(**limits),
    )


# ---------------------------------------------------------------- PolicyEngine
def test_policy_is_default_deny():
    policy = PolicyEngine.of("query_metrics")
    assert policy.check("query_metrics") is None
    reason = policy.check("query_logs")
    assert reason is not None and "query_logs" in reason


# ---------------------------------------------------------------- 越权被拒
async def test_policy_denied_tool_is_never_executed_but_is_recorded():
    spy = SpyTool()
    mgr = make_manager(tools=[spy], allowed=["query_metrics"])
    result = await mgr.execute("query_logs", "{}")

    assert result.status is ToolStatus.DENIED
    assert result.error_code is ErrorCode.POLICY_DENIED
    assert spy.calls == 0                        # 工具代码一次都没被执行
    assert len(mgr.records) == 1
    record = mgr.records[0]
    assert record.status is ExecutionStatus.DENIED
    assert record.error_code is ErrorCode.POLICY_DENIED
    assert result.execution_id == record.execution_id


# ---------------------------------------------------------------- 超时
async def test_timeout_is_recorded_and_result_is_structured():
    mgr = make_manager(tools=[SlowTool()], allowed=["slow_query"], timeout=0.05)
    result = await mgr.execute("slow_query", "{}")

    assert result.status is ToolStatus.TIMEOUT
    assert result.error_code is ErrorCode.TOOL_TIMEOUT
    assert "slow_query" in result.message
    record = mgr.records[0]
    assert record.status is ExecutionStatus.TIMEOUT
    assert record.finished_at is not None and record.duration_ms is not None


class OneToolThenAnswer:
    def __init__(self, name: str, arguments: dict) -> None:
        self.name = name
        self.arguments = json.dumps(arguments)
        self.calls = 0

    async def complete(self, messages, tools=None) -> LLMResponse:
        self.calls += 1
        if self.calls > 1:
            answer = "超时了，先基于已有数据说这些。"
            return LLMResponse(content=answer, tool_calls=[], finish_reason="stop",
                               model="fake", usage={"total_tokens": 10},
                               raw_message={"role": "assistant", "content": answer})
        return LLMResponse(
            content="", tool_calls=[ToolCall(id="call_1", name=self.name, arguments=self.arguments)],
            finish_reason="tool_calls", model="fake", usage={"total_tokens": 10},
            raw_message={"role": "assistant", "content": "", "tool_calls": [{
                "id": "call_1", "type": "function",
                "function": {"name": self.name, "arguments": self.arguments}}]},
        )


async def test_loop_survives_tool_timeout_and_keeps_going():
    """超时要变成一条结构化消息回填给模型，而不是让整个任务崩掉（文档 9.7）。"""
    registry = ToolRegistry()
    registry.register(SlowTool())
    loop = AgentLoop(
        client=OneToolThenAnswer("slow_query", {}),
        registry=registry,
        budget=ExecutionBudget(max_rounds=5, max_tool_calls=10, max_calls_per_tool=10,
                               max_total_tokens=10 ** 9),
        policy=PolicyEngine.of("slow_query", tool_timeout_seconds=0.05,
                               retry_base_delay_seconds=0.0),
    )
    outcome = await loop.investigate("查一下")

    assert outcome.answer == "超时了，先基于已有数据说这些。"
    assert outcome.tool_errors == 1
    tool_msg = json.loads([m for m in outcome.messages if m["role"] == "tool"][0]["content"])
    assert tool_msg["status"] == ToolStatus.TIMEOUT.value
    assert tool_msg["error_code"] == ErrorCode.TOOL_TIMEOUT.value
    assert outcome.execution_records[0].status is ExecutionStatus.TIMEOUT


# ---------------------------------------------------------------- 执行记录
async def test_success_stamps_execution_id_and_records_usage():
    tool = MockMetricsTool(dataset={("order-service", "error_rate"): [{"ts": "10:00", "value": 0.004}]})
    mgr = make_manager(tools=[tool], allowed=["query_metrics"])
    result = await mgr.execute("query_metrics", METRICS_ARGS)

    assert result.status is ToolStatus.SUCCEEDED
    assert result.execution_id == "exec_0001"
    record = mgr.records[0]
    assert record.status is ExecutionStatus.SUCCEEDED
    assert record.tool_name == "query_metrics"
    assert record.duration_ms is not None


async def test_every_kind_of_outcome_lands_in_the_ledger():
    mgr = make_manager(
        tools=[MockMetricsTool(dataset={})],
        allowed=["query_metrics"],
        max_calls_per_tool=1,
    )
    r1 = await mgr.execute("execute_shell", "{}")            # 未注册
    r2 = await mgr.execute("query_metrics", "{not json")     # arguments 不是 JSON
    r3 = await mgr.execute("query_metrics", "[1, 2]")        # arguments 不是对象
    r4 = await mgr.execute("query_metrics", METRICS_ARGS)    # 第 1 次放行 -> NO_DATA
    r5 = await mgr.execute("query_metrics", METRICS_ARGS)    # 第 2 次超单工具上限

    assert (r1.status, r1.error_code) == (ToolStatus.DENIED, ErrorCode.TOOL_NOT_FOUND)
    assert (r2.status, r2.error_code) == (ToolStatus.FAILED, ErrorCode.INVALID_ARGUMENTS)
    assert (r3.status, r3.error_code) == (ToolStatus.FAILED, ErrorCode.INVALID_ARGUMENTS)
    assert r4.status is ToolStatus.NO_DATA
    assert (r5.status, r5.error_code) == (ToolStatus.DENIED, ErrorCode.BUDGET_EXCEEDED)
    assert [r.execution_id for r in mgr.records] == [f"exec_{i:04d}" for i in range(1, 6)]
    assert [r.status.value for r in mgr.records] == [
        "DENIED", "FAILED", "FAILED", "NO_DATA", "DENIED",
    ]


async def test_tool_exception_becomes_failed_result_and_record():
    mgr = make_manager(tools=[BoomTool()], allowed=["boom_query"])
    result = await mgr.execute("boom_query", "{}")

    assert result.status is ToolStatus.FAILED
    assert result.error_code is ErrorCode.INTERNAL_ERROR
    assert "RuntimeError" in result.message      # 只给类型名，堆栈不进上下文
    assert mgr.records[0].status is ExecutionStatus.FAILED
