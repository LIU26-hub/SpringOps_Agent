"""第 1 周第 2 步：用裸 HTTP 打通一次 DeepSeek 调用。

刻意不使用 openai / deepseek 官方 SDK。
原因见文档 19.2 第 1 条：先理解一次普通模型请求的原始消息结构。
Agent 的全部魔法都建立在你亲眼看过这份 JSON 之上。
"""

import json
import os
import sys

import httpx
from dotenv import load_dotenv

# 把 .env 里的键值读进 os.environ。
# 后面接 FastAPI 时这一步会被 app/config.py 里的 pydantic-settings 取代，
# 好处是启动时就能校验出「哪个必填项没配」，而不是跑到一半才发现 key 是空的。
load_dotenv()

# DeepSeek 完全兼容 OpenAI 的 /chat/completions 协议，
# 这就是文档 14.1 说"模型供应商通过 LLMClient 抽象，不绑定单一厂商"的底气：
# 换供应商时只要 base_url 和 model 变了，请求体结构基本不动。
BASE_URL = os.getenv("LLM_BASE_URL", "https://api.deepseek.com")
API_KEY = os.getenv("LLM_API_KEY", "")
MODEL = os.getenv("LLM_MODEL", "deepseek-chat")


def show(label: str, payload: dict) -> None:
    print(f"\n{'=' * 24} {label} {'=' * 24}")
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def main() -> int:
    if not API_KEY:
        print("缺少 LLM_API_KEY。请先 cp .env.example .env 并填入你申请到的 key。")
        return 1

    messages = [
        {
            "role": "system",
            "content": "你是 Spring Boot 故障调查助手。回答尽量简短、直接给结论。",
        },
        {
            "role": "user",
            "content": "订单服务最近 10 分钟 5xx 错误率升高，你会先查哪三项证据？只要标题。",
        },
    ]

    body = {
        "model": MODEL,
        "messages": messages,
        "temperature": 0.2,
        "max_tokens": 400,
    }

    # 超时不是可选项：文档 14.4「所有外部调用设置超时」。
    # 没有超时，一次网络挂起会让任务永远停在 RUNNING，你连为什么卡住都查不到。
    with httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0)) as client:
        resp = client.post(
            f"{BASE_URL}/chat/completions",
            headers={
                "Authorization": f"Bearer {API_KEY}",
                "Content-Type": "application/json",
            },
            json=body,
        )

    show("REQUEST（我们发出去的东西）", body)
    print(f"\nHTTP status = {resp.status_code}")
    data = resp.json()
    show("RESPONSE（模型原样回给我们的东西）", data)

    if resp.status_code != 200:
        print("\n调用失败。先检查：key 是否有效、额度是否用尽、base_url 是否拼错。")
        return 1

    # 下面这几行是整个脚本真正要你看的东西。
    # 第 2 周写 Agent Loop 时，判断"模型想调工具还是想直接回答"靠的就是这个分支。
    msg = data["choices"][0]["message"]
    print(f"\nfinish_reason = {data['choices'][0]['finish_reason']}")
    print(f"message 里有没有 tool_calls 字段？ -> {'tool_calls' in msg and bool(msg.get('tool_calls'))}")
    if msg.get("content"):
        print(f"content 类型 = {type(msg['content']).__name__}")

    usage = data.get("usage", {})
    print(
        f"\nToken 消耗：prompt={usage.get('prompt_tokens')} "
        f"completion={usage.get('completion_tokens')} total={usage.get('total_tokens')}"
    )
    print("这就是文档 9.4 里 max_context_tokens 这条预算要卡住的东西。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
