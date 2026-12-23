"""Agent Loop：把"问模型 -> 执行工具 -> 回填结果 -> 再问"转成循环。

对应文档 8.3 的伪代码。需要的三件事：轮数/预算上限、白名单、任何失败都变成消息而不是异常。
第 5 步起它还被 Investigator 复用：investigate() 传额外系统提示，
resume() 带着已有对话继续跑（校验错误回填重写就走这条路）。
"""

import json
from dataclasses import dataclass, field
from typing import Any

from app.agent.llm_client import LLMClient, LLMResponse
from app.domain.enums import ErrorCode, ToolStatus
from app.harness.budget import ExecutionBudget
from app.harness.tool_registry import ToolRegistry
from app.tools.base import ToolResult

SYSTEM_PROMPT = (
    "你是 Spring Boot 故障调查助手。"
    "只能依据工具返回的数据下结论，不得编造指标数值；"
    "数据不足时明确说明无法确认。"
)


@dataclass
class LoopOutcome:
    answer: str | None
    rounds: int
    stopped_by: str                 # final_answer | max_rounds
    messages: list[dict[str, Any]]
    tool_errors: int = 0
    total_tokens: int = 0


@dataclass
class AgentLoop:
    client: LLMClient
    registry: ToolRegistry
    budget: ExecutionBudget

    async def investigate(self, question: str, system_extra: str = "") -> LoopOutcome:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT + system_extra},
            {"role": "user", "content": question},
        ]
        return await self._run(messages)

    async def resume(self, messages: list[dict[str, Any]], instruction: str) -> LoopOutcome:
        """带着已有对话继续跑。

        第 5 步要用：报告校验没过时，把错误清单作为一条 user 消息追加进去，
        模型看得到自己刚才写了什么、错在哪，才能改。
        新建列表而不是原地改 —— 上一次的 outcome.messages 还要留给人看。
        """
        return await self._run([*messages, {"role": "user", "content": instruction}])

    async def _run(self, messages: list[dict[str, Any]]) -> LoopOutcome:
        tool_errors = 0

        # 循环条件从"我写死的轮数"变成"预算还没花完"。
        # start_round() 内部同时管轮数、token 两个上限，并且它会顺手加一次计数。
        while self.budget.start_round():
            resp = await self.client.complete(messages, tools=self.registry.schemas())
            self.budget.record_tokens(resp.usage.get("total_tokens", 0))

            # 原样带回 assistant 消息（含 tool_calls），否则下一句 role=tool 会被服务端拒绝。
            messages.append(resp.raw_message)

            if not resp.wants_tools():
                return LoopOutcome(
                    answer=resp.content, rounds=self.budget.rounds, stopped_by="final_answer",
                    messages=messages, tool_errors=tool_errors, total_tokens=self.budget.tokens,
                )

            for call in resp.tool_calls:
                denial = self.budget.tool_denial(call.name)
                if denial:
                    result = ToolResult(
                        status=ToolStatus.DENIED,
                        error_code=ErrorCode.BUDGET_EXCEEDED,
                        message=denial,
                    )
                    tool_errors += 1
                else:
                    result = await self._run_one(call.name, call.arguments)
                    if result.status in (ToolStatus.FAILED, ToolStatus.DENIED):
                        tool_errors += 1
                # ★ 被拒的调用同样要回填一条 tool 消息。
                #   不回填 = 这条 assistant 的 tool_calls 没人应答 = 对话数组残缺，
                #   下一次请求直接 400。拒绝不等于消失。
                messages.append({
                    "role": "tool",
                    "tool_call_id": call.id,     # 配对：少一个字符都会 400
                    "content": json.dumps(result.as_tool_message(), ensure_ascii=False),
                })

        return LoopOutcome(
            answer=None, rounds=self.budget.rounds,
            stopped_by=self.budget.reason or "budget_exhausted",
            messages=messages, tool_errors=tool_errors, total_tokens=self.budget.tokens,
        )

    async def _run_one(self, name: str, raw_arguments: str) -> ToolResult:
        """一次工具调用的完整关卡。顺序不能换：先查有没有，再看参数，最后执行。"""

        tool = self.registry.lookup(name)
        if tool is None:
            # 白名单不通过。注意：走到这里说明外部数据源一次都没被访问过。
            return ToolResult(
                status=ToolStatus.DENIED,
                error_code=ErrorCode.TOOL_NOT_FOUND,
                message=f"工具 {name} 未注册，请改用已注册的工具",
            )

        try:
            args = json.loads(raw_arguments)
        except json.JSONDecodeError:
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INVALID_ARGUMENTS,
                message="arguments 不是合法 JSON，请修正后重新调用",
            )

        try:
            return await tool.execute(**args)
        except Exception as exc:            # noqa: BLE001
            # 工具内部炸了不能带崩整个任务：把异常降级成一条消息回去。
            # 只把类型名给模型，堆栈留给日志，不进上下文（文档 14.4）。
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INTERNAL_ERROR,
                message=f"工具执行异常：{type(exc).__name__}",
            )
