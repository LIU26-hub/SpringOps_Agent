"""领域枚举。

文档 14.4 第一条：「领域状态使用 Enum，不在业务代码中散落字符串常量」。
为什么这条值得单独立一条约定？看第 2 步：你写的 "DENIED"、"NO_DATA" 是裸字符串，
一旦某处打成 "Denied" 或 "NO_DATA "，比较会静默失败 —— 不报错、不崩溃，
只是那个分支永远进不去。Enum 把这类错误从「运行时静默」变成「启动时崩溃」，
而崩溃是好事：它让你当天就知道，而不是等评估集跑出诡异结果。
"""

from enum import Enum


class ToolStatus(str, Enum):
    """一次工具执行的结果状态。对应文档 8.2 的 ToolResult.status。

    继承 str 是为了能直接 json.dumps 给模型，同时保留 Enum 的比较安全。
    """

    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    TIMEOUT = "TIMEOUT"
    DENIED = "DENIED"
    NO_DATA = "NO_DATA"
    # UNKNOWN 的含义是「结果未知」，不是「失败」。
    # 文档 ADR-007：把 UNKNOWN 直接写成 FAILED，会导致恢复器盲目重试有副作用的操作；
    # 写成 SUCCEEDED 则可能重复执行。它必须是一个独立状态，现在先把位置留好。
    UNKNOWN = "UNKNOWN"


class TaskStatus(str, Enum):
    """一次调查任务的状态（文档 6.3 的表）。

    和 ExecutionStatus 是两套状态机：任务 RUNNING 时，某条工具执行完全可以是
    FAILED 或 DENIED。两者混用会让"任务失败了"和"某次查询失败了"分不清。
    """

    CREATED = "CREATED"
    RUNNING = "RUNNING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    TIMEOUT = "TIMEOUT"
    CANCELLED = "CANCELLED"


TERMINAL_TASK_STATUSES: frozenset[TaskStatus] = frozenset({
    TaskStatus.COMPLETED,
    TaskStatus.FAILED,
    TaskStatus.TIMEOUT,
    TaskStatus.CANCELLED,
})


class ExecutionStatus(str, Enum):
    """一次工具执行记录（ExecutionRecord）的状态，对应文档 10.3 / 10.4。

    和 ToolStatus 大部分值相同，但多一个 RUNNING：
    记录是**执行之前**就建好的，执行途中进程崩了，恢复时能看到一条停在 RUNNING 的记录 ——
    "UNKNOWN 结果"不是凭空猜的，它就是由这条停在 RUNNING 的记录来的。
    """

    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    TIMEOUT = "TIMEOUT"
    DENIED = "DENIED"
    NO_DATA = "NO_DATA"
    UNKNOWN = "UNKNOWN"


class ErrorCode(str, Enum):
    """错误码。对应文档 11.4 的表 —— 关键信息是「是否可重试」。"""

    TOOL_NOT_FOUND = "TOOL_NOT_FOUND"          # 不可重试
    INVALID_ARGUMENTS = "INVALID_ARGUMENTS"    # 不可重试，修正参数后可再调
    POLICY_DENIED = "POLICY_DENIED"            # 不可重试，且必须进审计
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"        # 不可重试，任务要收尾
    TASK_TIMEOUT = "TASK_TIMEOUT"              # 不可重试，整单超时，不再发起新调用
    TASK_CANCELLED = "TASK_CANCELLED"          # 不可重试，调用方取消了任务
    TOOL_TIMEOUT = "TOOL_TIMEOUT"              # 看幂等性
    UPSTREAM_UNAVAILABLE = "UPSTREAM_UNAVAILABLE"  # 可有界重试
    UNKNOWN_OUTCOME = "UNKNOWN_OUTCOME"        # 先 reconcile，禁止直接重试
    INTERNAL_ERROR = "INTERNAL_ERROR"


# 文档 9.6：「只对可安全重试的错误启用重试」。
# 用一张显式的表来表达这件事，比散在各处写 if 可靠得多。
RETRYABLE: frozenset[ErrorCode] = frozenset({
    ErrorCode.UPSTREAM_UNAVAILABLE,
    ErrorCode.TOOL_TIMEOUT,
})


# 文档 9.5：UNKNOWN 不等于 FAILED，绝不允许因为「看起来像失败」就重放。
NEVER_REPLAY: frozenset[ErrorCode] = frozenset({
    ErrorCode.UNKNOWN_OUTCOME,
    ErrorCode.POLICY_DENIED,
    ErrorCode.BUDGET_EXCEEDED,
})
