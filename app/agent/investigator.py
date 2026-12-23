"""第 3 周第 5 步：三段式调查 —— 先列候选说法，再查证据，最后交结构化报告。

  第 1 段  只列候选说法，不给工具、不许下结论       -> C1..Cn
  第 2 段  带着这份清单去调工具                      -> 复用 AgentLoop
  第 3 段  交 JSON 报告，validate 校验；不过就回填错误清单重写

为什么清单必须先列？
如果让模型先查完再倒推"我考虑过哪些说法"，那清单永远是"结论 + 正好支持它的证据"，
没想到的方向永远补不回来。清单的价值全在它的生成时机。

为什么第 2 段不重写一遍工具循环？
AgentLoop 已经处理了白名单、参数错误、预算、tool_call_id 配对。
这里只需要在它无法继续（给不出工具调用）时接手解析报告 ——
用的是 loop.resume() 把错误清单当一条 user 消息塞回去，不另起炉灶。
"""

import json
from dataclasses import dataclass, field
from typing import Any

from app.agent.llm_client import LLMClient
from app.agent.loop import AgentLoop
from app.domain.evidence import Claim, Evidence, Stance
from app.domain.report import Confidence, Finding, Report, Verdict, validate
from app.harness.budget import ExecutionBudget
from app.harness.tool_registry import ToolRegistry

CLAIMS_PROMPT = (
    "你是 Spring Boot 故障诊断助手。现在只做一件事："
    "针对用户描述的现象，列出所有可能造成它的候选根因说法。\n"
    "要求：\n"
    "- 不要下结论，不要调用工具。\n"
    "- 每条写成一句可以被数据判真伪的话，3 到 6 条。\n"
    "- 只输出 JSON，不要解释文字，不要代码块标记："
    '{"claims": ["说法1", "说法2"]}'
)

REPORT_RULES = """
调查到此结束。不要再调用工具，直接输出一个 JSON 报告（不要解释文字，不要代码块标记）：
{
  "evidence": [
    {"evidence_id": "E1", "source": "工具名",
     "observation": "只写工具返回的原始事实，不要写判断",
     "claim_id": "C1", "stance": "supports 或 refutes"}
  ],
  "findings": [
    {"claim_id": "C1", "verdict": "accept 或 reject", "evidence_ids": ["E1"],
     "confidence": "high 或 medium 或 low", "rationale": "为什么采信或否掉这个说法"}
  ],
  "root_cause_id": "C1 或 null",
  "open_claim_ids": []
}
硬性规则：
- 每个候选说法都要出现在 findings 或 open_claim_ids 里，一条都不能漏。
- verdict 只有两种：accept=采信，reject=否掉。否掉的也要写进 findings，不要删。
- accept 必须有支持它的证据；reject 必须有反驳它的证据。
- 同一条数据可以既支持某个说法、又反驳另一个说法，那算两条 evidence，observation 原文照抄。
- 不管 accept 还是 reject，与裁决相反方向的证据也要写进 evidence_ids，
  并在 rationale 里说明为何仍这样裁决（比如否掉了 C4 但有人支持过它）。
- root_cause_id 必须是一个 verdict=accept 的说法编号，没查出来就填 null。
- evidence_id 从 E1 起编号，不得引用不存在的编号。
"""


@dataclass
class InvestigationResult:
    report: Report | None
    claims: list[Claim]
    errors: list[str] = field(default_factory=list)
    repairs: int = 0
    stopped_by: str = "validated"
    messages: list[dict[str, Any]] = field(default_factory=list)
    rounds: int = 0
    total_tokens: int = 0
    repair_log: list[list[str]] = field(default_factory=list)
    """每次被校验打回时喂给模型的错误清单，按发生顺序。

    校验通过时 errors 会被清空，但"模型改过什么"仍然要看得到 —— 那是整次调查里最有信息量的部分。
    """


def _strip_fence(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else ""
    if t.rstrip().endswith("```"):
        t = t.rstrip()[:-3]
    return t.strip()


@dataclass
class Investigator:
    client: LLMClient
    registry: ToolRegistry
    budget: ExecutionBudget
    max_repairs: int = 2

    async def run(self, question: str, service: str = "order-service") -> InvestigationResult:
        claims = await self._collect_claims(question)
        if not claims:
            return InvestigationResult(
                report=None, claims=[], errors=["没能得到候选说法清单"],
                stopped_by="claims_failed",
                rounds=self.budget.rounds, total_tokens=self.budget.tokens,
            )

        loop = AgentLoop(client=self.client, registry=self.registry, budget=self.budget)
        outcome = await loop.investigate(question, system_extra=self._rules(claims))

        repairs = 0
        repair_log: list[list[str]] = []
        while True:
            if outcome.answer is None:
                # 预算耗尽时 _run 压根没给出答案，不是"报告写错了"
                return InvestigationResult(
                    None, claims, [outcome.stopped_by], repairs, "budget_exhausted",
                    outcome.messages, outcome.rounds, outcome.total_tokens, repair_log,
                )

            report, errors = self._parse_and_validate(outcome.answer, claims, service)
            if not errors and report is not None:
                return InvestigationResult(
                    report, claims, [], repairs, "validated",
                    outcome.messages, outcome.rounds, outcome.total_tokens, repair_log,
                )

            if repairs >= self.max_repairs:
                return InvestigationResult(
                    None, claims, errors, repairs, "max_repairs",
                    outcome.messages, outcome.rounds, outcome.total_tokens, repair_log,
                )

            repairs += 1
            repair_log.append(errors)
            outcome = await loop.resume(outcome.messages, self._repair_prompt(errors))

    # ------------------------------------------------------------ 第 1 段
    async def _collect_claims(self, question: str) -> list[Claim]:
        if not self.budget.start_round():
            return []
        resp = await self.client.complete(
            [{"role": "system", "content": CLAIMS_PROMPT},
             {"role": "user", "content": question}],
            tools=None,
        )
        self.budget.record_tokens(resp.usage.get("total_tokens", 0))
        try:
            obj = json.loads(_strip_fence(resp.content or ""))
            texts = [str(t).strip() for t in obj["claims"] if str(t).strip()]
        except (json.JSONDecodeError, KeyError, TypeError):
            return []
        return [Claim(f"C{i}", t) for i, t in enumerate(texts[:8], start=1)]

    # ------------------------------------------------------------ 第 2 段
    def _rules(self, claims: list[Claim]) -> str:
        lines = "\n".join(f"{c.claim_id}. {c.text}" for c in claims)
        return f"\n\n候选说法清单（必须逐一处理，不得遗漏）：\n{lines}\n{REPORT_RULES}"

    # ------------------------------------------------------------ 第 3 段
    def _parse_and_validate(
        self, content: str, claims: list[Claim], service: str
    ) -> tuple[Report | None, list[str]]:
        raw = _strip_fence(content)
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError as exc:
            return None, [f"输出不是合法 JSON（{exc.msg}），请只输出 JSON 对象，不要解释文字"]
        if not isinstance(obj, dict):
            return None, ["JSON 顶层必须是对象 {...}"]

        errors: list[str] = []
        evidence: list[Evidence] = []
        for i, item in enumerate(obj.get("evidence") or []):
            try:
                evidence.append(Evidence(
                    evidence_id=str(item["evidence_id"]),
                    source=str(item["source"]),
                    observation=str(item["observation"]),
                    claim_id=str(item["claim_id"]),
                    stance=Stance(item["stance"]),
                ))
            except (KeyError, ValueError, TypeError) as exc:
                errors.append(f"evidence[{i}] 格式不对：{exc}")

        findings: list[Finding] = []
        for i, item in enumerate(obj.get("findings") or []):
            try:
                findings.append(Finding(
                    claim_id=str(item["claim_id"]),
                    verdict=Verdict(item["verdict"]),
                    evidence_ids=tuple(str(e) for e in item["evidence_ids"]),
                    confidence=Confidence(item["confidence"]),
                    rationale=str(item.get("rationale", "")),
                ))
            except (KeyError, ValueError, TypeError) as exc:
                errors.append(f"findings[{i}] 格式不对：{exc}")

        ids = [ev.evidence_id for ev in evidence]
        if len(ids) != len(set(ids)):
            errors.append(f"evidence_id 有重复：{ids}")

        if errors:
            return None, errors

        report = Report(
            service=service,
            candidate_claims=tuple(claims),
            root_cause_id=obj.get("root_cause_id"),
            findings=tuple(findings),
            open_claim_ids=tuple(str(c) for c in (obj.get("open_claim_ids") or [])),
        )
        return report, validate(report, evidence)

    @staticmethod
    def _repair_prompt(errors: list[str]) -> str:
        listed = "\n".join(f"- {e}" for e in errors)
        return (
            "你上一份报告没通过校验：\n"
            f"{listed}\n\n"
            "请针对上面的问题修改，重新输出完整的 JSON 报告（格式同上），不要调用工具。"
        )
