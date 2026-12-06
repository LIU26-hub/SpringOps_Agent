"""ExecutionBudget：一次调查能花多少资源。

对应文档 8.3 伪代码第二行 ExecutionBudget.from_policy(task.policy)，
和 9.4 那张预算表。初值全部照抄文档，但都做成可配置的。

★ 这个对象最要紧的一条性质：**一个任务一个实例，绝不共享。**
   它就是"这次调查花了多少"的记账本。
   如果你写成类变量或者全局单例（Java 里 @Component 默认就是单例，很容易顺手写错），
   那么 A 任务查了 30 次工具，B 任务一上来就被判定预算耗尽 —— 而且日志里看不出为什么。
"""

import os
from dataclasses import dataclass, field


def _int_env(key: str, default: int) -> int:
    return int(os.getenv(key, str(default)))


@dataclass
class ExecutionBudget:
    # ---- 上限（来自 .env，缺省值取文档 9.4 的 MVP 建议初值）----
    max_rounds: int = 12
    max_tool_calls: int = 30
    max_calls_per_tool: int = 8
    max_total_tokens: int = 20000

    # ---- 已用量（记账区）----
    rounds: int = 0
    tool_calls: int = 0
    tokens: int = 0
    per_tool: dict[str, int] = field(default_factory=dict)

    # 全局停止原因。None 表示还能继续。
    reason: str | None = None

    @classmethod
    def from_env(cls) -> "ExecutionBudget":
        """文档 9.4 末尾要求：把配置写进环境变量，不要埋在代码里。"""
        return cls(
            max_rounds=_int_env("MAX_AGENT_ITERATIONS", 12),
            max_tool_calls=_int_env("MAX_TOOL_CALLS", 30),
            max_calls_per_tool=_int_env("MAX_CALLS_PER_TOOL", 8),
            max_total_tokens=_int_env("MAX_CONTEXT_TOKENS", 20000),
        )

    @property
    def exhausted(self) -> bool:
        return self.reason is not None

    def start_round(self) -> bool:
        """问模型之前先问一句：还能问吗。

        检查在**动作之前**，不是动作之后。事后检查等于已经花掉了钱。
        """
        if self.reason is not None:
            return False
        if self.rounds >= self.max_rounds:
            self.reason = f"轮数已达上限 {self.max_rounds}"
            return False
        if self.tokens >= self.max_total_tokens:
            self.reason = f"token 已达上限 {self.max_total_tokens}（当前 {self.tokens}）"
            return False
        self.rounds += 1
        return True

    def record_tokens(self, total_tokens: int) -> None:
        self.tokens += total_tokens

    def tool_denial(self, name: str) -> str | None:
        """该不该放这次工具调用。返回 None = 放行，返回字符串 = 拒绝理由。

        ★ 这里刻意分成两种情况，这是本文件唯一需要你多想的地方：

        总量用完 → 设置 reason，整个任务收尾。再问下去只会更贵，没意义。
        只有单个工具超次 → **不**设置 reason，只拒这一次。
            因为这是"模型在同一个地方打转"，正确反应是告诉它"这个查太多次了，
            换个思路"，它可能真能换个工具查出根因。直接掐死整个任务反而丢了报告。

        区别就一句话：花光了 vs 走偏了。前者停，后者提醒。
        """
        if self.tool_calls >= self.max_tool_calls:
            self.reason = f"工具调用总数已达上限 {self.max_tool_calls}"
            return self.reason

        used = self.per_tool.get(name, 0)
        if used >= self.max_calls_per_tool:
            return (
                f"{name} 本次调查已查询 {used} 次，超过单工具上限 {self.max_calls_per_tool}。"
                "请改用其他工具或基于现有证据给出结论。"
            )

        self.tool_calls += 1
        self.per_tool[name] = used + 1
        return None

    def snapshot(self) -> dict[str, object]:
        """给日志和（第 4 周之后的）数据库用的一份开销记录。"""
        return {
            "rounds": self.rounds,
            "tool_calls": self.tool_calls,
            "tokens": self.tokens,
            "per_tool": dict(self.per_tool),
            "stopped_by": self.reason,
        }
