"""真实环境评估：对运行中的 SeatFlow + Prometheus + Loki + Git 跑一次调查。

跑法：  python scripts\\step11_real_eval.py --git-repo seatflow=D:/外企名单/seatflow
可选：  --prometheus-url / --loki-url / --case / --trace / --out

注意：评估本身只读；故障注入（例如临时停掉 MySQL）需要在外部单独执行，
评估前请确保故障现场已经产生并保留在 Prometheus/Loki 的时间窗口里。
"""

import argparse
import asyncio
import json
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from app.agent.llm_client import LLMClient
from app.evaluation.datasets.real_cases import REAL_CASES
from app.evaluation.metrics import summarize
from app.evaluation.real_env import (
    RealEnvConfig,
    build_real_registry,
    run_real_case,
)
from app.evaluation.trace import build_trace
from app.domain.enums import ToolStatus

load_dotenv()


def parse_cli_git_repos(values: list[str] | None) -> dict[str, str]:
    repos: dict[str, str] = {}
    for value in values or []:
        if "=" not in value:
            raise SystemExit(f"--git-repo 格式应为 service=path，收到：{value}")
        service, path = value.split("=", 1)
        repos[service.strip()] = path.strip()
    return repos


async def preflight(config: RealEnvConfig, service: str) -> None:
    registry = build_real_registry(config)
    checks = [
        ("Prometheus", await registry.lookup("query_metrics").execute(
            service=service, metric="error_rate", window_minutes=10)),
        ("Loki", await registry.lookup("query_logs").execute(
            service=service, limit=3)),
        ("Git", await registry.lookup("query_git_changes").execute(
            service=service, limit=1)),
    ]
    for source, result in checks:
        detail = result.safe_summary or result.message or ""
        print(f"[preflight] {source:<10} {result.status.value:<10} {detail}")
        if result.status in (ToolStatus.FAILED, ToolStatus.TIMEOUT):
            raise SystemExit(f"{source} 预检失败：{result.message}；请先确认真实环境已启动")
        if source == "Git" and result.status is ToolStatus.NO_DATA:
            print("[preflight] 提示：Git 未配置该服务，可通过 --git-repo service=path 指定白名单仓库")


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", default="seatflow_mysql_down")
    parser.add_argument("--prometheus-url", default=None)
    parser.add_argument("--loki-url", default=None)
    parser.add_argument("--git-repo", action="append", default=None,
                        help="追加 Git 白名单仓库，格式 service=path，可重复")
    parser.add_argument("--out", default="eval_results")
    parser.add_argument("--trace", action="store_true")
    args = parser.parse_args()

    case = next((c for c in REAL_CASES if c.case_id == args.case), None)
    if case is None:
        raise SystemExit(f"没有这个真实案例：{args.case}")

    config = RealEnvConfig.from_env(
        git_repos=parse_cli_git_repos(args.git_repo),
        prometheus_url=args.prometheus_url,
        loki_url=args.loki_url,
    )
    print(f"真实环境：Prometheus={config.prometheus_url} Loki={config.loki_url} "
          f"Git={config.git_repos or '未配置'}")
    await preflight(config, case.service)

    client = LLMClient.from_env()
    print(f"模型：{client.model}  案例：{case.case_id}（{case.service}）\n")
    row, result = await run_real_case(case, client, config)
    print(f"{row.case_id:<24} 报告={row.structure_ok} 根因命中={row.root_cause_hit} "
          f"根因={row.root_cause_id}「{row.root_cause_claim}」 "
          f"证据覆盖={row.evidence_coverage:.2f} "
          f"禁止结论命中={row.forbidden_conclusion_hit} 工具={row.tool_calls} "
          f"轮数={row.rounds} tokens={row.tokens} 耗时={row.duration_ms}ms "
          f"停止={row.stopped_by}")

    traces = {}
    if args.trace:
        trace = build_trace(result)
        traces[row.case_id] = trace
        print(f"\n==================== trace: {row.case_id} ====================")
        print(json.dumps(trace, ensure_ascii=False, indent=2))

    summary = summarize([row])
    print("\n汇总指标：")
    print(json.dumps(summary, ensure_ascii=False, indent=2))

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"real_eval_{datetime.now():%Y%m%d_%H%M%S}.json"
    payload = {
        "mode": "real",
        "model": client.model,
        "base_url": client.base_url,
        "environment": {
            "prometheus_url": config.prometheus_url,
            "loki_url": config.loki_url,
            "prometheus_services": list(config.prometheus_services),
            "loki_services": config.loki_services,
            "git_repos": config.git_repos,
        },
        "cases": [asdict(row)],
        "summary": summary,
    }
    if traces:
        payload["traces"] = traces
    out_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已保存：{out_file}")


if __name__ == "__main__":
    asyncio.run(main())
