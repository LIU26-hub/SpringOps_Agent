"""LLMClient：把"发 HTTP 给模型"这件事收进一个类。

对应文档 8.1：统一模型 API 调用、超时、重试和响应解析。
关键输入/输出：messages + tools -> LLMResponse

为什么要有这个类：step1 和 step2 里那段 httpx.post 是复制粘贴的，
以后 Agent Loop、评估脚本、健康检查都要调模型 —— 三处各写一遍超时和取
choices[0] 的逻辑，改的时候必漏。收起来之后换供应商只改这一个文件。
"""

import os
from dataclasses import dataclass, field
from typing import Any

import httpx


class LLMError(Exception):
    """调模型失败。状态码和原始返回体留在 message 里，方便你看清是哪一步错了。"""


@dataclass
class ToolCall:
    """模型要求你执行的一个动作。"""

    id: str
    name: str
    arguments: str          # 故意保持字符串，不在这里 json.loads


@dataclass
class LLMResponse:
    """解析好的一次模型回复。Agent Loop 只看这个对象，不再碰原始 JSON。"""

    content: str | None
    tool_calls: list[ToolCall]
    finish_reason: str
    model: str              # 服务端实际用的模型，不是我们请求的名字
    usage: dict[str, Any] = field(default_factory=dict)
    raw_message: dict[str, Any] = field(default_factory=dict)

    def wants_tools(self) -> bool:
        """循环条件的全部内容：finish_reason == "tool_calls" 且有调用。"""
        return self.finish_reason == "tool_calls" and bool(self.tool_calls)


class LLMClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout: float = 60.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    @classmethod
    def from_env(cls) -> "LLMClient":
        key = os.getenv("LLM_API_KEY", "")
        if not key:
            raise LLMError("缺少 LLM_API_KEY，请先复制 .env.example 为 .env 并填写")
        return cls(
            base_url=os.getenv("LLM_BASE_URL", "https://api.deepseek.com"),
            api_key=key,
            model=os.getenv("LLM_MODEL", "deepseek-chat"),
            timeout=float(os.getenv("LLM_TIMEOUT_SECONDS", "60")),
        )

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.2,
        }
        if tools:
            body["tools"] = tools

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json=body,
            )

        if resp.status_code != 200:
            raise LLMError(f"HTTP {resp.status_code}: {resp.text[:300]}")
        return self._parse(resp.json())

    def _parse(self, data: dict[str, Any]) -> LLMResponse:
        choice = data["choices"][0]
        msg = choice["message"]
        calls = [
            ToolCall(
                id=c["id"],
                name=c["function"]["name"],
                arguments=c["function"]["arguments"],
            )
            for c in (msg.get("tool_calls") or [])
        ]
        return LLMResponse(
            content=msg.get("content"),
            tool_calls=calls,
            finish_reason=choice.get("finish_reason", ""),
            model=data.get("model", self.model),
            usage=data.get("usage", {}),
            raw_message=msg,
        )
