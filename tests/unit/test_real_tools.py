"""真实只读工具与真实环境配置的离线测试。

用 httpx.MockTransport 模拟 Prometheus/Loki，Git 用临时仓库验证真实命令输出解析。
"""

import json
import shutil
import subprocess

import httpx
import pytest

from app.domain.enums import ErrorCode, ToolStatus
from app.evaluation.datasets.real_cases import REAL_CASES
from app.evaluation.real_env import (
    RealEnvConfig,
    build_real_registry,
    parse_git_repo_allowlist,
)
from app.tools.git_tool import GitChangesTool, _parse_git_log
from app.tools.loki_tool import LokiLogTool
from app.tools.prometheus_tool import PrometheusMetricsTool


def prom_response(values, raw=None):
    return httpx.Response(200, json={
        "status": "success",
        "data": {
            "resultType": "matrix",
            "result": raw if raw is not None else [
                {"metric": {}, "values": values}
            ],
        },
    })


# ------------------------------------------------------------ Prometheus
async def test_prometheus_validates_before_calling_upstream():
    called = []

    async def handler(request):
        called.append(str(request.url))
        return prom_response([[1700000000, "0.1"]])

    tool = PrometheusMetricsTool(
        services=("seatflow",), transport=httpx.MockTransport(handler)
    )
    bad_service = await tool.execute(service="", metric="error_rate", window_minutes=5)
    bad_metric = await tool.execute(service="seatflow", metric="unknown", window_minutes=5)
    bad_window = await tool.execute(service="seatflow", metric="error_rate", window_minutes=99)
    unknown_service = await tool.execute(
        service="order-service", metric="error_rate", window_minutes=5
    )
    assert bad_service.error_code is ErrorCode.INVALID_ARGUMENTS
    assert bad_metric.error_code is ErrorCode.INVALID_ARGUMENTS
    assert bad_window.error_code is ErrorCode.INVALID_ARGUMENTS
    assert unknown_service.status is ToolStatus.NO_DATA
    assert called == []


async def test_prometheus_parses_real_range_response():
    seen = {}

    async def handler(request):
        seen["path"] = request.url.path
        seen["query"] = request.url.params["query"]
        seen["step"] = request.url.params["step"]
        return prom_response([
            ["1700000000", "0.125"],
            ["1700000060", "NaN"],
            ["1700000120", "0.25"],
        ])

    tool = PrometheusMetricsTool(
        services=("seatflow",), transport=httpx.MockTransport(handler)
    )
    result = await tool.execute(
        service="seatflow", metric="error_rate", window_minutes=10
    )
    assert result.status is ToolStatus.SUCCEEDED
    assert seen["path"] == "/api/v1/query_range"
    assert 'application="seatflow"' in seen["query"]
    assert 'status=~"5.."' in seen["query"]
    assert result.data["series"] == [
        {"ts": "2023-11-14T22:13:20Z", "value": 0.125},
        {"ts": "2023-11-14T22:15:20Z", "value": 0.25},
    ]


async def test_prometheus_handles_empty_timeout_and_5xx():
    async def empty_handler(request):
        return prom_response([])

    tool = PrometheusMetricsTool(
        services=("seatflow",), transport=httpx.MockTransport(empty_handler)
    )
    result = await tool.execute(service="seatflow", metric="cpu_usage_percent", window_minutes=5)
    assert result.status is ToolStatus.NO_DATA

    async def error_handler(request):
        return httpx.Response(503, text="down")

    tool2 = PrometheusMetricsTool(
        services=("seatflow",), transport=httpx.MockTransport(error_handler)
    )
    result2 = await tool2.execute(service="seatflow", metric="cpu_usage_percent", window_minutes=5)
    assert result2.status is ToolStatus.FAILED
    assert result2.error_code is ErrorCode.UPSTREAM_UNAVAILABLE

    async def timeout_handler(request):
        raise httpx.ReadTimeout("timeout", request=request)

    tool3 = PrometheusMetricsTool(
        services=("seatflow",), transport=httpx.MockTransport(timeout_handler)
    )
    result3 = await tool3.execute(service="seatflow", metric="cpu_usage_percent", window_minutes=5)
    assert result3.status is ToolStatus.TIMEOUT
    assert result3.error_code is ErrorCode.TOOL_TIMEOUT


# ------------------------------------------------------------ Loki
async def test_loki_queries_label_and_redacts_logs():
    seen = {}

    async def handler(request):
        seen["query"] = request.url.params["query"]
        seen["limit"] = request.url.params["limit"]
        return httpx.Response(200, json={
            "status": "success",
            "data": {"result": [{
                "stream": {"container": "seatflow-app", "level": "ERROR"},
                "values": [
                    ["1700000000000000000",
                     '2024-01-01 ERROR 1 --- [x] demo : db password=supersecret failed'],
                ],
            }]},
        })

    tool = LokiLogTool(
        services={"seatflow": "seatflow-app"},
        transport=httpx.MockTransport(handler),
    )
    result = await tool.execute(service="seatflow", level="ERROR", limit=2)
    assert result.status is ToolStatus.SUCCEEDED
    assert seen["query"] == '{container="seatflow-app", level="ERROR"}'
    assert seen["limit"] == "3"
    entry = result.data["entries"][0]
    assert entry["level"] == "ERROR"
    assert "supersecret" not in entry["message"]
    assert "[REDACTED]" in entry["message"]
    assert result.data["returned"] == 1


async def test_loki_validates_and_handles_empty_and_errors():
    called = []

    async def handler(request):
        called.append(str(request.url))
        return httpx.Response(200, json={"status": "success", "data": {"result": []}})

    tool = LokiLogTool(
        services={"seatflow": "seatflow-app"},
        transport=httpx.MockTransport(handler),
    )
    assert (await tool.execute(service="", limit=1)).error_code is ErrorCode.INVALID_ARGUMENTS
    assert (await tool.execute(service="seatflow", limit=999)).error_code is ErrorCode.INVALID_ARGUMENTS
    unknown = await tool.execute(service="order-service")
    assert unknown.status is ToolStatus.NO_DATA
    assert called == []

    empty = await tool.execute(service="seatflow")
    assert empty.status is ToolStatus.SUCCEEDED
    assert empty.data["entries"] == []

    async def error_handler(request):
        return httpx.Response(502, text="bad gateway")

    tool2 = LokiLogTool(
        services={"seatflow": "seatflow-app"},
        transport=httpx.MockTransport(error_handler),
    )
    failed = await tool2.execute(service="seatflow")
    assert failed.status is ToolStatus.FAILED
    assert failed.error_code is ErrorCode.UPSTREAM_UNAVAILABLE


# ------------------------------------------------------------ Git
def test_parse_git_log_extracts_entries():
    raw = (
        "\x1eabc1234\x1fdev-li\x1f2026-01-01T10:00:00+08:00\x1ffix bug\n"
        "src/A.java\nsrc/B.java\n"
        "\x1edef5678\x1fdev-wang\x1f2026-01-01T09:00:00+08:00\x1finit\nREADME.md\n"
    )
    entries = _parse_git_log(raw)
    assert entries == [
        {"ts": "2026-01-01T10:00:00+08:00", "commit": "abc1234",
         "author": "dev-li", "message": "fix bug", "files": ["src/A.java", "src/B.java"]},
        {"ts": "2026-01-01T09:00:00+08:00", "commit": "def5678",
         "author": "dev-wang", "message": "init", "files": ["README.md"]},
    ]


@pytest.mark.skipif(shutil.which("git") is None, reason="本机没有 git")
async def test_git_changes_tool_reads_real_temp_repo(tmp_path):
    repo = tmp_path / "seatflow"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
         "commit", "-q", "-m", "initial commit"],
        cwd=repo, check=True,
    )

    tool = GitChangesTool(repo_map={"seatflow": str(repo)})
    result = await tool.execute(service="seatflow", limit=5)
    assert result.status is ToolStatus.SUCCEEDED
    assert result.data["entries"][0]["message"] == "initial commit"
    assert result.data["entries"][0]["files"] == ["README.md"]

    unknown = await tool.execute(service="order-service")
    assert unknown.status is ToolStatus.NO_DATA
    bad_limit = await tool.execute(service="seatflow", limit=0)
    assert bad_limit.error_code is ErrorCode.INVALID_ARGUMENTS


async def test_git_changes_tool_handles_missing_repo_path(tmp_path):
    tool = GitChangesTool(repo_map={"seatflow": str(tmp_path / "missing")})
    result = await tool.execute(service="seatflow")
    assert result.status is ToolStatus.FAILED
    assert result.error_code is ErrorCode.INTERNAL_ERROR


# ------------------------------------------------------------ real env config
def test_parse_git_repo_allowlist_supports_mapping_and_bare_path():
    parsed = parse_git_repo_allowlist(
        "seatflow=D:/外企名单/seatflow;D:/SpringOps_Agent/demo/springboot-service"
    )
    assert parsed["seatflow"] == "D:/外企名单/seatflow"
    assert parsed["springboot-service"] == "D:/SpringOps_Agent/demo/springboot-service"


def test_real_registry_uses_real_tools():
    config = RealEnvConfig(
        prometheus_services=("seatflow",),
        loki_services={"seatflow": "seatflow-app"},
        git_repos={"seatflow": "D:/外企名单/seatflow"},
    )
    registry = build_real_registry(config)
    assert isinstance(registry.lookup("query_metrics"), PrometheusMetricsTool)
    assert isinstance(registry.lookup("query_logs"), LokiLogTool)
    assert isinstance(registry.lookup("query_git_changes"), GitChangesTool)
    assert registry.lookup("query_metrics").services == ("seatflow",)
    assert registry.lookup("query_logs").services == {"seatflow": "seatflow-app"}


def test_real_cases_have_expected_and_forbidden_terms():
    assert REAL_CASES
    for case in REAL_CASES:
        assert case.service and case.symptom
        assert case.expected_root_cause_terms
        assert case.expected_evidence_terms
        assert case.forbidden_conclusions
        for bad in case.forbidden_conclusions:
            low = bad.lower()
            assert not any(
                term.lower() in low or low in term.lower()
                for term in case.expected_root_cause_terms
            ), f"{case.case_id}: 禁止结论 {bad!r} 与预期根因词重叠"
