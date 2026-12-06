"""工具注册表：Agent 与外部世界之间唯一的那道门。

文档 8.1 对 ToolRegistry 的职责描述只有一句话：「按名称查找已注册工具定义」。
注意它**没有**说"执行工具"——执行是 ExecutionManager（第 4 周）的事。
职责切这么细不是学究气，是为了让"模型能请求哪些工具"这个问题
在任何时刻都能被一个函数回答清楚。

第 2 步里这段逻辑长这样：
    ALLOWED = {"query_metrics"}          # 手写一个 set
    TOOLS = [{...硬编码的 schema...}]     # 手写字典，和 set 各管各的
两个变量没有任何机制保证它们一致。把 set 改成 set() 你就得到了实验 B ——
它能work是因为那正好是个一行改动，而真实项目里 schema 散在十几个文件时你根本改不动。
注册表就是把这两件事合成一件事：**schema 从注册的工具自动生成，
allowlist 就是注册表的键集合本身，二者不可能不同步。**
"""

from typing import Any

from app.tools.base import AgentTool


class ToolRegistryError(Exception):
    """注册表自身的配置错误。这类异常要让进程启动就失败，绝不能吞掉。"""


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, AgentTool] = {}

    def register(self, tool: AgentTool) -> None:
        if not getattr(tool, "name", ""):
            # 空名字的工具在 JSON 协议里无法被引用，等于注册了一个永远调不到的死工具
            raise ToolRegistryError("工具必须有非空 name")
        if not getattr(tool, "input_schema", None):
            raise ToolRegistryError(f"工具 {tool.name} 缺少 input_schema")
        if tool.name in self._tools:
            # 后注册静默覆盖先注册的 —— 这是最难查的 bug 类型：
            # 系统行为变了，日志里却一切正常，只是权限悄悄扩大了。
            raise ToolRegistryError(f"工具名重复：{tool.name}")
        self._tools[tool.name] = tool

    def lookup(self, name: str) -> AgentTool | None:
        """查找工具。返回 None 就是文档 9.2 流水线的第一道关：allowlist 不通过。

        这里刻意**不做**任何模糊匹配、大小写兼容、自动修正。
        文档 12.1「默认拒绝」：未注册工具一律拒绝。
        一旦加了个 `name.lower()` 兜底，你就永远无法解释清楚模型到底调的是哪个工具。
        """
        return self._tools.get(name)

    @property
    def allowed_names(self) -> frozenset[str]:
        """权限白名单 = 注册表键集合。这是本文件存在的核心命题。"""
        return frozenset(self._tools)

    def schemas(self) -> list[dict[str, Any]]:
        """生成发给模型的 tools 数组（OpenAI 兼容线格式）。

        为什么封装在这一层而不是让每个工具自己吐线格式：
        换供应商时（文档 14.1 要求 LLMClient 抽象掉厂商差异），
        改的只有这个方法，十几个工具文件一行不用动。
        """
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.input_schema,
                },
            }
            for tool in self._tools.values()
        ]

    def __len__(self) -> int:
        return len(self._tools)
