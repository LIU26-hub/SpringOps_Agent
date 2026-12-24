"""Agent Loop：把"问模型 -> 执行工具 -> 回填结果 -> 再问"转成循环。

对应文档 8.3 的伪代码。需要的三件事：轮数/预算上限、白名单、任何失败都变成消息而不是异常。
第 4 周起，单次工具调用的白名单、参数解析、策略、预算、超时和执行记录都交给 ExecutionManager，
循环本身只管"要不要再问一轮、把结果按 tool_call_id 回填"。
第 5 步起它还被 Investigator 复用：investigate() 传额外系统提示，
resume() 带着已有对话继续跑（校验错误回填重写、续跑都走这条路）。
"""

import json
from dataclasses import dataclass, field
from typing import Any

from app.agent.llm_client import LLMClient, LLMResponse
from app.domain.enums import ToolStatus
from app.harness.budget import ExecutionBudget
from app.harness.execution_manager import ExecutionManager, ExecutionRecord, ExecutionStore
from app.harness.policy_engine import PolicyEngine
from app.harness.task_control import TaskControl
from app.harness.tool_registry import ToolRegistry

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
    execution_records: list[ExecutionRecord] = field(default_factory=list)


@dataclass
class AgentLoop:
    client: LLMClient
    registry: ToolRegistry
    budget: ExecutionBudget
    policy: PolicyEngine | None = None
    control: TaskControl | None = None
    store: ExecutionStore | None = None
    task_id: str | None = None
    """给了 store 和 task_id，每次工具调用都会落一条执行记录到数据库。"""

    def __post_init__(self) -> None:
        if self.policy is None:
            # 不传策略 = 放开注册表里全部工具（兼容旧调用）；正式入口应该显式传 PolicyEngine.of(...)
            self.policy = PolicyEngine(frozenset(self.registry.allowed_names))
        self.execution_manager = ExecutionManager(
            self.registry, self.policy, self.budget, control=self.control,
            store=self.store, task_id=self.task_id,
        )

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

        # 每轮问模型之前过两道关：任务级控制（整单超时/取消）和预算（轮数/token）。
        # start_round() 内部同时管轮数、token 两个上限，并且它会顺手加一次计数。
        while True:
            stop = self.control.stop_reason() if self.control else None
            if stop:
                return LoopOutcome(
                    answer=None, rounds=self.budget.rounds, stopped_by=stop,
                    messages=messages, tool_errors=tool_errors, total_tokens=self.budget.tokens,
                    execution_records=self.execution_manager.records,
                )
            if not self.budget.start_round():
                break

            resp = await self.client.complete(messages, tools=self.registry.schemas())
            self.budget.record_tokens(resp.usage.get("total_tokens", 0))

            # 原样带回 assistant 消息（含 tool_calls），否则下一句 role=tool 会被服务端拒绝。
            messages.append(resp.raw_message)

            if not resp.wants_tools():
                return LoopOutcome(
                    answer=resp.content, rounds=self.budget.rounds, stopped_by="final_answer",
                    messages=messages, tool_errors=tool_errors, total_tokens=self.budget.tokens,
                    execution_records=self.execution_manager.records,
                )

            for call in resp.tool_calls:
                # 白名单、参数、策略、预算、超时、执行记录全在 ExecutionManager 里，一步不落。
                result = await self.execution_manager.execute(call.name, call.arguments)
                if result.status in (ToolStatus.FAILED, ToolStatus.DENIED, ToolStatus.TIMEOUT):
                    tool_errors += 1
                # ★ 被拒/超时的调用同样要回填一条 tool 消息。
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
            execution_records=self.execution_manager.records,
        )
