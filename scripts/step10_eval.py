"""第 10 步（评估）：跑固定故障案例集，打印并保存一份评估报告。

跑法：  python scripts\\step10_eval.py
可选：  python scripts\\step10_eval.py --case redis_down
前提：  .env 里配好 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL
结果：  控制台打印每个案例得分和汇总指标，同时把完整结果存到
        eval_results/eval_YYYYmmdd_HHMMSS.json，便于不同版本之间对比。
"""

import argparse
import asyncio
import json
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from app.agent.llm_client import LLMClient
from app.evaluation.datasets.cases import CASES
from app.evaluation.metrics import summarize
from app.evaluation.runner import run_suite

load_dotenv()


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", help="只跑某一个案例（case_id）")
    parser.add_argument("--out", default="eval_results", help="结果输出目录")
    args = parser.parse_args()

    cases = tuple(c for c in CASES if not args.case or c.case_id == args.case)
    if not cases:
        raise SystemExit(f"没有这个案例：{args.case}")

    client = LLMClient.from_env()
    print(f"模型：{client.model}  案例数：{len(cases)}\n")
    rows = await run_suite(cases, lambda: client)
    for r in rows:
        print(f"{r.case_id:<16} 报告={r.structure_ok} 根因命中={r.root_cause_hit} "
              f"根因={r.root_cause_id}「{r.root_cause_claim}」 "
              f"证据覆盖={r.evidence_coverage:.2f} 工具={r.tool_calls} "
              f"轮数={r.rounds} tokens={r.tokens} 耗时={r.duration_ms}ms "
              f"停止={r.stopped_by}")

    summary = summarize(rows)
    print("\n汇总指标：")
    print(json.dumps(summary, ensure_ascii=False, indent=2))

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"eval_{datetime.now():%Y%m%d_%H%M%S}.json"
    payload = {
        "model": client.model,
        "base_url": client.base_url,
        "cases": [asdict(r) for r in rows],
        "summary": summary,
    }
    out_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已保存：{out_file}")


if __name__ == "__main__":
    asyncio.run(main())
