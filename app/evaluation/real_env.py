"""真实评估环境的装配：配置、工具注册表、Investigator 构造与执行。"""

import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from app.agent.investigator import InvestigationResult, Investigator
from app.agent.llm_client import LLMClient
from app.evaluation.datasets.cases import EvalCase
from app.evaluation.metrics import CaseMetrics, score_case
from app.harness.budget import ExecutionBudget
from app.harness.policy_engine import PolicyEngine
from app.harness.task_control import TaskControl
from app.harness.tool_registry import ToolRegistry
from app.tools.deploy_tool import MockDeploymentTool
from app.tools.git_tool import GitChangesTool
from app.tools.loki_tool import LokiLogTool
from app.tools.prometheus_tool import PrometheusMetricsTool


def parse_git_repo_allowlist(raw: str) -> dict[str, str]:
    """解析 GIT_REPO_ALLOWLIST：支持 `service=path`，也支持只写路径（末级目录名作服务名）。

    多个条目用分号或换行分隔；路径本身用冒号/反斜杠，不会和 `=` 冲突。
    """
    repos: dict[str, str] = {}
    for entry in raw.replace("\n", ";").split(";"):
        entry = entry.strip()
        if not entry:
            continue
        if "=" in entry:
            service, path = entry.split("=", 1)
            service = service.strip()
            path = path.strip()
        else:
            path = entry
            service = Path(path.rstrip("/\\")).name
        if service and path:
            repos[service] = path
    return repos


def _parse_mapping(raw: str) -> dict[str, str]:
    return parse_git_repo_allowlist(raw)


@dataclass(frozen=True)
class RealEnvConfig:
    prometheus_url: str = "http://127.0.0.1:9090"
    loki_url: str = "http://127.0.0.1:3100"
    prometheus_services: tuple[str, ...] = ("seatflow",)
    loki_services: dict[str, str] = field(
        default_factory=lambda: {"seatflow": "seatflow-app"}
    )
    git_repos: dict[str, str] = field(default_factory=dict)
    metric_window_minutes: int = 10
    log_window_minutes: int = 30

    @classmethod
    def from_env(
        cls,
        git_repos: dict[str, str] | None = None,
        prometheus_url: str | None = None,
        loki_url: str | None = None,
    ) -> "RealEnvConfig":
        services_raw = os.getenv("PROMETHEUS_SERVICES", "seatflow")
        services = tuple(s.strip() for s in services_raw.split(",") if s.strip())
        if not services:
            services = ("seatflow",)
        loki_raw = os.getenv("LOKI_CONTAINER_MAP", "")
        loki_services = (
            _parse_mapping(loki_raw)
            if loki_raw.strip()
            else {"seatflow": "seatflow-app"}
        )
        repos = parse_git_repo_allowlist(os.getenv("GIT_REPO_ALLOWLIST", ""))
        repos.update(git_repos or {})
        return cls(
            prometheus_url=prometheus_url or os.getenv(
                "PROMETHEUS_URL", "http://127.0.0.1:9090"
            ),
            loki_url=loki_url or os.getenv("LOKI_URL", "http://127.0.0.1:3100"),
            prometheus_services=services,
            loki_services=loki_services,
            git_repos=repos,
        )


def build_real_registry(config: RealEnvConfig) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(PrometheusMetricsTool(
        base_url=config.prometheus_url,
        services=config.prometheus_services,
        default_window_minutes=config.metric_window_minutes,
    ))
    registry.register(LokiLogTool(
        base_url=config.loki_url,
        services=dict(config.loki_services),
        window_minutes=config.log_window_minutes,
    ))
    registry.register(GitChangesTool(repo_map=dict(config.git_repos)))
    # 当前 SeatFlow 没接发布系统：服务未接入时如实返回 NO_DATA，不伪造“没有发布”
    registry.register(MockDeploymentTool(dataset={}))
    return registry


def build_real_investigator(
    case: EvalCase,
    client: LLMClient,
    config: RealEnvConfig,
    control: TaskControl | None = None,
) -> Investigator:
    return Investigator(
        client=client,
        registry=build_real_registry(config),
        budget=ExecutionBudget.from_env(),
        policy=PolicyEngine.of(
            "query_metrics", "query_logs", "query_deployments", "query_git_changes"
        ),
        control=control or TaskControl.from_env(),
    )


async def run_real_case(
    case: EvalCase,
    client: LLMClient,
    config: RealEnvConfig,
) -> tuple[CaseMetrics, InvestigationResult]:
    investigator = build_real_investigator(case, client, config)
    start = time.perf_counter()
    result = await investigator.run(case.symptom, service=case.service)
    duration_ms = int((time.perf_counter() - start) * 1000)
    return score_case(case, result, duration_ms), result


async def run_real_suite(
    cases: tuple[EvalCase, ...] | list[EvalCase],
    client_factory: Callable[[], LLMClient],
    config: RealEnvConfig,
) -> list[tuple[CaseMetrics, InvestigationResult]]:
    return [await run_real_case(case, client_factory(), config) for case in cases]
