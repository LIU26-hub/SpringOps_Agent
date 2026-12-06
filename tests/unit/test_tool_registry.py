"""注册表与工具协议的单元测试。

文档 15.1：「每实现一个模块，都写至少一个单元测试和一个失败场景测试」。
注意失败场景测试的数量这里超过了正常路径 —— 权限系统的可靠性
恰恰只由那些"不该发生的事没发生"的测试保证。

跑法：  .venv\\Scripts\\python.exe -m pytest tests/unit -v
        （必须用 venv 里的解释器，全局 Python 没装 pytest）
"""

import json

import pytest

from app.domain.enums import ErrorCode, ToolStatus
from app.harness.tool_registry import ToolRegistry, ToolRegistryError
from app.tools.base import AgentTool, MockMetricsTool, ToolResult
from app.tools.mock_log_tool import MockLogTool

DEMO_DATA = {
    ("order-service", "error_rate"): [
        {"ts": "10:00", "value": 0.004},
        {"ts": "10:10", "value": 0.124},
    ],
}


def make_registry() -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(MockMetricsTool(dataset=dict(DEMO_DATA)))
    return reg


# ---------------------------------------------------------------- 正常路径
def test_lookup_hits_registered_tool():
    reg = make_registry()
    assert reg.lookup("query_metrics") is not None
    assert reg.allowed_names == {"query_metrics"}


def test_schema_is_generated_from_tool_not_written_by_hand():
    """这条测试锁住第 2 步的那个设计缺陷：allowlist 和 schema 不可能再不同步。"""
    reg = make_registry()
    schemas = reg.schemas()
    assert len(schemas) == len(reg.allowed_names)
    names_in_schema = {s["function"]["name"] for s in schemas}
    assert names_in_schema == set(reg.allowed_names)


async def test_execute_returns_matching_series():
    tool = MockMetricsTool(dataset=dict(DEMO_DATA))
    result = await tool.execute(service="order-service", metric="error_rate", window_minutes=10)
    assert result.status is ToolStatus.SUCCEEDED
    assert result.data["series"][1]["value"] == 0.124


# ---------------------------------------------------------------- 失败路径
def test_unregistered_tool_lookup_returns_none():
    """文档 9.2 第一道关。None 之后由 ExecutionManager 转成 TOOL_NOT_FOUND，
    注册表自己不决定怎么处理 —— 它只回答"有没有"。"""
    reg = make_registry()
    assert reg.lookup("execute_shell") is None


def test_duplicate_name_is_rejected():
    """后注册静默覆盖 = 权限悄悄扩大，必须炸。"""
    reg = make_registry()
    with pytest.raises(ToolRegistryError, match="重复"):
        reg.register(MockMetricsTool(dataset={}))


def test_tool_without_name_is_rejected():
    class Nameless(AgentTool):
        name = ""
        input_schema = {"type": "object", "properties": {}}

        async def execute(self, **kwargs):  # pragma: no cover
            return ToolResult(status=ToolStatus.SUCCEEDED)

    with pytest.raises(ToolRegistryError, match="非空 name"):
        ToolRegistry().register(Nameless())


def test_missing_abstract_execute_cannot_be_instantiated():
    """ABC 的价值在这里：漏实现的方法在实例化时就炸，不是等到线上被调用。"""
    class Broken(AgentTool):
        name = "broken"
        input_schema = {"type": "object", "properties": {}}

    with pytest.raises(TypeError):
        Broken()


@pytest.mark.parametrize(
    "kwargs,expected_status,expected_error",
    [
        # 查不到数据不是故障：NO_DATA 且没有 error_code，
        # 这个区别让模型知道"换个指标名"而不是"重试一次"
        ({"service": "order-service", "metric": "not_in_lab", "window_minutes": 10},
         ToolStatus.NO_DATA, None),
        # 缺参数属于 ValidationError（文档 9.5）：可修正，不该重试
        ({"service": "order-service"}, ToolStatus.FAILED, ErrorCode.INVALID_ARGUMENTS),
    ],
)
async def test_business_and_validation_errors_are_distinguishable(kwargs, expected_status, expected_error):
    tool = MockMetricsTool(dataset=dict(DEMO_DATA))
    result = await tool.execute(**kwargs)
    assert result.status is expected_status
    assert result.error_code is expected_error


async def test_tool_message_leaks_no_python_objects():
    """回填给模型的必须是纯 JSON 可序列化结构，且不含 execution_id 之外的内部字段。"""
    tool = MockMetricsTool(dataset=dict(DEMO_DATA))
    result = await tool.execute(service="order-service", metric="error_rate", window_minutes=10)
    payload = result.as_tool_message()
    assert set(payload) == {"status", "data", "error_code", "message"}
    assert result.execution_id is None  # 工具无权给自己盖执行凭证


async def test_default_reconcile_is_conservative():
    """ADR-007：对账不确定时必须停在 UNKNOWN，绝不允许猜 SUCCEEDED。"""
    tool = MockMetricsTool(dataset={})
    assert await tool.reconcile({}) is ToolStatus.UNKNOWN


# ================================================================ 第二个工具
# 这批测试的全部意义在于验证一件事：加它的时候没有改动 registry 的任何一行代码。

DEMO_LOGS = {
    "order-service": [
        {"ts": "10:07", "level": "ERROR",
         "message": "java.lang.NullPointerException at OrderController.java:88"},
        {"ts": "10:08", "level": "ERROR",
         "message": "connection refused redis://10.0.0.5:6379 password=Sup3rSecret"},
        {"ts": "10:09", "level": "WARN",
         "message": "slow query 1.9s, contact ops@example.com"},
    ],
    "seatflow-api": [
        {"ts": "10:00", "level": "INFO", "message": "startup complete"},
    ],
}


def make_two_tool_registry() -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(MockMetricsTool(dataset=dict(DEMO_DATA)))
    reg.register(MockLogTool(dataset=DEMO_LOGS))
    return reg


def test_two_tools_registered_together():
    """白名单和 schema 都是注册表的派生产物，不需要任何手工同步。"""
    reg = make_two_tool_registry()
    assert len(reg.schemas()) == 2
    assert reg.allowed_names == {"query_metrics", "query_logs"}
    # 发给模型的 tools 数组里，名字必须和 allowlist 完全一致
    assert {s["function"]["name"] for s in reg.schemas()} == set(reg.allowed_names)


async def test_log_query_returns_matching_level():
    tool = MockLogTool(dataset=DEMO_LOGS)
    result = await tool.execute(service="order-service", level="ERROR")
    assert result.status is ToolStatus.SUCCEEDED
    assert result.data["total_matched"] == 2
    assert result.data["truncated"] is False
    assert all(e["level"] == "ERROR" for e in result.data["entries"])


async def test_log_unknown_service_is_no_data():
    """服务名根本不认识 —— 语义是"这个方向不存在"，不是"查询失败"。"""
    tool = MockLogTool(dataset=DEMO_LOGS)
    result = await tool.execute(service="ghost-service")
    assert result.status is ToolStatus.NO_DATA
    assert result.error_code is None
    assert "未接入" in result.message or "确认服务名" in result.message


async def test_log_validation_happens_before_dataset_lookup():
    """全片最重要的一条测试。

    service 缺失时如果先去查 dataset，会拿到 None，
    于是错误地返回 NO_DATA ——「该服务没有日志」。
    模型会把这句假话写进 findings，从而排除掉一条本应存在的证据。
    所以这里断言的不仅是状态码，还包括措辞：绝不能出现"没有日志"。
    """
    tool = MockLogTool(dataset=DEMO_LOGS)
    result = await tool.execute()
    assert result.status is ToolStatus.FAILED
    assert result.error_code is ErrorCode.INVALID_ARGUMENTS
    assert "没有" not in result.message

    # 空串同样属于参数非法，而不是"查了但没数据"
    blank = await tool.execute(service="   ")
    assert blank.status is ToolStatus.FAILED
    assert blank.error_code is ErrorCode.INVALID_ARGUMENTS


async def test_log_empty_result_is_success_not_no_data():
    """服务有日志、但没有 ERROR：这是一条有效反证，必须返回空数组而不是 NO_DATA。"""
    tool = MockLogTool(dataset=DEMO_LOGS)
    result = await tool.execute(service="seatflow-api", level="ERROR")
    assert result.status is ToolStatus.SUCCEEDED
    assert result.data["entries"] == []
    assert result.data["total_matched"] == 0


@pytest.mark.parametrize("bad_limit", [500, 0, -1, "200"])
async def test_log_limit_out_of_range_is_rejected_not_clamped(bad_limit):
    """越界必须拒绝。夹小会让模型误以为看到了全量，从而对错误种类是否收敛下错结论。"""
    tool = MockLogTool(dataset=DEMO_LOGS)
    result = await tool.execute(service="order-service", limit=bad_limit)
    assert result.status is ToolStatus.FAILED
    assert result.error_code is ErrorCode.INVALID_ARGUMENTS


async def test_log_truncation_is_reported_to_model():
    """被截断时必须如实告知，否则模型会把前 1 条当成全部。"""
    tool = MockLogTool(dataset=DEMO_LOGS)
    result = await tool.execute(service="order-service", limit=1)
    assert result.data["returned"] == 1
    assert result.data["total_matched"] == 3
    assert result.data["truncated"] is True


async def test_log_secrets_never_reach_the_model():
    """文档 12.3：结果进模型前脱敏。断言的是序列化后的 payload，不是 Python 对象。"""
    tool = MockLogTool(dataset=DEMO_LOGS)
    result = await tool.execute(service="order-service")
    payload = json.dumps(result.as_tool_message(), ensure_ascii=False)
    assert "Sup3rSecret" not in payload
    assert "ops@example.com" not in payload
    assert "[REDACTED]" in payload and "[email]" in payload
