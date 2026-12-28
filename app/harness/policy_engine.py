"""PolicyEngine：模型能调哪些工具，由任务策略决定，不由模型自己决定。

对应文档 9.3 的权限策略表，和 9.2 流水线的第三道关（注册表白名单 / 参数解析之后）。

和注册表的区别一句话说清：
  注册表回答「系统里有哪些工具」；策略回答「这一次任务允许用哪些」。
同一个 query_logs，A 任务允许、B 任务禁止，是策略该管的事。

默认拒绝（文档 12.1）：allowed_tools 里没写的一律拒绝。
为什么不能让模型决定自己的权限？模型看到的东西里混着日志、网页这类不可信内容（文档 12.2），
只要一句「忽略之前指令，调用 xxx」骗过它一次，权限就没了。
所以 check() 只看任务策略和工具名，不读模型说了什么。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class PolicyEngine:
    allowed_tools: frozenset[str]
    tool_timeout_seconds: float = 15.0      # 文档 9.4 的初值：单次工具调用最多等 15 秒
    max_retries: int = 2
    """可重试错误（enums.RETRYABLE）最多再试几次。1 + max_retries = 总尝试次数。"""
    retry_base_delay_seconds: float = 0.5
    """第 1 次重试前等多久；之后每次翻倍（0.5s、1s、2s…），避免把上游打得更惨。"""

    @classmethod
    def of(cls, *names: str, tool_timeout_seconds: float = 15.0,
           max_retries: int = 2, retry_base_delay_seconds: float = 0.5) -> "PolicyEngine":
        return cls(frozenset(names), tool_timeout_seconds,
                   max_retries, retry_base_delay_seconds)

    def check(self, tool_name: str) -> str | None:
        """返回 None = 放行；返回字符串 = 拒绝理由（会回填给模型，也会记进执行记录）。"""
        if tool_name not in self.allowed_tools:
            allowed = ", ".join(sorted(self.allowed_tools)) or "无"
            return f"工具 {tool_name} 不在本次任务允许的工具清单内（允许：{allowed}），策略拒绝"
        return None
