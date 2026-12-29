"""Loki 日志查询工具（真实只读数据源）。

复用 MockLogTool 的 tool name、参数校验和脱敏规则，只把数据来源换成 Loki：
  - service 通过白名单映射到容器标签值，模型不能拼任意 LogQL；
  - level 走 Loki 标签，limit 越界直接拒绝；
  - 服务已接入但窗口内无匹配日志 -> SUCCEEDED + 空 entries（有效反证）；
  - 未接入的服务 -> NO_DATA；Loki 超时/5xx -> 可重试错误。
"""

import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import httpx

from app.domain.enums import ErrorCode, ToolStatus
from app.tools.base import AgentTool, ToolResult
from app.tools.mock_log_tool import DEFAULT_LIMIT, MAX_LIMIT, _redact

DEFAULT_TIMEOUT_SECONDS = 8.0
DEFAULT_LOG_WINDOW_MINUTES = 30

_LEVEL_RE = re.compile(r"\s(ERROR|WARN|WARNING|INFO|DEBUG|TRACE)\s")


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _fmt_ts(ns: str | int) -> str:
    return datetime.fromtimestamp(int(ns) / 1e9, tz=timezone.utc).isoformat().replace(
        "+00:00", "Z"
    )


@dataclass
class LokiLogTool(AgentTool):
    base_url: str = "http://127.0.0.1:3100"
    services: dict[str, str] = field(default_factory=lambda: {"seatflow": "seatflow-app"})
    label_name: str = "container"
    window_minutes: int = DEFAULT_LOG_WINDOW_MINUTES
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    transport: httpx.AsyncBaseTransport | None = None

    name: str = "query_logs"
    description: str = (
        "按服务查询真实应用日志，用于拿到具体异常类型和堆栈。"
        "与 query_metrics 的分工：指标只说明'哪个现象在恶化'，本工具说明'为什么恶化'。"
        "已知服务名但不知道异常类型时应调用本工具。level 省略时返回全部级别。"
    )
    input_schema: dict[str, Any] = field(default_factory=lambda: {
        "type": "object",
        "properties": {
            "service": {
                "type": "string",
                "description": "已接入日志平台的服务名，如 seatflow",
            },
            "level": {"type": "string", "enum": ["ERROR", "WARN"]},
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": MAX_LIMIT,
                "description": f"最多返回多少条，默认 {DEFAULT_LIMIT}，上限 {MAX_LIMIT}",
            },
        },
        "required": ["service"],
    })

    async def execute(self, **kwargs: Any) -> ToolResult:
        service = kwargs.get("service")
        level = kwargs.get("level")
        limit = kwargs.get("limit", DEFAULT_LIMIT)

        if not isinstance(service, str) or not service.strip():
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INVALID_ARGUMENTS,
                message="service 为必填且不能为空字符串",
            )
        if level not in (None, "ERROR", "WARN"):
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INVALID_ARGUMENTS,
                message="level 只能是 ERROR 或 WARN，或省略",
            )
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_LIMIT:
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INVALID_ARGUMENTS,
                message=f"limit 必须是 1 到 {MAX_LIMIT} 之间的整数，请缩小范围后重试",
            )

        service = service.strip()
        container = self.services.get(service)
        if container is None:
            return ToolResult(
                status=ToolStatus.NO_DATA,
                message=(
                    f"日志库里没有 {service} 这个服务（未接入 Loki 或名字不对），"
                    f"当前已接入：{', '.join(self.services)}"
                ),
            )

        selector = f'{self.label_name}="{_escape_label(container)}"'
        if level:
            selector += f', level="{level}"'
        query = "{" + selector + "}"
        end = time.time()
        start = end - self.window_minutes * 60
        url = f"{self.base_url.rstrip('/')}/loki/api/v1/query_range"
        params = {
            "query": query,
            "start": str(int(start * 1e9)),
            "end": str(int(end * 1e9)),
            "limit": limit + 1,
            "direction": "backward",
        }
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout_seconds, transport=self.transport
            ) as client:
                resp = await client.get(url, params=params)
        except httpx.TimeoutException:
            return ToolResult(
                status=ToolStatus.TIMEOUT,
                error_code=ErrorCode.TOOL_TIMEOUT,
                message="Loki 查询超时，请缩小时间窗口或减少返回条数",
            )
        except httpx.HTTPError:
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.UPSTREAM_UNAVAILABLE,
                message="无法连接 Loki，请检查 LOKI_URL 或稍后重试",
            )
        if resp.status_code >= 500:
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.UPSTREAM_UNAVAILABLE,
                message=f"Loki 暂时不可用（HTTP {resp.status_code}）",
            )
        if resp.status_code != 200:
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INTERNAL_ERROR,
                message=f"Loki 拒绝了本次查询（HTTP {resp.status_code}）",
            )
        try:
            payload = resp.json()
        except ValueError:
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.UPSTREAM_UNAVAILABLE,
                message="Loki 返回了无法解析的响应",
            )
        if payload.get("status") != "success":
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INTERNAL_ERROR,
                message=f"Loki 查询失败：{str(payload.get('error', 'unknown'))[:200]}",
            )

        raw: list[dict[str, Any]] = []
        for stream in (payload.get("data") or {}).get("result") or []:
            labels = stream.get("stream") or {}
            for ns, line in stream.get("values") or []:
                raw.append({"ns": ns, "line": line, "labels": labels})
        raw.sort(key=lambda item: int(item["ns"]), reverse=True)
        returned = raw[:limit]
        entries = []
        for item in returned:
            line = str(item["line"])
            labels = item["labels"]
            entry_level = labels.get("level")
            if not entry_level:
                m = _LEVEL_RE.search(line)
                entry_level = m.group(1) if m else "INFO"
            # 查询条件按 level 标签过滤，返回体再兜底核对一次
            if level and entry_level != level:
                continue
            entries.append({
                "ts": _fmt_ts(item["ns"]),
                "level": entry_level,
                "message": _redact(line),
            })
        return ToolResult(
            status=ToolStatus.SUCCEEDED,
            data={
                "entries": entries,
                "total_matched": len(raw),
                "returned": len(entries),
                "truncated": len(raw) > limit,
            },
            safe_summary=(
                f"{service} level={level or 'ALL'} 命中 {len(raw)} 条，"
                f"返回 {len(entries)} 条真实日志"
            ),
        )
