"""报告校验的单元测试。

这批测试的重点全在失败场景：正常路径只有一条，
但"模型怎么写一份看起来没问题、其实不诚实的报告"有好几种，每种都得拦住。
证据直接沿用 step5 里那 7 条真实编号和原话。
"""

from app.domain.evidence import Evidence, Stance
from app.domain.report import Confidence, Finding, Report, validate

REDIS_CLAIM = "根因是 Redis 不可达"
SLOW_CLAIM = "根因是数据库慢查询（1.9s）拖垮了请求"

EVIDENCE = [
    Evidence("E2", "query_metrics", "p95_latency_ms: 10:00=180, 10:10=210",
             SLOW_CLAIM, Stance.REFUTES),
    Evidence("E6", "query_logs", "10:08 Unable to connect to redis://10.0.0.5:6379",
             REDIS_CLAIM, Stance.SUPPORTS),
    Evidence("E7", "query_logs", "10:09 WARN slow query took 1.9s",
             SLOW_CLAIM, Stance.SUPPORTS),
]


def report_with(*findings: Finding, root_cause: str | None = REDIS_CLAIM) -> Report:
    return Report(service="order-service", root_cause=root_cause, findings=findings)


def test_honest_report_passes():
    """两边证据都引，校验就该闭嘴。"""
    errors = validate(report_with(
        Finding(REDIS_CLAIM, ("E6",), Confidence.HIGH),
        Finding(SLOW_CLAIM, ("E7", "E2"), Confidence.LOW),
    ), EVIDENCE)
    assert errors == []


def test_hiding_refuting_evidence_is_rejected():
    """本模块存在的理由。

    只引支持慢查询的 E7，把反驳它的 E2 藏掉 ——
    这份报告读起来比诚实版更"有说服力"，但结论方向是错的。
    注意断言里我连措辞都锁了：必须明确要求模型解释为何仍采信，
    不能只报"引用不完整"这种它看不懂该怎么改的话。
    """
    errors = validate(report_with(
        Finding(SLOW_CLAIM, ("E7",), Confidence.HIGH),
    ), EVIDENCE)
    assert len(errors) == 1
    assert "只挑有利证据" in errors[0]
    assert "E2" in errors[0]


def test_fabricated_citation_is_rejected():
    """模型编一个不存在的编号 —— "不得编造"从 prompt 请求变成代码。"""
    errors = validate(report_with(
        Finding(REDIS_CLAIM, ("E99",), Confidence.HIGH),
    ), EVIDENCE)
    assert any("E99 不存在于证据表" in e for e in errors)


def test_claim_never_tested_is_rejected():
    """结论冒出来了，但证据表里没有任何一条在检验这个说法。"""
    errors = validate(report_with(
        Finding("根因是机房网络抖动", ("E6",), Confidence.MEDIUM),
    ), EVIDENCE)
    assert any("没被检验过" in e for e in errors)


def test_root_cause_without_any_finding_is_rejected():
    errors = validate(report_with(root_cause=REDIS_CLAIM), EVIDENCE)
    assert errors == ["给了 root_cause 却没有任何 finding，等于结论没有依据"]


def test_claim_with_only_refuting_evidence_is_rejected():
    """一个说法只有反证、没有正证，就不该作为结论出现。"""
    one_sided = [Evidence("E2", "query_metrics", "p95 没涨", SLOW_CLAIM, Stance.REFUTES)]
    errors = validate(report_with(
        Finding(SLOW_CLAIM, ("E2",), Confidence.LOW), root_cause=None,
    ), one_sided)
    assert any("没有任何支持它的证据" in e for e in errors)
