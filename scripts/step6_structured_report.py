"""第 3 周第 5 步：三段式调查 + 报告校验，真跑一次。

跑法：  python scripts\\step6_structured_report.py

这一次会调 3~5 次模型（列说法 + 调查 + 出报告，可能需要一次重写；
报告里若有待定说法，还会续跑一轮专门查它们）。
每次重写的错误清单都会打印出来，你能看到校验器是怎么把模型按回去改的。
"""

import asyncio

from dotenv import load_dotenv

from app.agent.investigator import Investigator
from app.agent.llm_client import LLMClient
from app.harness.budget import ExecutionBudget
from app.harness.policy_engine import PolicyEngine
from app.harness.tool_registry import ToolRegistry
from app.tools.base import MockMetricsTool
from app.tools.mock_log_tool import MockLogTool
from step4_run_loop import DATASET, LOGS

load_dotenv()


async def main() -> None:
    registry = ToolRegistry()
    registry.register(MockMetricsTool(dataset=DATASET))
    registry.register(MockLogTool(dataset=LOGS))

    investigator = Investigator(
        client=LLMClient.from_env(),
        registry=registry,
        budget=ExecutionBudget(max_rounds=8, max_tool_calls=20, max_calls_per_tool=5),
        max_continuations=1,
        policy=PolicyEngine.of("query_metrics", "query_logs"),   # 任务级权限：只放开这两个工具
    )
    result = await investigator.run("order-service 最近 10 分钟 5xx 升高，帮我看看是什么情况。")

    print(f"结果 = {result.stopped_by}   重写 {result.repairs} 次   续跑 {result.continuations} 次   "
          f"{result.rounds} 轮   {result.total_tokens} tokens")

    print("\n候选说法（第 1 段，未查数据前定下的）：")
    for c in result.claims:
        print(f"  {c.claim_id}  {c.text}")

    for i, errs in enumerate(result.repair_log, start=1):
        print(f"\n第 {i} 次被校验拦下，喂回给模型的是：")
        for e in errs:
            print(f"  - {e}")

    if result.continuations:
        print("\n每份通过校验的报告还剩下哪些待定说法：")
        for i, open_ids in enumerate(result.open_history, start=1):
            print(f"  第 {i} 份：{'无待定' if not open_ids else '待定 ' + ', '.join(open_ids)}")

    if result.errors:
        heading = "最终仍未通过校验的原因：" if result.report is None else "续跑未通过校验（沿用上一份报告）："
        print(f"\n{heading}")
        for e in result.errors:
            print(f"  - {e}")

    report = result.report
    if report is None:
        print("\n没有可交付的报告。")
        return

    print(f"\n最终报告：根因 = {report.root_cause_id}")
    for f in report.findings:
        verdict = "采信" if f.verdict.value == "accept" else "否掉"
        print(f"  [{f.claim_id}] {verdict}  置信度={f.confidence.value}  引用={list(f.evidence_ids)}")
        if f.rationale:
            print(f"        取舍：{f.rationale}")
    if report.open_claim_ids:
        print(f"  仍待定：{list(report.open_claim_ids)}")

    print(f"\n执行记录（共 {len(result.execution_records)} 条）：")
    for r in result.execution_records:
        print(f"  {r.execution_id}  {r.tool_name:<14} {r.status.value:<10} {r.duration_ms}ms")


if __name__ == "__main__":
    asyncio.run(main())
