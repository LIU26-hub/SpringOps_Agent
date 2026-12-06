"""第 3b 步的冒烟测试：把注册表和 LLMClient 接起来跑一次。

只有 3 件事：
  1. 注册表自己生成 tools 数组（不再手写）
  2. 交给 LLMClient 去问模型
  3. 打印模型想要调哪些工具

还没有循环。循环是下一步。
"""

import asyncio

from dotenv import load_dotenv

from app.agent.llm_client import LLMClient
from app.harness.tool_registry import ToolRegistry
from app.tools.base import MockMetricsTool

load_dotenv()


async def main() -> None:
    registry = ToolRegistry()
    registry.register(MockMetricsTool(dataset={
        ("order-service", "error_rate"): [
            {"ts": "10:00", "value": 0.004},
            {"ts": "10:10", "value": 0.124},
        ],
    }))

    client = LLMClient.from_env()
    messages = [
        {"role": "system", "content": "你是 Spring Boot 故障调查助手，必须基于工具数据回答。"},
        {"role": "user", "content": "order-service 最近 10 分钟 5xx 升高，查一下 error_rate。"},
    ]

    resp = await client.complete(messages, tools=registry.schemas())

    print(f"服务端实际模型 = {resp.model}")
    print(f"finish_reason    = {resp.finish_reason}")
    print(f"wants_tools()    = {resp.wants_tools()}")
    print(f"content          = {resp.content!r}")
    for c in resp.tool_calls:
        print(f"  要求调用 -> id={c.id}")
        print(f"             name={c.name}")
        print(f"             arguments={c.arguments!r}   <- 注意类型是 {type(c.arguments).__name__}")
    print(f"token 用量       = {resp.usage.get('total_tokens')}")


if __name__ == "__main__":
    asyncio.run(main())
