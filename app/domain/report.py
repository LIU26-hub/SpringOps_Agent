"""报告结构：每条结论必须按编号引用候选说法和证据。

对应文档第 3 周交付物里的「报告 Schema」。

为什么 confidence 是三个档而不是 0.83 这种小数？
模型给不出真实校准过的概率。它写 0.83 和写 0.79 没有任何区别，
但读的人会以为这是统计出来的数字 —— 这叫假精确，比不写更危险。
high / medium / low 逼着人说清"我是有把握、还是将就、还是猜"。

为什么 validate 返回错误清单而不是抛异常？
校验失败是要**回填给模型让它重写**的（文档 9.5：可修正错误不该终止任务）。
抛异常会让整次调查白跑；返回清单则能原样塞回对话里。
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from app.domain.evidence import Claim, Evidence, Stance


class Confidence(str, Enum):
    HIGH = "high"        # 多个来源互相印证，且没有未解释的反驳证据
    MEDIUM = "medium"    # 证据方向一致，但只覆盖了一部分可能
    LOW = "low"          # 只够排除别的方向，本身还没被直接证实


class Verdict(str, Enum):
    """对一条候选说法的裁决：采信还是否掉。

    为什么必须有这个字段？
    一次调查里被否掉的候选说法往往比被采信的多（本次真跑是 3 个否掉、1 个采信）。
    没有 verdict 时，"我否掉了 C4" 只能写成一条没有支持证据的 finding ——
    规则会把它当成"凭空下结论"拦下来，于是模型要么永远交不出报告，
    要么被迫给被否掉的说法编一条支持证据。校验器会逼出造假，就是这个意思。
    """

    ACCEPT = "accept"
    REJECT = "reject"


@dataclass(frozen=True)
class Finding:
    claim_id: str
    """必须是候选清单里某个 Claim 的编号，不是说法原文。"""

    verdict: Verdict
    evidence_ids: tuple[str, ...]
    confidence: Confidence
    rationale: str = ""
    """为什么采信（或否掉）这个说法的取舍说明。

    当这个说法存在与 verdict 相反方向的证据时，必须写 ——
    例如你 accept 了 C4 却引用了反驳 C4 的证据，却不说为什么，
    等于把矛盾塞进报告让读的人自己猜。空着会被 validate 拦下。
    """


@dataclass(frozen=True)
class Report:
    service: str
    candidate_claims: tuple[Claim, ...]
    """候选说法清单。本步新增，也是堵漏的关键，见 validate 第 4 条规则。

    清单必须在动手查之前就定下来，不能等结论写完再倒推凑一份 ——
    那样它就失去意义了：永远是"结论 + 正好支持它的东西"，反方根本进不来。
    """

    root_cause_id: str | None
    """没查出来就填 None，不要硬凑一个。

    填了假根因比留空糟糕得多：下游会照着去改配置。
    """

    findings: tuple[Finding, ...]
    open_claim_ids: tuple[str, ...] = ()
    """还缺什么数据才能定论的说法编号。

    这一步是「打架」的落脚点。有矛盾不丢人，瞒着矛盾才丢人。
    第 4 周的续跑逻辑就看这个字段决定要不要再问一轮。
    """

    evidence: tuple[Evidence, ...] = ()
    """最终报告引用的证据原文，持久化后供 /evidence 接口查询。"""

    timeline: tuple[dict[str, Any], ...] = ()
    """按时间排序的异常、日志、指标变化和部署事件。"""

    recommendations: tuple[dict[str, Any], ...] = ()
    """建议操作及其预期效果、风险和回滚思路。"""

    limitations: tuple[str, ...] = ()
    """数据缺失、工具不可用或无法验证的假设。"""


def validate(report: Report, evidence: list[Evidence]) -> list[str]:
    """检查报告有没有老实引用证据。返回空列表 = 通过。"""
    eid_set = {ev.evidence_id for ev in evidence}
    claims_by_id = {c.claim_id: c for c in report.candidate_claims}
    errors: list[str] = []

    def label(claim_id: str) -> str:
        c = claims_by_id.get(claim_id)
        return f"{claim_id}「{c.text}」" if c else claim_id

    if report.findings and not report.candidate_claims:
        errors.append("有结论却没有候选说法清单，校验无从进行")
        return errors

    # ---- 1. 编号必须真实存在 ----
    for finding in report.findings:
        if finding.claim_id not in claims_by_id:
            errors.append(f"结论引用了不在候选清单里的说法编号 {finding.claim_id}")
        for eid in finding.evidence_ids:
            if eid not in eid_set:
                errors.append(f"{eid} 不存在于证据表，属于编造引用")

    if report.root_cause_id and report.root_cause_id not in claims_by_id:
        errors.append(f"root_cause_id={report.root_cause_id} 不在候选清单里，根因不能凭空冒出来")

    # ---- 2. 引证纪律：支持要引全，反驳更要引 ----
    #    accept 时"有利"是支持证据、"不利"是反驳证据；reject 时正好反过来。
    #    两边规则完全对称：有利的必须引全（不能空口），不利的必须引（不能只挑有利的），
    #    引了不利证据就必须在 rationale 里解释取舍。
    for finding in report.findings:
        if finding.claim_id not in claims_by_id:
            continue
        related = [ev for ev in evidence if ev.claim_id == finding.claim_id]
        if not related:
            errors.append(f"说法{label(finding.claim_id)}在证据表里没被检验过，是凭空下的")
            continue

        supported = [ev.evidence_id for ev in related if ev.stance is Stance.SUPPORTS]
        refuted = [ev.evidence_id for ev in related if ev.stance is Stance.REFUTES]

        accepting = finding.verdict is Verdict.ACCEPT
        favorable, unfavorable = (supported, refuted) if accepting else (refuted, supported)
        fav_word = "支持" if accepting else "反驳"
        unfav_word = "反驳" if accepting else "支持"
        action = "采信" if accepting else "否掉"
        name = label(finding.claim_id)

        if not favorable:
            errors.append(
                f"说法{name}{action}却没有任何{fav_word}它的证据，"
                + ("只有反驳" if accepting else "只有支持")
            )

        missing = [e for e in favorable if e not in finding.evidence_ids]
        if missing:
            errors.append(f"说法{name}漏引了{fav_word}它的证据：{missing}")

        # ★ 本文件最要紧的一条：与裁决相反方向的证据必须一起引，不能只挑有利的。
        hiding = [e for e in unfavorable if e not in finding.evidence_ids]
        if hiding:
            errors.append(
                f"说法{name}有{unfav_word}证据 {hiding} 却没被引用 —— "
                f"只挑有利证据的结论不予接受，请说明为何仍{action}该说法"
            )
        elif unfavorable and not finding.rationale.strip():
            errors.append(
                f"说法{name}存在{unfav_word}证据 {unfavorable}，但 rationale 为空 —— "
                f"请说明为何仍{action}该说法"
            )

    # ---- 3. 每个候选说法都必须有交代 ----
    concluded = {f.claim_id for f in report.findings}
    for claim_id in report.open_claim_ids:
        if claim_id not in claims_by_id:
            errors.append(f"open_claim_ids 里的 {claim_id} 不在候选清单里，待定也得是指定的说法")
        elif claim_id in concluded:
            errors.append(f"候选说法{label(claim_id)}既有结论又被列入待定，一条说法只能占一个位置")
    addressed = concluded | set(report.open_claim_ids)
    for claim_id in claims_by_id:
        if claim_id not in addressed:
            errors.append(
                f"候选说法{label(claim_id)}既没给结论也没列入待定，被静默跳过了"
            )

    if report.root_cause_id and report.root_cause_id in claims_by_id:
        accepted = {f.claim_id for f in report.findings if f.verdict is Verdict.ACCEPT}
        if report.root_cause_id not in accepted:
            errors.append(
                f"root_cause_id={report.root_cause_id} 没有被任何 verdict=accept 的 finding 采信，"
                "不能当根因"
            )

    if report.root_cause_id and not report.findings:
        errors.append("给了 root_cause_id 却没有任何 finding，等于结论没有依据")
    return errors
