"""FastAPI 入口：把 Investigator 包成 HTTP 服务。

跑法：  .venv\\Scripts\\python.exe -m uvicorn app.api.main:app --port 8000

接口对应文档 11.1：
  POST /api/v1/incidents                  创建任务（立即返回 taskId，后台跑调查）
  GET  /api/v1/incidents/{taskId}         任务状态
  POST /api/v1/incidents/{taskId}/cancel  取消任务（踩 TaskControl 的取消开关）
  GET  /api/v1/incidents/{taskId}/events  状态变化和审计事件
  GET  /api/v1/incidents/{taskId}/executions  每条工具调用记录（exec_xxx）
  GET  /api/v1/incidents/{taskId}/evidence    报告引用的证据列表
  GET  /api/v1/incidents/{taskId}/report  诊断报告
  GET  /health/live, /health/ready        存活 / 就绪探针

为什么用 BackgroundTasks 而不是在请求里 await 调查？
一次调查要调模型好几轮、几十秒。让 HTTP 请求等几十秒，客户端早超时了。
正确姿势是"接单就返回"，调查在后台跑，客户端拿 taskId 来轮询 ——
和你 Java 里提交异步任务拿到 Future/任务 ID 是同一个套路。
"""

import logging
import os
import uuid
from contextlib import asynccontextmanager
from typing import Any, Callable

from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.agent.investigator import InvestigationResult, Investigator
from app.agent.llm_client import LLMClient
from app.domain.enums import ExecutionStatus, TaskStatus
from app.evaluation.real_env import RealEnvConfig, build_real_registry
from app.harness.budget import ExecutionBudget
from app.harness.policy_engine import PolicyEngine
from app.harness.recovery import RecoveryManager
from app.harness.task_control import TaskControl
from app.harness.tool_registry import ToolRegistry
from app.persistence.db import make_engine, make_session_factory
from app.persistence.repository import TaskRepository
from app.tools.base import MockMetricsTool
from app.tools.demo_data import DEMO_DEPLOYMENTS, DEMO_GIT_CHANGES, DEMO_LOGS, DEMO_METRICS
from app.tools.deploy_tool import MockDeploymentTool
from app.tools.git_tool import MockGitTool
from app.tools.mock_log_tool import MockLogTool

TOOL_SOURCE_MOCK = "mock"
TOOL_SOURCE_REAL = "real"
TOOL_SOURCES = (TOOL_SOURCE_MOCK, TOOL_SOURCE_REAL)

load_dotenv()

logger = logging.getLogger(__name__)

InvestigatorFactory = Callable[[str, TaskRepository, TaskControl], Investigator]


class CreateIncidentRequest(BaseModel):
    service: str
    symptom: str = Field(min_length=1)
    environment: str = "local"
    title: str | None = None


class CancelResponse(BaseModel):
    taskId: str
    status: str


class CreateIncidentResponse(BaseModel):
    taskId: str
    status: str


def normalize_tool_source(raw: str | None) -> str:
    source = (raw or TOOL_SOURCE_MOCK).strip().lower() or TOOL_SOURCE_MOCK
    if source not in TOOL_SOURCES:
        raise ValueError(
            f"TOOL_SOURCE 只能是 {' 或 '.join(TOOL_SOURCES)}，当前为：{source!r}"
        )
    return source


def default_registry(tool_source: str | None = None) -> ToolRegistry:
    source = normalize_tool_source(
        tool_source if tool_source is not None else os.getenv("TOOL_SOURCE")
    )
    if source == TOOL_SOURCE_REAL:
        return build_real_registry(RealEnvConfig.from_env())

    registry = ToolRegistry()
    registry.register(MockMetricsTool(dataset=DEMO_METRICS))
    registry.register(MockLogTool(dataset=DEMO_LOGS))
    registry.register(MockDeploymentTool(dataset=DEMO_DEPLOYMENTS))
    registry.register(MockGitTool(dataset=DEMO_GIT_CHANGES))
    return registry


def default_investigator(
    task_id: str,
    repo: TaskRepository,
    control: TaskControl,
    *,
    registry: ToolRegistry | None = None,
) -> Investigator:
    return Investigator(
        client=LLMClient.from_env(),
        registry=registry or default_registry(),
        budget=ExecutionBudget.from_env(),
        max_continuations=1,
        policy=PolicyEngine.of(
            "query_metrics", "query_logs", "query_deployments", "query_git_changes",
            max_retries=int(os.getenv("MAX_RETRIES", "2")),
        ),
        control=control,
    )


def final_status(result: InvestigationResult) -> TaskStatus:
    """调查是怎么停的 -> 任务最终状态。取消/超时优先于"有没有报告"。"""
    if result.stopped_by == "cancelled":
        return TaskStatus.CANCELLED
    if result.stopped_by == "timeout":
        return TaskStatus.TIMEOUT
    if result.report is not None:
        return TaskStatus.COMPLETED
    return TaskStatus.FAILED


def result_meta(result: InvestigationResult) -> dict[str, Any]:
    return {
        "stopped_by": result.stopped_by,
        "repairs": result.repairs,
        "continuations": result.continuations,
        "rounds": result.rounds,
        "total_tokens": result.total_tokens,
        "open_history": [list(ids) for ids in result.open_history],
    }


def create_app(engine=None,
               investigator_factory: InvestigatorFactory | None = None,
               tool_source: str | None = None) -> FastAPI:
    source = normalize_tool_source(
        tool_source if tool_source is not None else os.getenv("TOOL_SOURCE")
    )
    registry = default_registry(source)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        eng = engine or make_engine()
        r = TaskRepository(make_session_factory(eng))
        app.state.repo = r
        # 启动先收尾上一个进程留下的半截任务；恢复失败不拦服务启动（/health/ready 会暴露库问题）
        try:
            app.state.recovery = await RecoveryManager(registry, r).recover()
            recovered = app.state.recovery
            if recovered.reconciled or recovered.tasks_failed:
                logger.info(
                    "启动恢复完成：对账 %d 条（需人工核查 %d 条），标记失败任务 %d 个",
                    len(recovered.reconciled), len(recovered.needs_manual),
                    len(recovered.tasks_failed),
                )
        except Exception as exc:  # noqa: BLE001
            app.state.recovery = None
            logger.warning("启动恢复失败：%s: %s", type(exc).__name__, exc)
        yield

    app = FastAPI(title="SpringOps Agent", lifespan=lifespan)
    app.state.controls = {}
    app.state.tool_source = source
    app.state.registry = registry
    if investigator_factory is None:
        def factory(task_id: str, repo: TaskRepository, control: TaskControl) -> Investigator:
            return default_investigator(task_id, repo, control, registry=registry)
    else:
        factory = investigator_factory

    def repo() -> TaskRepository:
        return app.state.repo

    async def run_task(task_id: str, service: str, symptom: str, control: TaskControl) -> None:
        r = repo()
        r.set_status(task_id, TaskStatus.RUNNING)
        try:
            investigator = factory(task_id, r, control)
            result = await investigator.run(symptom, service=service,
                                            task_id=task_id, store=r)
        except Exception as exc:  # noqa: BLE001
            # 调查自己炸了（例如模型客户端初始化失败）也要把任务落到终态，不能永远 RUNNING
            r.set_status(task_id, TaskStatus.FAILED,
                         detail=f"调查执行异常：{type(exc).__name__}: {exc}"[:300])
            return
        finally:
            app.state.controls.pop(task_id, None)
        if result.report is not None:
            r.save_report(task_id, result.report, meta=result_meta(result))
        r.set_status(task_id, final_status(result), detail=result.stopped_by)

    @app.get("/health/live")
    def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready")
    def ready() -> dict[str, str]:
        if not repo().ping():
            raise HTTPException(status_code=503, detail="数据库连接不可用")
        return {"status": "ok", "db": "ok"}

    @app.post("/api/v1/incidents", status_code=202, response_model=CreateIncidentResponse)
    def create_incident(req: CreateIncidentRequest,
                        background: BackgroundTasks) -> CreateIncidentResponse:
        task_id = f"task_{uuid.uuid4().hex[:12]}"
        repo().create_task(task_id, service=req.service, symptom=req.symptom,
                           title=req.title or "", environment=req.environment)
        control = TaskControl.from_env()
        app.state.controls[task_id] = control
        background.add_task(run_task, task_id, req.service, req.symptom, control)
        return CreateIncidentResponse(taskId=task_id, status=TaskStatus.CREATED.value)

    @app.get("/api/v1/incidents/{task_id}")
    def get_incident(task_id: str) -> dict[str, Any]:
        task = repo().get_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        executions = repo().list_executions(task_id)
        finished = sum(1 for e in executions if e["status"] != ExecutionStatus.RUNNING.value)
        return {"task": task, "progress": {"executions": len(executions), "finished": finished}}

    @app.post("/api/v1/incidents/{task_id}/cancel", response_model=CancelResponse)
    def cancel_incident(task_id: str) -> CancelResponse:
        task = repo().get_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        if task["status"] not in (TaskStatus.CREATED.value, TaskStatus.RUNNING.value):
            raise HTTPException(status_code=409, detail=f"任务已结束（{task['status']}），不能取消")
        control = app.state.controls.get(task_id)
        if control is None:
            raise HTTPException(status_code=409, detail="任务不在运行中")
        control.cancel()
        return CancelResponse(taskId=task_id, status="CANCEL_REQUESTED")

    @app.get("/api/v1/incidents/{task_id}/events")
    def list_events(task_id: str) -> list[dict[str, Any]]:
        if repo().get_task(task_id) is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        return repo().list_events(task_id)

    @app.get("/api/v1/incidents/{task_id}/executions")
    def list_executions(task_id: str) -> list[dict[str, Any]]:
        if repo().get_task(task_id) is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        return repo().list_executions(task_id)

    @app.get("/api/v1/incidents/{task_id}/evidence")
    def list_evidence(task_id: str) -> list[dict[str, Any]]:
        if repo().get_task(task_id) is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        return repo().list_evidence(task_id)

    @app.get("/api/v1/incidents/{task_id}/report")
    def get_report(task_id: str) -> dict[str, Any]:
        if repo().get_task(task_id) is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        report = repo().get_report(task_id)
        if report is None:
            raise HTTPException(status_code=404, detail="报告尚未生成")
        return report

    return app


app = create_app()
