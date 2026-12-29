"""Prometheus 指标查询工具（真实只读数据源）。

工具名和参数协议与 MockMetricsTool 保持一致，只替换取数方式：
  - 参数先校验，再查上游；
  - 服务名走白名单，指标名走白名单；
  - PromQL 模板固定，模型不能注入任意 PromQL；
  - 上游超时/5xx 转成可重试的 UPSTREAM_UNAVAILABLE，空结果转成 NO_DATA。

SeatFlow 当前暴露的是 Micrometer 默认指标，没有 HTTP histogram bucket，
因此 p95_latency_ms 会如实地返回 NO_DATA，而不是用平均值冒充 P95。
"""

import math
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

import httpx

from app.domain.enums import ErrorCode, ToolStatus
from app.tools.base import AgentTool, METRIC_NAMES, ToolResult

DEFAULT_WINDOW_MINUTES = 10
MAX_WINDOW_MINUTES = 60
DEFAULT_TIMEOUT_SECONDS = 8.0


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _fmt_ts(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _build_query(metric: str, service: str, window: str, service_label: str) -> str | None:
    """固定模板的 PromQL 映射；返回 None 表示该指标在当前环境没有可用映射。"""
    svc = f'{service_label}="{_escape_label(service)}"'
    if metric == "error_rate":
        total = f'sum(rate(http_server_requests_seconds_count{{{svc}}}[{window}]))'
        errors = (
            'sum(rate(http_server_requests_seconds_count{'
            f'{svc},status=~"5.."}}[{window}])) or vector(0)'
        )
        # 左侧乘以 0 保证“没有任何请求”时整个表达式仍为空，而不是伪造 0% 错误率
        return f"{total} * 0 + ({errors}) / clamp_min({total}, 1e-9)"
    if metric == "p95_latency_ms":
        return (
            f'histogram_quantile(0.95, sum by (le) '
            f'(rate(http_server_requests_seconds_bucket{{{svc}}}[{window}]))) * 1000'
        )
    if metric == "pod_restart":
        return f"sum(kube_pod_container_status_restarts_total{{{svc}}})"
    if metric == "cpu_usage_percent":
        return f"100 * avg(process_cpu_usage{{{svc}}})"
    if metric == "memory_usage_percent":
        used = f'sum(jvm_memory_used_bytes{{{svc},area="heap"}})'
        maximum = f'sum(jvm_memory_max_bytes{{{svc},area="heap"}})'
        return f"100 * {used} / clamp_min({maximum}, 1)"
    if metric == "db_pool_pending":
        return f"sum(hikaricp_connections_pending{{{svc}}})"
    if metric == "mq_backlog":
        return f'sum(seatflow_notification_outbox{{{svc},status="PENDING"}})'
    return None


def _parse_points(payload: dict[str, Any]) -> list[dict[str, Any]]:
    result = (payload.get("data") or {}).get("result") or []
    points: list[dict[str, Any]] = []
    for series in result:
        for ts, raw in series.get("values") or []:
            try:
                value = float(raw)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(value):
                continue
            points.append({"ts": _fmt_ts(float(ts)), "value": round(value, 6)})
    points.sort(key=lambda p: p["ts"])
    return points


@dataclass
class PrometheusMetricsTool(AgentTool):
    base_url: str = "http://127.0.0.1:9090"
    services: tuple[str, ...] = ("seatflow",)
    service_label: str = "application"
    default_window_minutes: int = DEFAULT_WINDOW_MINUTES
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    transport: httpx.AsyncBaseTransport | None = None
    query_builder: Callable[[str, str, str, str], str | None] = _build_query

    name: str = "query_metrics"
    description: str = (
        "查询已接入 Prometheus 的 Spring Boot 服务运行指标。仅支持白名单指标："
        "error_rate（5xx 比例）、p95_latency_ms（P95 延迟）、pod_restart（实例重启次数）、"
        "cpu_usage_percent（CPU 使用率）、memory_usage_percent（内存使用率）、"
        "db_pool_pending（等待数据库连接的线程数）、mq_backlog（消息队列积压条数）。"
    )
    input_schema: dict[str, Any] = field(default_factory=lambda: {
        "type": "object",
        "properties": {
            "service": {"type": "string", "description": "已接入的服务名，如 seatflow"},
            "metric": {"type": "string", "enum": list(METRIC_NAMES)},
            "window_minutes": {"type": "integer", "minimum": 1, "maximum": MAX_WINDOW_MINUTES},
        },
        "required": ["service", "metric", "window_minutes"],
    })

    async def execute(self, **kwargs: Any) -> ToolResult:
        service = kwargs.get("service")
        metric = kwargs.get("metric")
        window_minutes = kwargs.get("window_minutes", self.default_window_minutes)

        if not isinstance(service, str) or not service.strip():
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INVALID_ARGUMENTS,
                message="service 为必填且不能为空字符串",
            )
        if not isinstance(metric, str) or metric not in METRIC_NAMES:
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INVALID_ARGUMENTS,
                message=f"metric 必须是白名单指标之一：{', '.join(METRIC_NAMES)}",
            )
        if (not isinstance(window_minutes, int) or isinstance(window_minutes, bool)
                or not 1 <= window_minutes <= MAX_WINDOW_MINUTES):
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INVALID_ARGUMENTS,
                message=f"window_minutes 必须是 1 到 {MAX_WINDOW_MINUTES} 之间的整数",
            )

        service = service.strip()
        if service not in self.services:
            return ToolResult(
                status=ToolStatus.NO_DATA,
                message=(
                    f"指标库里没有 {service} 这个服务（未接入 Prometheus 或名字不对），"
                    f"当前已接入：{', '.join(self.services)}"
                ),
            )

        query = self.query_builder(
            metric, service, f"{window_minutes}m", self.service_label
        )
        if query is None:
            return ToolResult(
                status=ToolStatus.NO_DATA,
                message=f"服务 {service} 的 {metric} 指标当前环境没有对应采集数据",
            )

        end = time.time()
        start = end - window_minutes * 60
        step = max(15, window_minutes * 60 // 12)
        url = f"{self.base_url.rstrip('/')}/api/v1/query_range"
        params = {"query": query, "start": start, "end": end, "step": step}
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout_seconds, transport=self.transport
            ) as client:
                resp = await client.get(url, params=params)
        except httpx.TimeoutException:
            return ToolResult(
                status=ToolStatus.TIMEOUT,
                error_code=ErrorCode.TOOL_TIMEOUT,
                message="Prometheus 查询超时，请缩小时间范围后重试",
            )
        except httpx.HTTPError:
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.UPSTREAM_UNAVAILABLE,
                message="无法连接 Prometheus，请检查 PROMETHEUS_URL 或稍后重试",
            )
        if resp.status_code >= 500:
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.UPSTREAM_UNAVAILABLE,
                message=f"Prometheus 暂时不可用（HTTP {resp.status_code}）",
            )
        if resp.status_code != 200:
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INTERNAL_ERROR,
                message=f"Prometheus 拒绝了本次查询（HTTP {resp.status_code}）",
            )
        try:
            payload = resp.json()
        except ValueError:
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.UPSTREAM_UNAVAILABLE,
                message="Prometheus 返回了无法解析的响应",
            )
        if payload.get("status") != "success":
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INTERNAL_ERROR,
                message=f"Prometheus 查询失败：{str(payload.get('error', 'unknown'))[:200]}",
            )

        points = _parse_points(payload)
        if not points:
            return ToolResult(
                status=ToolStatus.NO_DATA,
                message=(
                    f"Prometheus 中没有查到 {service} 的 {metric} 数据"
                    "（可能当前时间窗口无请求、未开启 histogram 或指标未采集）"
                ),
            )
        return ToolResult(
            status=ToolStatus.SUCCEEDED,
            data={"series": points},
            safe_summary=f"{service}.{metric} 返回 {len(points)} 个真实数据点",
        )
