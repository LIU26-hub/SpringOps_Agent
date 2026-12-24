"""TaskControl：整单任务的时限与取消开关。

和 ExecutionBudget 的分工：
  预算  管「还能花多少」——轮数、工具次数、token；
  控制  管「还让不让跑」——整单最多 TASK_TIMEOUT_SECONDS 秒、或者调用方喊停（取消）。

工具级超时（PolicyEngine.tool_timeout_seconds）是另一回事：它管单次调用最多等几秒；
任务级超时管整次调查的总时长（文档 9.7 要求两者分开）。

怎么生效：不强行掐断正在跑的协程，而是在检查点问一句「还能继续吗」——
  1. 每轮问模型之前（AgentLoop）
  2. 每次真正执行工具之前（ExecutionManager；已经停了的调用记 DENIED）
所以正在进行的单次模型/工具调用会先结束（模型单次最多 LLM_TIMEOUT_SECONDS，工具最多 tool_timeout_seconds），
之后不会再发起新的调用。要「立刻打断」以后再加竞速打断。
"""

import os
import time
from dataclasses import dataclass, field


@dataclass
class TaskControl:
    timeout_seconds: float | None = 300.0
    cancelled: bool = False
    started_at: float = field(default_factory=time.monotonic)

    @classmethod
    def from_env(cls) -> "TaskControl":
        value = float(os.getenv("TASK_TIMEOUT_SECONDS", "300"))
        return cls(timeout_seconds=value if value > 0 else None)

    def cancel(self) -> None:
        """调用方喊停。将来是 API 的 POST /incidents/{id}/cancel。"""
        self.cancelled = True

    def elapsed(self) -> float:
        return time.monotonic() - self.started_at

    def stop_reason(self) -> str | None:
        """None = 还能继续；否则返回给人看的原因。取消优先于超时。"""
        if self.cancelled:
            return "任务已被取消"
        if self.timeout_seconds is not None and self.elapsed() >= self.timeout_seconds:
            return f"任务超过总时限 {self.timeout_seconds:g} 秒"
        return None
