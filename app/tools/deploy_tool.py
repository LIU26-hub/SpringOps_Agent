"""发布/变更记录查询工具（mock 版，对应文档 FR-007 和 14.3 的变更查询能力）。

异常出现的时间点附近有没有发布、回滚或配置变更，是故障排查里最值钱的一条线索。
它和 query_metrics / query_logs 同样是只读工具：
  - 查不到这个服务的发布记录 -> NO_DATA（可能没接发布系统，或服务名写错）
  - 服务有记录但 events 为空       -> SUCCEEDED + 空数组（这是一条有效反证：同期没有发布）
以后接真实发布系统时，只换 dataset 来源，name / input_schema / 状态语义都不变。
"""

from dataclasses import dataclass, field
from typing import Any

from app.domain.enums import ErrorCode, ToolStatus
from app.tools.base import AgentTool, ToolResult


@dataclass
class MockDeploymentTool(AgentTool):
    dataset: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    name: str = "query_deployments"
    description: str = (
        "按服务查询发布、回滚和配置变更记录，用于核对异常开始时间前后是否存在变更。"
        "返回的 events 每条包含 ts、version、action（deploy/rollback/config_change）、operator、summary。"
        "events 为空表示该服务没有发布或变更记录。判断是否为部署回归时优先调用本工具。"
    )
    input_schema: dict[str, Any] = field(default_factory=lambda: {
        "type": "object",
        "properties": {
            "service": {
                "type": "string",
                "description": "服务名，必须与部署名一致，如 order-service",
            },
        },
        "required": ["service"],
    })

    async def execute(self, **kwargs: Any) -> ToolResult:
        service = kwargs.get("service")
        if not isinstance(service, str) or not service.strip():
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INVALID_ARGUMENTS,
                message="service 为必填且不能为空字符串",
            )

        events = self.dataset.get(service)
        if events is None:
            return ToolResult(
                status=ToolStatus.NO_DATA,
                message=(
                    f"发布记录里没有 {service} 这个服务（可能未接入发布系统或名字不对），"
                    "请先确认服务名，或改用 query_logs / query_git_changes"
                ),
            )
        return ToolResult(
            status=ToolStatus.SUCCEEDED,
            data={"events": events, "total": len(events)},
            safe_summary=f"{service} 返回 {len(events)} 条发布/变更记录",
        )
