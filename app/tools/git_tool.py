"""Git 代码变更查询工具（mock 版，对应文档 14.3 的 git_tool.py）。

和 query_deployments 的分工：
  - query_deployments 回答「什么时候发了哪个版本、有没有回滚或改配置」；
  - query_git_changes 回答「最近有哪些代码提交、动了哪些文件」。
部署回归类故障里两者经常要一起查：发布事件给出时间点，提交记录给出可疑改动。
只读工具，参数校验排在查数据之前；limit 越界直接拒绝而不是悄悄夹小。
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
import asyncio

from app.domain.enums import ErrorCode, ToolStatus
from app.tools.base import AgentTool, ToolResult

MAX_LIMIT = 50
DEFAULT_LIMIT = 10


@dataclass
class MockGitTool(AgentTool):
    dataset: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    name: str = "query_git_changes"
    description: str = (
        "按服务查询最近的代码提交记录，用于判断是否由代码变更引入缺陷。"
        "每条记录含 ts、commit、author、message、files。"
        "只能读取已登记的仓库记录，不能修改代码或创建提交。"
    )
    input_schema: dict[str, Any] = field(default_factory=lambda: {
        "type": "object",
        "properties": {
            "service": {
                "type": "string",
                "description": "服务名，必须与仓库/部署名一致，如 order-service",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": MAX_LIMIT,
                "description": f"最多返回多少条提交，默认 {DEFAULT_LIMIT}，上限 {MAX_LIMIT}",
            },
        },
        "required": ["service"],
    })

    async def execute(self, **kwargs: Any) -> ToolResult:
        service = kwargs.get("service")
        limit = kwargs.get("limit", DEFAULT_LIMIT)

        if not isinstance(service, str) or not service.strip():
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INVALID_ARGUMENTS,
                message="service 为必填且不能为空字符串",
            )
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_LIMIT:
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INVALID_ARGUMENTS,
                message=f"limit 必须是 1 到 {MAX_LIMIT} 之间的整数",
            )

        entries = self.dataset.get(service)
        if entries is None:
            return ToolResult(
                status=ToolStatus.NO_DATA,
                message=(
                    f"Git 变更库里没有 {service} 这个服务（可能未接入仓库或名字不对），"
                    "请先确认服务名，或改用 query_deployments"
                ),
            )

        returned = entries[:limit]
        return ToolResult(
            status=ToolStatus.SUCCEEDED,
            data={
                "entries": returned,
                "total_matched": len(entries),
                "returned": len(returned),
                "truncated": len(entries) > len(returned),
            },
            safe_summary=f"{service} 返回 {len(returned)} 条提交记录（共 {len(entries)} 条）",
        )


def _parse_git_log(output: str) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for block in output.split("\x1e"):
        block = block.strip("\r\n")
        if not block.strip():
            continue
        lines = block.splitlines()
        parts = lines[0].split("\x1f")
        if len(parts) != 4:
            continue
        commit, author, ts, message = parts
        files = [line.strip() for line in lines[1:] if line.strip()]
        entries.append({
            "ts": ts,
            "commit": commit,
            "author": author,
            "message": message,
            "files": files,
        })
    return entries


@dataclass
class GitChangesTool(AgentTool):
    """真实 Git 只读工具：仓库路径来自 allowlist 映射，模型只能选服务名。"""

    repo_map: dict[str, str] = field(default_factory=dict)
    timeout_seconds: float = 5.0

    name: str = "query_git_changes"
    description: str = (
        "按服务查询最近的代码提交记录，用于判断是否由代码变更引入缺陷。"
        "每条记录含 ts、commit、author、message、files。"
        "只能读取已登记的白名单仓库，不能修改代码或创建提交。"
    )
    input_schema: dict[str, Any] = field(default_factory=lambda: {
        "type": "object",
        "properties": {
            "service": {
                "type": "string",
                "description": "已接入仓库的服务名，如 seatflow",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": MAX_LIMIT,
                "description": f"最多返回多少条提交，默认 {DEFAULT_LIMIT}，上限 {MAX_LIMIT}",
            },
        },
        "required": ["service"],
    })

    async def execute(self, **kwargs: Any) -> ToolResult:
        service = kwargs.get("service")
        limit = kwargs.get("limit", DEFAULT_LIMIT)

        if not isinstance(service, str) or not service.strip():
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INVALID_ARGUMENTS,
                message="service 为必填且不能为空字符串",
            )
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_LIMIT:
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INVALID_ARGUMENTS,
                message=f"limit 必须是 1 到 {MAX_LIMIT} 之间的整数",
            )

        service = service.strip()
        repo = self.repo_map.get(service)
        if repo is None:
            return ToolResult(
                status=ToolStatus.NO_DATA,
                message=(
                    f"Git 变更库里没有 {service} 这个服务（未接入白名单仓库或名字不对），"
                    f"当前已接入：{', '.join(self.repo_map) or '无'}"
                ),
            )
        if not Path(repo).is_dir():
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INTERNAL_ERROR,
                message=f"服务 {service} 配置的 Git 仓库路径不存在",
            )

        cmd = [
            "git", "-C", repo, "log", f"-n{limit}", "--date=iso-strict",
            "--format=%x1e%h%x1f%an%x1f%cI%x1f%s", "--name-only",
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError:
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.UPSTREAM_UNAVAILABLE,
                message="当前环境无法执行 git 命令，请确认已安装 Git",
            )
        try:
            stdout, _ = await asyncio.wait_for(
                proc.communicate(), timeout=self.timeout_seconds
            )
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return ToolResult(
                status=ToolStatus.TIMEOUT,
                error_code=ErrorCode.TOOL_TIMEOUT,
                message="读取 Git 提交记录超时",
            )
        if proc.returncode != 0:
            return ToolResult(
                status=ToolStatus.FAILED,
                error_code=ErrorCode.INTERNAL_ERROR,
                message=f"读取 Git 仓库失败（exit={proc.returncode}）",
            )

        entries = _parse_git_log(stdout.decode("utf-8", errors="replace"))
        return ToolResult(
            status=ToolStatus.SUCCEEDED,
            data={
                "entries": entries,
                "total_matched": len(entries),
                "returned": len(entries),
                "truncated": False,
            },
            safe_summary=f"{service} 返回 {len(entries)} 条真实 Git 提交记录",
        )
