"""任务级超时与取消的测试（TaskControl 在循环/执行管理器里的检查点效果）。

和工具级超时（单个工具最多跑 tool_timeout_seconds）不同，这里管的是整单任务：
  1. 每轮问模型之前问一句「还能继续吗」
  2. 每次执行工具之前问一句 —— 已经停了就拒掉并记账
"""

import asyncio
import json

from app.agent.llm_client import LLMResponse, ToolCall
from app.agent.loop import AgentLoop
from app.domain.enums import ErrorCode, ExecutionStatus, ToolStatus
from app.harness.budget import ExecutionBudget
from app.harness.policy_engine import PolicyEngine
from app.harness.task_control import TaskControl
from app.harness.tool_registry import ToolRegistry
from app.tools.base import AgentTool, ToolResult


class SpyTool(AgentTool):
    name = "query_logs"
    description = "数自己被调了几次"
    input_schema = {"type": "object", "properties": {}}

    def __init__(self) -> None:
        self.calls = 0

    async def execute(self, **kwargs):
        self.calls += 1
        return ToolResult(status=ToolStatus.SUCCEEDED, data={"rows": []})


class ToolCallingClient:
    """回复前先磨蹭；调用方可选在回复前顺手 cancel() 或控制超时。"""

    def __init__(self, control: TaskControl | None = None, cancel: bool = False,
                 delay: float = 0.0, names: tuple[str, ...] = ("query_logs",)) -> None:
        self.control = control
        self.cancel = cancel
        self.delay = delay
        self.names = names
        self.calls = 0

    async def complete(self, messages, tools=None) -> LLMResponse:
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.cancel and self.control:
            self.control.cancel()
        tool_calls = [ToolCall(id=f"call_{i}", name=name, arguments="{}")
                      for i, name in enumerate(self.names, start=1)]
        return LLMResponse(
            content="", tool_calls=tool_calls, finish_reason="tool_calls", model="fake",
            usage={"total_tokens": 10},
            raw_message={"role": "assistant", "content": "", "tool_calls": [
                {"id": c.id, "type": "function",
                 "function": {"name": c.name, "arguments": c.arguments}}
                for c in tool_calls
            ]},
        )


def make_loop(client, control: TaskControl, tool: SpyTool) -> AgentLoop:
    registry = ToolRegistry()
    registry.register(tool)
    return AgentLoop(
        client=client, registry=registry,
        budget=ExecutionBudget(max_rounds=10, max_tool_calls=100, max_calls_per_tool=100,
                               max_total_tokens=10 ** 9),
        policy=PolicyEngine.of("query_logs"),
        control=control,
    )


def test_control_reports_cancel_before_timeout():
    control = TaskControl(timeout_seconds=0.01)
    assert control.stop_reason() is None
    import time
    time.sleep(0.02)
    assert "总时限" in control.stop_reason()

    control.cancel()                       # 取消优先于超时
    assert control.stop_reason() == "任务已被取消"


async def test_timeout_hit_during_model_call_denies_tools_and_stops_loop():
    control = TaskControl(timeout_seconds=0.02)
    spy = SpyTool()
    client = ToolCallingClient(delay=0.05)        # 模型回复完时已经超时
    outcome = await make_loop(client, control, spy).investigate("查一下")

    assert outcome.answer is None
    assert "总时限" in outcome.stopped_by
    assert client.calls == 1                       # 没有再问下一轮
    assert spy.calls == 0                          # 超时后不再执行工具
    tool_msg = json.loads([m for m in outcome.messages if m["role"] == "tool"][0]["content"])
    assert tool_msg["status"] == ToolStatus.DENIED.value
    assert tool_msg["error_code"] == ErrorCode.TASK_TIMEOUT.value
    record = outcome.execution_records[0]
    assert record.status is ExecutionStatus.DENIED
    assert record.error_code is ErrorCode.TASK_TIMEOUT


async def test_cancel_denies_all_remaining_tool_calls_and_keeps_pairing():
    """取消发生在模型回了一条要调两个工具的回复之后：
    两个调用都要被拒、都要留下 tool 消息（否则对话残缺，下次请求 400），也都进账本。"""
    control = TaskControl()
    spy = SpyTool()
    client = ToolCallingClient(control=control, cancel=True, names=("query_logs", "query_logs"))
    outcome = await make_loop(client, control, spy).investigate("查一下")

    assert outcome.answer is None
    assert outcome.stopped_by == "任务已被取消"
    assert client.calls == 1
    assert spy.calls == 0
    tool_msgs = [json.loads(m["content"]) for m in outcome.messages if m["role"] == "tool"]
    assert [t["error_code"] for t in tool_msgs] == [
        ErrorCode.TASK_CANCELLED.value, ErrorCode.TASK_CANCELLED.value,
    ]
    assert len(outcome.execution_records) == 2
    assert all(r.status is ExecutionStatus.DENIED for r in outcome.execution_records)
