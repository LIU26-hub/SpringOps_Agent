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

第 4 周把 open_claim_ids 接上了：报告通过校验但还有待定说法时，
用同一个 loop.resume() 再给一轮补充调查，点名那几条待定说法。
续跑次数用完仍定不下来就如实交付（stopped_by=open_claims_remain）；
续跑失败（预算耗尽或改不对）则沿用上一份通过校验的报告 —— 不把诚实报告扔掉。
"""

import json
from dataclasses import dataclass, field
from typing import Any

from app.agent.llm_client import LLMClient
from app.agent.loop import AgentLoop
from app.domain.evidence import Claim, Evidence, Stance
from app.domain.report import Confidence, Finding, Report, Verdict, validate
from app.harness.budget import ExecutionBudget
from app.harness.execution_manager import ExecutionRecord, ExecutionStore
from app.harness.policy_engine import PolicyEngine
from app.harness.task_control import TaskControl
from app.harness.tool_registry import ToolRegistry

CLAIMS_PROMPT = (
    "你是 Spring Boot 故障诊断助手。现在只做一件事："
    "针对用户描述的现象，列出所有可能造成它的候选根因说法。\n"
    "要求：\n"
    "- 不要下结论，不要调用工具。\n"
    "- 每条写成一句可以被数据判真伪的话，3 到 6 条。\n"
    "- 每条必须具体到可查证的组件或机制，例如“Redis 连接被拒绝”“数据库慢查询导致连接池耗尽”"
    "“OrderController 空指针异常”“实例内存不足被 OOM 重启”；\n"
    "- 先从下列故障机制类别中选出与现象最相关的 3～6 类，避免漏掉真实方向：\n"
    "  1) 应用代码异常：未捕获异常（NullPointerException、IllegalArgumentException 等）、"
    "参数校验、业务逻辑异常；\n"
    "  2) 数据库：慢查询、死锁/锁等待、事务阻塞、连接池耗尽；\n"
    "  3) 缓存/Redis：连接被拒绝、命令超时；\n"
    "  4) 运行时资源：CPU 饱和（含正则/热点代码）、Full GC 停顿、内存溢出/OOM、实例重启；\n"
    "  5) 线程池与并发：线程池队列满/任务拒绝、消费者并发或订阅配置不足；\n"
    "  6) 下游依赖：HTTP/RPC 超时、重试放大、熔断/降级；\n"
    "  7) 消息队列：毒消息/反序列化失败、消费重试循环、消息堆积；\n"
    "  8) 发布与配置变更：新版本回归、配置错误/变更、回滚；\n"
    "- 不要只停留在“重启”“超时”“积压”这些表面现象，要列出可能造成它们的内部机制："
    "例如现象是“实例重启”时，除了 OOM、探针失败、发布变更，也要考虑代码未捕获异常；"
    "现象是“消息积压”时，除了并发不足、下游慢，也要考虑数据库死锁和毒消息重试。\n"
    "- 禁止“下游服务异常”“依赖故障”“资源不足”“代码有问题”这类笼统说法 —— "
    "它们覆盖太宽，任何一条证据都无法证明或推翻。\n"
    "- 只输出 JSON，不要解释文字，不要代码块标记："
    '{"claims": ["说法1", "说法2"]}'
)

REPORT_RULES = """
调查到此结束。不要再调用工具，直接输出一个 JSON 报告（不要解释文字，不要代码块标记）：
{
  "evidence": [
    {"evidence_id": "E1", "source": "工具名",
     "observation": "只写工具返回的原始事实，不要写判断",
     "claim_id": "C1", "stance": "supports 或 refutes",
     "query": "查询条件，如 service=seatflow, metric=error_rate, window=10m",
     "time_range": "证据覆盖的时间范围", "raw_ref": "原始数据引用，如 execution_id"}
  ],
  "findings": [
    {"claim_id": "C1", "verdict": "accept 或 reject", "evidence_ids": ["E1"],
     "confidence": "high 或 medium 或 low", "rationale": "为什么采信或否掉这个说法"}
  ],
  "root_cause_id": "C1 或 null",
  "open_claim_ids": [],
  "timeline": [
    {"ts": "时间", "event": "按时间排序的异常、日志、指标变化或部署事件"}
  ],
  "recommendations": [
    {"action": "建议操作", "expected_effect": "预期效果",
     "risk": "风险", "rollback": "回滚思路"}
  ],
  "limitations": ["数据缺失、工具不可用或无法验证的假设"]
}
硬性规则：
- 每个候选说法都要出现在 findings 或 open_claim_ids 里，一条都不能漏。
- open_claim_ids 只放确实缺数据、既不能采信也不能否掉的说法编号；能判的必须给 verdict。
  系统会针对待定说法再给一轮补充调查。
- verdict 只有两种：accept=采信，reject=否掉。否掉的也要写进 findings，不要删。
- accept 必须有支持它的证据；reject 必须有反驳它的证据。
- 同一条数据可以既支持某个说法、又反驳另一个说法，那算两条 evidence，observation 原文照抄。
- 不管 accept 还是 reject，与裁决相反方向的证据也要写进 evidence_ids，
  并在 rationale 里说明为何仍这样裁决（比如否掉了 C4 但有人支持过它）。
- root_cause_id 必须是一个 verdict=accept 的说法编号，没查出来就填 null。
- evidence_id 从 E1 起编号，不得引用不存在的编号。
- timeline、recommendations、limitations 没有内容时输出空数组；不要编造没查到的数据。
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

    continuations: int = 0
    """发起过几次续跑（补充调查轮次）。"""

    open_history: list[tuple[str, ...]] = field(default_factory=list)
    """每份通过校验的报告里还剩哪些待定说法，按发生顺序；最后一项是最终报告的。"""

    execution_records: list[ExecutionRecord] = field(default_factory=list)
    """整次调查（含续跑）每一次工具调用的执行记录。"""


def _strip_fence(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else ""
    if t.rstrip().endswith("```"):
        t = t.rstrip()[:-3]
    return t.strip()


def _parse_timeline(raw: Any) -> tuple[dict[str, Any], ...]:
    if not isinstance(raw, list):
        return ()
    items: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        event = str(item.get("event") or item.get("description") or "").strip()
        ts = str(item.get("ts") or item.get("time") or "").strip()
        if event or ts:
            items.append({"ts": ts, "event": event})
    return tuple(items)


def _parse_recommendations(raw: Any) -> tuple[dict[str, Any], ...]:
    if not isinstance(raw, list):
        return ()
    items: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        action = str(item.get("action") or "").strip()
        if not action:
            continue
        items.append({
            "action": action,
            "expected_effect": str(item.get("expected_effect") or "").strip(),
            "risk": str(item.get("risk") or "").strip(),
            "rollback": str(item.get("rollback") or "").strip(),
        })
    return tuple(items)


def _parse_limitations(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(str(item).strip() for item in raw if str(item).strip())


@dataclass
class Investigator:
    client: LLMClient
    registry: ToolRegistry
    budget: ExecutionBudget
    max_repairs: int = 2
    max_continuations: int = 1
    """最多续跑几轮。续跑和重写共用同一个 budget：一个任务一本账。"""
    policy: PolicyEngine | None = None
    """任务允许调用哪些工具、单次调用最多等多久。不传就默认放开注册表里全部工具。"""
    control: TaskControl | None = None
    """整单的时限与取消开关。不传就按 TASK_TIMEOUT_SECONDS 新建一个；传进来则调用方可随时 cancel()。"""

    async def run(self, question: str, service: str = "order-service",
                  task_id: str | None = None,
                  store: ExecutionStore | None = None) -> InvestigationResult:
        control = self.control or TaskControl.from_env()
        stop = control.stop_reason()
        if stop:
            return InvestigationResult(
                report=None, claims=[], errors=[stop],
                stopped_by="cancelled" if control.cancelled else "timeout",
                rounds=self.budget.rounds, total_tokens=self.budget.tokens,
            )

        prompt = f"目标服务：{service}\n故障现象：{question}"
        claims = await self._collect_claims(prompt)
        if not claims:
            return InvestigationResult(
                report=None, claims=[], errors=["没能得到候选说法清单"],
                stopped_by="claims_failed",
                rounds=self.budget.rounds, total_tokens=self.budget.tokens,
            )

        loop = AgentLoop(client=self.client, registry=self.registry, budget=self.budget,
                         policy=self.policy, control=control,
                         store=store, task_id=task_id)
        outcome = await loop.investigate(prompt, system_extra=self._rules(claims))

        repairs = 0                 # 总共改了几次报告
        repairs_this_report = 0     # 当前这份报告已经改了几次（每份报告各有 max_repairs 次机会）
        repair_log: list[list[str]] = []
        continuations = 0
        open_history: list[tuple[str, ...]] = []
        last_report: Report | None = None

        def done(report: Report | None, errors: list[str], stopped_by: str) -> InvestigationResult:
            return InvestigationResult(
                report, claims, errors, repairs, stopped_by,
                outcome.messages, outcome.rounds, outcome.total_tokens, repair_log,
                continuations, open_history, outcome.execution_records,
            )

        while True:
            if outcome.answer is None:
                stop = control.stop_reason()
                if stop:
                    # 任务级超时/取消：和预算耗尽一样收尾；已有通过校验的报告就照交。
                    return done(last_report, [stop] if last_report is None else [],
                                "cancelled" if control.cancelled else "timeout")
                # 预算耗尽时 _run 压根没给出答案，不是"报告写错了"。
                # 如果之前已经有一份通过校验的报告（续跑途中预算用完），就交付它。
                return done(last_report, [outcome.stopped_by] if last_report is None else [],
                            "budget_exhausted")

            report, errors = self._parse_and_validate(outcome.answer, claims, service)
            if errors:
                if repairs_this_report >= self.max_repairs:
                    return done(last_report, errors, "max_repairs")
                repairs += 1
                repairs_this_report += 1
                repair_log.append(errors)
                outcome = await loop.resume(outcome.messages, self._repair_prompt(errors))
                continue

            last_report = report
            open_history.append(report.open_claim_ids)

            if not report.open_claim_ids:
                return done(report, [], "validated")

            if continuations >= self.max_continuations:
                return done(report, [], "open_claims_remain")

            continuations += 1
            repairs_this_report = 0
            outcome = await loop.resume(outcome.messages, self._continue_prompt(report))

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
                    query=str(item.get("query") or ""),
                    time_range=str(item.get("time_range") or ""),
                    raw_ref=str(item.get("raw_ref") or ""),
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
            evidence=tuple(evidence),
            timeline=_parse_timeline(obj.get("timeline")),
            recommendations=_parse_recommendations(obj.get("recommendations")),
            limitations=_parse_limitations(obj.get("limitations")),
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

    @staticmethod
    def _continue_prompt(report: Report) -> str:
        wanted = set(report.open_claim_ids)
        lines = "\n".join(
            f"- {c.claim_id}「{c.text}」" for c in report.candidate_claims if c.claim_id in wanted
        )
        return (
            "你上一份报告里把这些候选说法列成了待定（还缺数据，无法定论）：\n"
            f"{lines}\n\n"
            "请继续调用工具，专门针对这些说法补充查证。查完后重新输出完整的 JSON 报告"
            "（格式同上，不要解释文字，不要代码块标记）：\n"
            "- 候选说法清单不变，不得新增或删除编号；\n"
            "- evidence 列出两轮查到的全部证据，evidence_id 不得重复；\n"
            "- 仍然定不下来的可以继续留在 open_claim_ids 里，不要硬下结论。"
        )
