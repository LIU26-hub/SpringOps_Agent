"""报告结构：每条结论必须指出它引用了哪几条证据。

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

from app.domain.evidence import Evidence, Stance


class Confidence(str, Enum):
    HIGH = "high"        # 多个来源互相印证，且没有未解释的反驳证据
    MEDIUM = "medium"    # 证据方向一致，但只覆盖了一部分可能
    LOW = "low"          # 只够排除别的方向，本身还没被直接证实


@dataclass(frozen=True)
class Finding:
    claim: str
    """必须和 Evidence.claim 一字不差。

    这不是洁癖：校验器靠这句话去证据表里捞"和这个说法有关的所有证据"。
    写成近义词就捞不到，反驳那条证据会凭空消失，报告于是变得无懈可击但其实没人检验过。
    """

    evidence_ids: tuple[str, ...]
    confidence: Confidence


@dataclass(frozen=True)
class Report:
    service: str
    root_cause: str | None
    """没查出来就填 None，不要硬凑一个。

    填了假根因比留空糟糕得多：下游会照着去改配置。
    """

    findings: tuple[Finding, ...]
    unresolved: tuple[str, ...] = ()
    """还缺什么数据才能定论。

    这一步是 E7 那种"打架"的落脚点。有矛盾不丢人，
    瞒着矛盾才丢人。第 4 周的续跑逻辑就看这个字段决定要不要再问一轮。
    """


def validate(report: Report, evidence: list[Evidence]) -> list[str]:
    """检查报告有没有老实引用证据。返回空列表 = 通过。"""
    index = {ev.evidence_id: ev for ev in evidence}
    errors: list[str] = []

    if report.root_cause and not report.findings:
        errors.append("给了 root_cause 却没有任何 finding，等于结论没有依据")

    for finding in report.findings:
        for eid in finding.evidence_ids:
            if eid not in index:
                errors.append(f"{eid} 不存在于证据表，属于编造引用")

        related = [ev for ev in evidence if ev.claim == finding.claim]
        if not related:
            errors.append(f"说法「{finding.claim}」在证据表里没被检验过，是凭空下的")
            continue

        supported = [ev.evidence_id for ev in related if ev.stance is Stance.SUPPORTS]
        refuted = [ev.evidence_id for ev in related if ev.stance is Stance.REFUTES]

        if not supported:
            errors.append(f"说法「{finding.claim}」没有任何支持它的证据，只有反驳")

        missing = [e for e in supported if e not in finding.evidence_ids]
        if missing:
            errors.append(f"「{finding.claim}」漏引了支持它的证据：{missing}")

        # ★ 本文件最要紧的一条：反驳自己说法的证据必须一起引。
        #   不引就等于把 E7 那种不利数据悄悄删掉。
        hiding = [e for e in refuted if e not in finding.evidence_ids]
        if hiding:
            errors.append(
                f"「{finding.claim}」有反驳证据 {hiding} 却没被引用 —— "
                "只挑有利证据的结论不予接受，请说明为何仍采信该说法"
            )
    return errors
