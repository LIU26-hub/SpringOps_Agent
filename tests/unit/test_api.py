"""FastAPI 接口测试：用 TestClient + SQLite + 假模型跑通整条链路。"""

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from app.agent.investigator import Investigator
from app.agent.llm_client import LLMResponse, ToolCall
from app.api.main import (
    create_app,
    default_investigator,
    default_registry,
)
from app.domain.enums import TaskStatus, ToolStatus
from app.harness.budget import ExecutionBudget
from app.harness.task_control import TaskControl
from app.harness.tool_registry import ToolRegistry
from app.persistence.db import Base
from app.tools.base import AgentTool, MockMetricsTool, ToolResult
from app.tools.deploy_tool import MockDeploymentTool
from app.tools.git_tool import GitChangesTool, MockGitTool
from app.tools.loki_tool import LokiLogTool
from app.tools.mock_log_tool import MockLogTool
from app.tools.prometheus_tool import PrometheusMetricsTool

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


def make_engine():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    return engine


def make_app(factory=None, tool_source="mock"):
    return create_app(
        engine=make_engine(),
        investigator_factory=factory or scripted_factory,
        tool_source=tool_source,
    )


def test_default_registry_switches_between_mock_and_real(monkeypatch):
    mock = default_registry("mock")
    assert isinstance(mock.lookup("query_metrics"), MockMetricsTool)
    assert isinstance(mock.lookup("query_logs"), MockLogTool)
    assert isinstance(mock.lookup("query_deployments"), MockDeploymentTool)
    assert isinstance(mock.lookup("query_git_changes"), MockGitTool)

    monkeypatch.setenv("PROMETHEUS_URL", "http://prom.example:9090")
    monkeypatch.setenv("LOKI_URL", "http://loki.example:3100")
    monkeypatch.setenv("PROMETHEUS_SERVICES", "seatflow")
    monkeypatch.setenv("LOKI_CONTAINER_MAP", "seatflow=seatflow-app")
    monkeypatch.setenv("GIT_REPO_ALLOWLIST", "seatflow=D:/repos/seatflow")
    real = default_registry("real")
    metrics = real.lookup("query_metrics")
    logs = real.lookup("query_logs")
    git = real.lookup("query_git_changes")
    assert isinstance(metrics, PrometheusMetricsTool)
    assert metrics.base_url == "http://prom.example:9090"
    assert metrics.services == ("seatflow",)
    assert isinstance(logs, LokiLogTool)
    assert logs.base_url == "http://loki.example:3100"
    assert logs.services == {"seatflow": "seatflow-app"}
    assert isinstance(git, GitChangesTool)
    assert git.repo_map == {"seatflow": "D:/repos/seatflow"}
    assert isinstance(real.lookup("query_deployments"), MockDeploymentTool)


def test_create_app_reads_tool_source_from_env(monkeypatch):
    monkeypatch.setenv("TOOL_SOURCE", "real")
    monkeypatch.setenv("PROMETHEUS_URL", "http://prom.example:9090")
    monkeypatch.setenv("LOKI_URL", "http://loki.example:3100")
    monkeypatch.setenv("GIT_REPO_ALLOWLIST", "seatflow=D:/repos/seatflow")

    app = create_app(engine=make_engine(), investigator_factory=scripted_factory)

    assert app.state.tool_source == "real"
    assert isinstance(app.state.registry.lookup("query_metrics"), PrometheusMetricsTool)
    assert isinstance(app.state.registry.lookup("query_logs"), LokiLogTool)
    assert isinstance(app.state.registry.lookup("query_git_changes"), GitChangesTool)


def test_unknown_tool_source_is_rejected(monkeypatch):
    with pytest.raises(ValueError, match="TOOL_SOURCE"):
        default_registry("unknown")
    monkeypatch.setenv("TOOL_SOURCE", "grpc")
    with pytest.raises(ValueError, match="TOOL_SOURCE"):
        create_app(engine=make_engine(), investigator_factory=scripted_factory)


def test_default_investigator_uses_provided_registry(monkeypatch):
    monkeypatch.setattr(
        "app.api.main.LLMClient.from_env",
        classmethod(lambda cls: ScriptedClient([])),
    )
    registry = ToolRegistry()
    registry.register(EchoTool())

    investigator = default_investigator(
        "task_x", None, TaskControl(), registry=registry
    )

    assert investigator.registry is registry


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
        assert report["incident_summary"]["service"] == "order-service"
        assert report["incident_summary"]["environment"] == "local"
        assert report["incident_summary"]["symptom"] == "5xx 升高"
        assert report["incident_summary"]["time_range"]["start"] is not None
        assert report["timeline"] == [{"ts": "10:08", "event": "redis connection refused"}]
        assert report["recommendations"][0]["action"] == "检查 Redis 连接"
        assert report["limitations"] == ["未检查网络层"]
        assert report["hypotheses"][0]["status"] == "accepted"
        assert report["hypotheses"][0]["evidence_ids"] == ["E1"]
        assert report["evidence"][0]["evidence_id"] == "E1"
        assert report["evidence"][0]["query"] == "service=order-service"
        assert report["execution_trace"][0]["tool_name"] == "echo"
        assert report["execution_trace"][0]["arguments"] == {"service": "order-service"}

        evidence = client.get(f"/api/v1/incidents/{task_id}/evidence").json()
        assert [e["evidence_id"] for e in evidence] == ["E1"]
        assert evidence[0]["raw_ref"] == "exec_0001"
        assert evidence[0]["time_range"] == "最近 10 分钟"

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
        assert client.get("/api/v1/incidents/task_nope/evidence").status_code == 404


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
