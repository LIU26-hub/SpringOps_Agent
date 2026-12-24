"""FastAPI 接口测试：用 TestClient + SQLite + 假模型跑通整条链路。"""

import json

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from app.agent.investigator import Investigator
from app.agent.llm_client import LLMResponse, ToolCall
from app.api.main import create_app
from app.domain.enums import TaskStatus, ToolStatus
from app.harness.budget import ExecutionBudget
from app.harness.task_control import TaskControl
from app.harness.tool_registry import ToolRegistry
from app.persistence.db import Base
from app.tools.base import AgentTool, ToolResult

CLAIMS = json.dumps({"claims": ["根因是 Redis 不可达"]}, ensure_ascii=False)

REPORT = {
    "evidence": [
        {"evidence_id": "E1", "source": "echo", "observation": "redis connection refused",
         "claim_id": "C1", "stance": "supports"},
    ],
    "findings": [
        {"claim_id": "C1", "verdict": "accept", "evidence_ids": ["E1"],
         "confidence": "medium", "rationale": ""},
    ],
    "root_cause_id": "C1",
    "open_claim_ids": [],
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


def scripted_factory(task_id, repo, control):
    registry = ToolRegistry()
    registry.register(EchoTool())
    client = ScriptedClient([
        text(CLAIMS),
        tool_call("echo", {"service": "order-service"}),
        text(json.dumps(REPORT, ensure_ascii=False)),
    ])
    return Investigator(
        client=client, registry=registry,
        budget=ExecutionBudget(max_rounds=10, max_tool_calls=10,
                               max_calls_per_tool=10, max_total_tokens=10 ** 9),
        control=control,
    )


def make_app(factory=None):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    return create_app(engine=engine, investigator_factory=factory or scripted_factory)


def test_create_incident_runs_in_background_and_results_are_queryable():
    app = make_app()
    with TestClient(app) as client:
        assert client.get("/health/live").json() == {"status": "ok"}
        assert client.get("/health/ready").json()["db"] == "ok"

        resp = client.post("/api/v1/incidents",
                           json={"service": "order-service", "symptom": "5xx 升高"})
        assert resp.status_code == 202
        body = resp.json()
        task_id = body["taskId"]
        assert task_id.startswith("task_")
        assert body["status"] == "CREATED"

        task = client.get(f"/api/v1/incidents/{task_id}").json()["task"]
        assert task["status"] == "COMPLETED"
        assert task["service"] == "order-service"
        assert task["symptom"] == "5xx 升高"

        report = client.get(f"/api/v1/incidents/{task_id}/report").json()
        assert report["root_cause_id"] == "C1"
        assert report["findings"][0]["claim_id"] == "C1"
        assert report["meta"]["stopped_by"] == "validated"

        executions = client.get(f"/api/v1/incidents/{task_id}/executions").json()
        assert [e["execution_id"] for e in executions] == ["exec_0001"]
        assert executions[0]["status"] == "SUCCEEDED"

        events = client.get(f"/api/v1/incidents/{task_id}/events").json()
        transitions = [(e["from_status"], e["to_status"])
                       for e in events if e["event_type"] == "status_changed"]
        assert transitions == [(None, "CREATED"), ("CREATED", "RUNNING"),
                               ("RUNNING", "COMPLETED")]


def test_unknown_task_and_invalid_request():
    app = make_app()
    with TestClient(app) as client:
        assert client.post("/api/v1/incidents",
                           json={"service": "order-service"}).status_code == 422
        assert client.get("/api/v1/incidents/task_nope").status_code == 404
        assert client.post("/api/v1/incidents/task_nope/cancel").status_code == 404
        assert client.get("/api/v1/incidents/task_nope/report").status_code == 404
        assert client.get("/api/v1/incidents/task_nope/executions").status_code == 404


def test_cancel_rejects_finished_task_and_flips_running_control():
    app = make_app()
    with TestClient(app) as client:
        task_id = client.post("/api/v1/incidents",
                              json={"service": "order-service", "symptom": "5xx"}).json()["taskId"]
        assert client.post(f"/api/v1/incidents/{task_id}/cancel").status_code == 409

        # 模拟一个正在进行的任务：库里是 RUNNING，取消开关还在注册表里
        repo = app.state.repo
        repo.create_task("task_live", service="order-service", symptom="5xx")
        repo.set_status("task_live", TaskStatus.RUNNING)
        control = TaskControl()
        app.state.controls["task_live"] = control

        resp = client.post("/api/v1/incidents/task_live/cancel")
        assert resp.status_code == 200
        assert resp.json() == {"taskId": "task_live", "status": "CANCEL_REQUESTED"}
        assert control.cancelled is True


def test_investigator_factory_failure_marks_task_failed():
    def broken_factory(task_id, repo, control):
        raise RuntimeError("缺少 LLM_API_KEY")

    app = make_app(factory=broken_factory)
    with TestClient(app) as client:
        task_id = client.post("/api/v1/incidents",
                              json={"service": "order-service", "symptom": "5xx"}).json()["taskId"]
        assert client.get(f"/api/v1/incidents/{task_id}").json()["task"]["status"] == "FAILED"
        assert client.get(f"/api/v1/incidents/{task_id}/report").status_code == 404
