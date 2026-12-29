"""持久化底座测试：SQLite 内存库跑同一套表模型、迁移定义和仓储。

为什么用 SQLite 测？
表结构、JSON 列、事务写法在 SQLite 和 MySQL 上是同一套 SQLAlchemy 代码。
单测不该依赖本机装好 MySQL；真 MySQL 的建表 SQL 用 alembic upgrade head --sql 离线核对。
"""

import json

from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from app.agent.investigator import Investigator
from app.agent.llm_client import LLMResponse, ToolCall
from app.domain.enums import TaskStatus, ToolStatus
from app.harness.budget import ExecutionBudget
from app.harness.execution_manager import ExecutionManager
from app.harness.policy_engine import PolicyEngine
from app.harness.tool_registry import ToolRegistry
from app.persistence.db import Base, make_session_factory
from app.persistence.repository import TaskRepository
from app.tools.base import AgentTool, ToolResult

CLAIMS = json.dumps({"claims": ["根因是 Redis 不可达"]}, ensure_ascii=False)

REPORT = {
    "evidence": [
        {"evidence_id": "E1", "source": "echo", "observation": "redis connection refused",
         "claim_id": "C1", "stance": "supports",
         "query": "service=order-service", "time_range": "最近 10 分钟",
         "raw_ref": "exec_0001"},
    ],
    "findings": [
        {"claim_id": "C1", "verdict": "accept", "evidence_ids": ["E1"],
         "confidence": "medium", "rationale": ""},
    ],
    "root_cause_id": "C1",
    "open_claim_ids": [],
    "timeline": [{"ts": "10:08", "event": "redis connection refused"}],
    "recommendations": [
        {"action": "检查 Redis 连接", "expected_effect": "恢复缓存访问",
         "risk": "低", "rollback": "回滚配置"},
    ],
    "limitations": ["未检查网络层"],
}


class EchoTool(AgentTool):
    name = "echo"
    description = "把参数原样返回"
    input_schema = {"type": "object", "properties": {}}

    async def execute(self, **kwargs):
        return ToolResult(status=ToolStatus.SUCCEEDED, data={"echo": kwargs})


class ScriptedClient:
    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)

    async def complete(self, messages, tools=None) -> LLMResponse:
        return self._responses.pop(0)


def text(content: str) -> LLMResponse:
    return LLMResponse(content=content, tool_calls=[], finish_reason="stop",
                       model="fake", usage={"total_tokens": 50},
                       raw_message={"role": "assistant", "content": content})


def tool_call(name: str, arguments: dict) -> LLMResponse:
    args = json.dumps(arguments, ensure_ascii=False)
    return LLMResponse(
        content="", tool_calls=[ToolCall(id="call_1", name=name, arguments=args)],
        finish_reason="tool_calls", model="fake", usage={"total_tokens": 50},
        raw_message={"role": "assistant", "content": "", "tool_calls": [{
            "id": "call_1", "type": "function",
            "function": {"name": name, "arguments": args},
        }]},
    )


def make_repo() -> TaskRepository:
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    return TaskRepository(make_session_factory(engine))


async def test_investigation_writes_task_executions_and_report_to_db():
    repo = make_repo()
    repo.create_task("task_01", service="order-service", symptom="5xx 升高")
    repo.set_status("task_01", TaskStatus.RUNNING)

    registry = ToolRegistry()
    registry.register(EchoTool())
    inv = Investigator(
        client=ScriptedClient([
            text(CLAIMS),
            tool_call("echo", {"service": "order-service"}),
            text(json.dumps(REPORT, ensure_ascii=False)),
        ]),
        registry=registry,
        budget=ExecutionBudget(max_rounds=10, max_tool_calls=100,
                               max_calls_per_tool=100, max_total_tokens=10 ** 9),
    )
    result = await inv.run("order-service 5xx 升高", task_id="task_01", store=repo)
    assert result.stopped_by == "validated" and result.report is not None

    repo.save_report("task_01", result.report, meta={"stopped_by": result.stopped_by})
    repo.set_status("task_01", TaskStatus.COMPLETED, detail="validated")

    task = repo.get_task("task_01")
    assert task is not None
    assert task["status"] == "COMPLETED"
    assert task["version"] == 3                 # 创建 1 -> RUNNING 2 -> COMPLETED 3
    assert task["finished_at"] is not None

    events = repo.list_events("task_01")
    assert [(e["event_type"], e["from_status"], e["to_status"]) for e in events] == [
        ("status_changed", None, "CREATED"),
        ("status_changed", "CREATED", "RUNNING"),
        ("report_saved", None, None),
        ("status_changed", "RUNNING", "COMPLETED"),
    ]

    executions = repo.list_executions("task_01")
    assert len(executions) == 1
    ex = executions[0]
    assert ex["execution_id"] == "exec_0001"
    assert ex["tool_name"] == "echo"
    assert ex["status"] == "SUCCEEDED"
    assert ex["error_code"] is None
    assert json.loads(ex["input_json"]) == {"service": "order-service"}
    assert json.loads(ex["output_json"]) == {"echo": {"service": "order-service"}}
    assert ex["duration_ms"] is not None and ex["finished_at"] is not None
    assert ex["version"] == 2                   # RUNNING -> 完成后更新一次

    report = repo.get_report("task_01")
    assert report is not None
    assert report["root_cause_id"] == "C1"
    assert report["findings"][0]["verdict"] == "accept"
    assert report["findings"][0]["evidence_ids"] == ["E1"]
    assert report["claims"][0]["text"] == "根因是 Redis 不可达"
    assert report["open_claim_ids"] == []
    assert report["meta"] == {"stopped_by": "validated"}
    assert report["incident_summary"]["service"] == "order-service"
    assert report["incident_summary"]["symptom"] == "5xx 升高"
    assert report["incident_summary"]["time_range"]["start"] is not None
    assert report["timeline"] == [{"ts": "10:08", "event": "redis connection refused"}]
    assert report["recommendations"][0]["action"] == "检查 Redis 连接"
    assert report["limitations"] == ["未检查网络层"]
    assert report["hypotheses"][0]["status"] == "accepted"
    assert report["evidence"][0]["evidence_id"] == "E1"
    assert report["evidence"][0]["query"] == "service=order-service"
    assert report["execution_trace"][0]["tool_name"] == "echo"
    assert report["execution_trace"][0]["arguments"] == {"service": "order-service"}

    evidence_rows = repo.list_evidence("task_01")
    assert len(evidence_rows) == 1
    assert evidence_rows[0]["evidence_id"] == "E1"
    assert evidence_rows[0]["stance"] == "supports"
    assert evidence_rows[0]["query"] == "service=order-service"
    assert evidence_rows[0]["raw_ref"] == "exec_0001"


async def test_denied_tool_call_is_persisted_with_its_error_code():
    """没真正执行到的调用（工具未注册被拒）也要在库里有名有姓。"""
    repo = make_repo()
    repo.create_task("task_02", service="order-service", symptom="x")

    mgr = ExecutionManager(
        ToolRegistry(), PolicyEngine.of("echo"),
        ExecutionBudget(max_rounds=5, max_tool_calls=10, max_calls_per_tool=5,
                        max_total_tokens=1000),
        store=repo, task_id="task_02",
    )
    result = await mgr.execute("no_such_tool", "{}")
    assert result.status is ToolStatus.DENIED

    rows = repo.list_executions("task_02")
    assert len(rows) == 1
    assert rows[0]["status"] == "DENIED"
    assert rows[0]["error_code"] == "TOOL_NOT_FOUND"
    assert rows[0]["finished_at"] is not None
    assert rows[0]["output_json"] is None


def test_repository_returns_none_for_missing_rows():
    repo = make_repo()
    assert repo.get_task("task_missing") is None
    assert repo.get_report("task_missing") is None
    assert repo.ping() is True
