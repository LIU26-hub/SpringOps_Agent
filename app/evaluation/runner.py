"""评估执行器：给每个案例装好工具和 Investigator，跑一次调查再打分。

和真实 API 调用的差别只有两处：
  1. 工具数据集换成该案例专属的（每个案例一个独立现场）；
  2. 不落数据库（store 不传），评估只关心结果和代价。
"""

import time
from typing import Callable

from app.agent.investigator import Investigator
from app.agent.llm_client import LLMClient
from app.evaluation.datasets.cases import EvalCase
from app.evaluation.metrics import CaseMetrics, score_case
from app.harness.budget import ExecutionBudget
from app.harness.policy_engine import PolicyEngine
from app.harness.task_control import TaskControl
from app.harness.tool_registry import ToolRegistry
from app.tools.base import MockMetricsTool
from app.tools.mock_log_tool import MockLogTool


def build_investigator(case: EvalCase, client: LLMClient,
                       control: TaskControl | None = None) -> Investigator:
    registry = ToolRegistry()
    registry.register(MockMetricsTool(dataset=dict(case.metrics)))
    registry.register(MockLogTool(dataset=dict(case.logs)))
    return Investigator(
        client=client,
        registry=registry,
        budget=ExecutionBudget.from_env(),
        policy=PolicyEngine.of("query_metrics", "query_logs"),
        control=control or TaskControl.from_env(),
    )


async def run_case(case: EvalCase, client: LLMClient) -> CaseMetrics:
    investigator = build_investigator(case, client)
    start = time.perf_counter()
    result = await investigator.run(case.symptom, service=case.service)
    duration_ms = int((time.perf_counter() - start) * 1000)
    return score_case(case, result, duration_ms)


async def run_suite(cases: tuple[EvalCase, ...] | list[EvalCase],
                    client_factory: Callable[[], LLMClient]) -> list[CaseMetrics]:
    """每个案例单独创建客户端（真实场景下是同一个配置，测试里可以是不同脚本）。"""
    return [await run_case(case, client_factory()) for case in cases]
