"""第 4 周：PolicyEngine + ExecutionManager 的离线演示 —— 不调模型，不花钱。

跑法：  python scripts\\step7_harness_controls.py

模型在第 1 轮一口气请求三个工具：
  query_metrics  已注册 + 策略允许          -> 正常执行
  query_logs     已注册，但任务策略没放开    -> DENIED / POLICY_DENIED（工具代码一次都没跑）
  slow_query     已注册 + 策略允许，但很慢   -> TIMEOUT / TOOL_TIMEOUT（循环没崩，模型还能继续）
第 2 轮模型看到这三条结果后给出答案。最后打印账本：每次调用都有 execution_id 和耗时。
"""

import asyncio
import json

from app.agent.llm_client import LLMResponse, ToolCall
from app.agent.loop import AgentLoop
from app.domain.enums import ToolStatus
from app.harness.budget import ExecutionBudget
from app.harness.policy_engine import PolicyEngine
from app.harness.tool_registry import ToolRegistry
from app.tools.base import AgentTool, MockMetricsTool, ToolResult
from app.tools.mock_log_tool import MockLogTool


class SlowTool(AgentTool):
    name = "slow_query"
    description = "故意很慢的查询，用来演示超时"
    input_schema = {"type": "object", "properties": {}}

    async def execute(self, **kwargs):
        await asyncio.sleep(5)
        return ToolResult(status=ToolStatus.SUCCEEDED, data={"rows": []})


class DemoClient:
    """第 1 轮要三个工具，第 2 轮给答案。"""

    def __init__(self) -> None:
        self.calls = 0

    async def complete(self, messages, tools=None) -> LLMResponse:
        self.calls += 1
        if self.calls > 1:
            text = "查完了：指标正常，日志被策略拒绝，慢查询超时。"
            return LLMResponse(content=text, tool_calls=[], finish_reason="stop",
                               model="demo", usage={"total_tokens": 30},
                               raw_message={"role": "assistant", "content": text})
        requests = [
            ("call_1", "query_metrics",
             {"service": "order-service", "metric": "error_rate", "window_minutes": 10}),
            ("call_2", "query_logs", {"service": "order-service"}),
            ("call_3", "slow_query", {}),
        ]
        arguments = [json.dumps(a) for _, _, a in requests]
        return LLMResponse(
            content="",
            tool_calls=[ToolCall(id=i, name=n, arguments=arg)
                        for (i, n, _), arg in zip(requests, arguments)],
            finish_reason="tool_calls", model="demo", usage={"total_tokens": 50},
            raw_message={"role": "assistant", "content": "", "tool_calls": [
                {"id": i, "type": "function", "function": {"name": n, "arguments": arg}}
                for (i, n, _), arg in zip(requests, arguments)
            ]},
        )


async def main() -> None:
    registry = ToolRegistry()
    registry.register(MockMetricsTool(
        dataset={("order-service", "error_rate"): [{"ts": "10:00", "value": 0.004}]}))
    registry.register(MockLogTool(dataset={}))
    registry.register(SlowTool())

    loop = AgentLoop(
        client=DemoClient(),
        registry=registry,
        budget=ExecutionBudget(max_rounds=5, max_tool_calls=50, max_calls_per_tool=10),
        # 任务级权限：只放开 query_metrics 和 slow_query（query_logs 虽然注册了，但不允许用）
        policy=PolicyEngine.of("query_metrics", "slow_query", tool_timeout_seconds=0.05),
    )
    outcome = await loop.investigate("order-service 5xx 升高")

    print(f"循环结束：{outcome.stopped_by}   答案 = {outcome.answer}")

    print("\n模型看到的三个工具结果：")
    for message in outcome.messages:
        if message["role"] != "tool":
            continue
        content = json.loads(message["content"])
        print(f"  {content['status']:<8} {str(content.get('error_code') or ''):<16} "
              f"{content.get('message') or ''}")

    print(f"\n执行记录（共 {len(outcome.execution_records)} 条）：")
    for record in outcome.execution_records:
        print(f"  {record.execution_id}  {record.tool_name:<14} {record.status.value:<8} "
              f"{record.duration_ms}ms  参数={record.arguments}")


if __name__ == "__main__":
    asyncio.run(main())
