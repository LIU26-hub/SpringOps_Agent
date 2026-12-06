"""第 3 周第 1 步：把日志工具也交给模型，让它自己决定查哪个、查几次。

跑法：  python scripts\\step4_run_loop.py
"""

import asyncio
import json

from dotenv import load_dotenv

from app.agent.llm_client import LLMClient
from app.agent.loop import AgentLoop
from app.harness.budget import ExecutionBudget
from app.harness.tool_registry import ToolRegistry
from app.tools.base import MockMetricsTool
from app.tools.mock_log_tool import MockLogTool

load_dotenv()

DATASET = {
    ("order-service", "error_rate"): [
        {"ts": "10:00", "value": 0.004}, {"ts": "10:05", "value": 0.006},
        {"ts": "10:08", "value": 0.091}, {"ts": "10:10", "value": 0.124},
    ],
    ("order-service", "p95_latency_ms"): [
        {"ts": "10:00", "value": 180}, {"ts": "10:10", "value": 210},
    ],
    ("order-service", "pod_restart"): [{"ts": "10:07", "value": 3}],
}

# 这三条日志是故意编排的，时间点必须和上面的指标对得上：
#   10:07 重启       -> pod_restart=3 发生在一模一样的时刻
#   10:08 连不上 Redis -> error_rate 正是从 10:08 开始跳（0.006 -> 0.091）
#   10:09 慢查询     -> 干扰项。p95 延迟 180->210 几乎没涨，说明它不是元凶
LOGS = {
    "order-service": [
        {"ts": "10:07", "level": "ERROR",
         "message": "java.lang.NullPointerException at OrderController.java:88"},
        {"ts": "10:08", "level": "ERROR",
         "message": "Unable to connect to redis://10.0.0.5:6379: Connection refused"},
        {"ts": "10:09", "level": "WARN", "message": "slow query took 1.9s"},
    ],
}


async def main() -> None:
    registry = ToolRegistry()
    registry.register(MockMetricsTool(dataset=DATASET))
    registry.register(MockLogTool(dataset=LOGS))

    loop = AgentLoop(
        client=LLMClient.from_env(),
        registry=registry,
        budget=ExecutionBudget(max_rounds=5, max_tool_calls=20, max_calls_per_tool=4),
    )
    outcome = await loop.investigate("order-service 最近 10 分钟 5xx 升高，帮我看看是什么情况。")

    print(f"\n跑了 {outcome.rounds} 轮，结束原因 = {outcome.stopped_by}，"
          f"工具报错 {outcome.tool_errors} 次，累计 {outcome.total_tokens} tokens")
    print(f"预算明细 = {loop.budget.snapshot()}")
    print("最终回答：")
    print("-" * 60)
    print(outcome.answer)
    print("-" * 60)

    print("\n对话数组最终长这样（每条只看 role 和内容前 60 字）：")
    for m in outcome.messages:
        body = m.get("content") or json.dumps(m.get("tool_calls", ""), ensure_ascii=False)
        print(f"  {m['role']:<9} {str(body)[:60]}")


if __name__ == "__main__":
    asyncio.run(main())
