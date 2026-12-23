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

from dataclasses import dataclass
from enum import Enum

from app.domain.evidence import Claim, Evidence, Stance


class Confidence(str, Enum):
    HIGH = "high"        # 多个来源互相印证，且没有未解释的反驳证据
    MEDIUM = "medium"    # 证据方向一致，但只覆盖了一部分可能
    LOW = "low"          # 只够排除别的方向，本身还没被直接证实


@dataclass(frozen=True)
class Finding:
    claim_id: str
    """必须是候选清单里某个 Claim 的编号，不是说法原文。"""

    evidence_ids: tuple[str, ...]
    confidence: Confidence
    rationale: str = ""
    """为什么采信（或否掉）这个说法的取舍说明。

    当这个说法有反驳证据时，必须写 —— 反驳证据引用了却不解释为何仍站得住，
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
    for finding in report.findings:
        if finding.claim_id not in claims_by_id:
            continue
        related = [ev for ev in evidence if ev.claim_id == finding.claim_id]
        if not related:
            errors.append(f"说法{label(finding.claim_id)}在证据表里没被检验过，是凭空下的")
            continue

        supported = [ev.evidence_id for ev in related if ev.stance is Stance.SUPPORTS]
        refuted = [ev.evidence_id for ev in related if ev.stance is Stance.REFUTES]

        if not supported:
            errors.append(f"说法{label(finding.claim_id)}没有任何支持它的证据，只有反驳")

        missing = [e for e in supported if e not in finding.evidence_ids]
        if missing:
            errors.append(f"说法{label(finding.claim_id)}漏引了支持它的证据：{missing}")

        # ★ 本文件最要紧的一条：反驳自己说法的证据必须一起引。
        hiding = [e for e in refuted if e not in finding.evidence_ids]
        if hiding:
            errors.append(
                f"说法{label(finding.claim_id)}有反驳证据 {hiding} 却没被引用 —— "
                "只挑有利证据的结论不予接受，请说明为何仍采信该说法"
            )
        elif refuted and not finding.rationale.strip():
            errors.append(
                f"说法{label(finding.claim_id)}存在反驳证据 {refuted}，但 rationale 为空 —— "
                "请说明为何仍采信该说法"
            )

    # ---- 3. 每个候选说法都必须有交代 ----
    addressed = {f.claim_id for f in report.findings} | set(report.open_claim_ids)
    for claim_id in claims_by_id:
        if claim_id not in addressed:
            errors.append(
                f"候选说法{label(claim_id)}既没给结论也没列入待定，被静默跳过了"
            )

    if report.root_cause_id and not report.findings:
        errors.append("给了 root_cause_id 却没有任何 finding，等于结论没有依据")
    return errors
