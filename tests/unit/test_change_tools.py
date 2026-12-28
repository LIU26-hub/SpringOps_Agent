"""发布/变更类工具的离线测试：状态语义、参数校验、截断与空结果。"""

import pytest

from app.domain.enums import ErrorCode, ToolStatus
from app.tools.base import MockMetricsTool
from app.tools.deploy_tool import MockDeploymentTool
from app.tools.git_tool import MockGitTool

DEPLOYMENTS = {
    "order-service": [
        {"ts": "10:02", "version": "v2.4.0", "action": "deploy", "operator": "ci-bot",
         "summary": "release v2.4.0"},
        {"ts": "10:24", "version": "v2.3.9", "action": "rollback", "operator": "oncall",
         "summary": "rollback due to errors"},
    ],
    "payment-service": [],
}

GIT_CHANGES = {
    "order-service": [
        {"ts": "10:01", "commit": "a1b2c3d", "author": "dev-li",
         "message": "refactor OrderController validation", "files": ["OrderController.java"]},
        {"ts": "09:20", "commit": "b2c3d4e", "author": "dev-wang",
         "message": "add order audit log", "files": ["OrderAudit.java"]},
    ],
}


async def test_deployment_query_returns_events():
    tool = MockDeploymentTool(dataset=DEPLOYMENTS)
    result = await tool.execute(service="order-service")
    assert result.status is ToolStatus.SUCCEEDED
    assert result.data["total"] == 2
    assert result.data["events"][0]["version"] == "v2.4.0"


async def test_deployment_empty_history_is_success_negative_evidence():
    """service 已接入发布系统但没有发布记录 -> 空数组，而不是 NO_DATA。"""
    tool = MockDeploymentTool(dataset=DEPLOYMENTS)
    result = await tool.execute(service="payment-service")
    assert result.status is ToolStatus.SUCCEEDED
    assert result.data["events"] == []


async def test_deployment_unknown_service_is_no_data():
    tool = MockDeploymentTool(dataset=DEPLOYMENTS)
    result = await tool.execute(service="ghost-service")
    assert result.status is ToolStatus.NO_DATA
    assert result.error_code is None


@pytest.mark.parametrize("kwargs", [{}, {"service": ""}, {"service": "   "}])
async def test_deployment_missing_service_is_invalid_arguments(kwargs):
    tool = MockDeploymentTool(dataset=DEPLOYMENTS)
    result = await tool.execute(**kwargs)
    assert result.status is ToolStatus.FAILED
    assert result.error_code is ErrorCode.INVALID_ARGUMENTS


async def test_git_query_returns_truncated_entries():
    tool = MockGitTool(dataset=GIT_CHANGES)
    result = await tool.execute(service="order-service", limit=1)
    assert result.status is ToolStatus.SUCCEEDED
    assert result.data["total_matched"] == 2
    assert result.data["returned"] == 1
    assert result.data["truncated"] is True
    assert result.data["entries"][0]["commit"] == "a1b2c3d"


async def test_git_empty_changes_is_success_not_no_data():
    tool = MockGitTool(dataset={"order-service": []})
    result = await tool.execute(service="order-service")
    assert result.status is ToolStatus.SUCCEEDED
    assert result.data["entries"] == []
    assert result.data["truncated"] is False


async def test_git_unknown_service_is_no_data():
    tool = MockGitTool(dataset=GIT_CHANGES)
    result = await tool.execute(service="ghost-service")
    assert result.status is ToolStatus.NO_DATA


@pytest.mark.parametrize("kwargs", [{}, {"service": ""}, {"service": "  "}])
async def test_git_missing_service_is_invalid_arguments(kwargs):
    tool = MockGitTool(dataset=GIT_CHANGES)
    result = await tool.execute(**kwargs)
    assert result.status is ToolStatus.FAILED
    assert result.error_code is ErrorCode.INVALID_ARGUMENTS


@pytest.mark.parametrize("bad_limit", [0, -1, 51, "10", True])
async def test_git_limit_out_of_range_is_rejected_not_clamped(bad_limit):
    tool = MockGitTool(dataset=GIT_CHANGES)
    result = await tool.execute(service="order-service", limit=bad_limit)
    assert result.status is ToolStatus.FAILED
    assert result.error_code is ErrorCode.INVALID_ARGUMENTS


def test_metrics_schema_exposes_case_metrics():
    schema = MockMetricsTool().input_schema
    metric_enum = schema["properties"]["metric"]["enum"]
    for name in ("error_rate", "p95_latency_ms", "pod_restart", "cpu_usage_percent",
                 "memory_usage_percent", "db_pool_pending", "mq_backlog"):
        assert name in metric_enum
