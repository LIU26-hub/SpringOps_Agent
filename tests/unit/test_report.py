"""报告校验的单元测试。

这批测试的重点全在失败场景：正常路径只有一条，
但"模型怎么写一份看起来没问题、其实不诚实的报告"有好几种，每种都得拦住。
"""

from app.domain.evidence import Claim, Evidence, Stance
from app.domain.report import Confidence, Finding, Report, validate

SLOW = Claim("C2", "根因是数据库慢查询（1.9s）拖垮了请求")
REDIS = Claim("C6", "根因是 Redis 不可达")

EVIDENCE = [
    Evidence("E2", "query_metrics", "p95_latency_ms: 10:00=180, 10:10=210",
             "C2", Stance.REFUTES),
    Evidence("E6", "query_logs", "10:08 Unable to connect to redis://10.0.0.5:6379",
             "C6", Stance.SUPPORTS),
    Evidence("E7", "query_logs", "10:09 WARN slow query took 1.9s",
             "C2", Stance.SUPPORTS),
    Evidence("E8", "query_logs", "10:07 NullPointerException at OrderController.java:88",
             "C6", Stance.REFUTES),
]


def make(findings=(), open_ids=(), root_cause: str | None = "C6",
         claims=(SLOW, REDIS)) -> Report:
    return Report("order-service", tuple(claims), root_cause, tuple(findings), tuple(open_ids))


def test_honest_report_passes():
    """两边证据都引、每个候选说法都有交代，校验就该闭嘴。"""
    errors = validate(make(
        findings=[Finding("C2", ("E7", "E2"), Confidence.LOW,
                          rationale="E2 的 p95 没涨说明慢查询不是主因"),
                  Finding("C6", ("E6", "E8"), Confidence.MEDIUM,
                          rationale="E8 的 NPE 早于 Redis 拒绝，但更可能是连接池失效的结果")],
    ), EVIDENCE)
    assert errors == []


def test_hiding_refuting_evidence_is_rejected():
    """本模块存在的理由。

    只引支持 Redis 的 E6，把反驳它的 E8（那句更早的 NPE）藏掉 ——
    这份报告读起来比诚实版更有说服力，但结论方向可能是反的。
    """
    errors = validate(make(findings=[
        Finding("C2", ("E7", "E2"), Confidence.LOW, rationale="p95 没涨"),
        Finding("C6", ("E6",), Confidence.HIGH),
    ]), EVIDENCE)
    assert len(errors) == 1
    assert "只挑有利证据" in errors[0] and "E8" in errors[0]


def test_citing_refuting_evidence_without_rationale_is_rejected():
    """反驳证据引了，却不说为什么还站得住 —— 等于把矛盾丢给读的人自己猜。"""
    errors = validate(make(findings=[
        Finding("C2", ("E7", "E2"), Confidence.LOW, rationale="p95 没涨"),
        Finding("C6", ("E6", "E8"), Confidence.MEDIUM),      # rationale 空
    ]), EVIDENCE)
    assert any("rationale 为空" in e for e in errors)


def test_fabricated_citation_is_rejected():
    """模型编一个不存在的编号 —— "不得编造"从 prompt 请求变成代码。"""
    errors = validate(make(findings=[
        Finding("C2", ("E7", "E2"), Confidence.LOW),
        Finding("C6", ("E99",), Confidence.HIGH),
    ]), EVIDENCE)
    assert any("E99 不存在于证据表" in e for e in errors)


def test_claim_not_in_candidate_list_is_rejected():
    """结论冒出来了，但它不在动手查之前定下的候选清单里。"""
    errors = validate(make(findings=[
        Finding("C9", ("E6",), Confidence.MEDIUM),
        Finding("C2", ("E7", "E2"), Confidence.LOW),
        Finding("C6", ("E6", "E8"), Confidence.MEDIUM),
    ]), EVIDENCE)
    assert any("不在候选清单里" in e for e in errors)


def test_root_cause_not_in_candidate_list_is_rejected():
    errors = validate(make(
        findings=[Finding("C2", ("E7", "E2"), Confidence.LOW),
                  Finding("C6", ("E6", "E8"), Confidence.MEDIUM)],
        root_cause="C7",
    ), EVIDENCE)
    assert any("根因不能凭空冒出来" in e for e in errors)


def test_silently_skipped_claim_is_rejected():
    """候选清单里有 C2，报告却对它一个字不提 —— 既不结论也不列入待定。

    这条堵的是"挑软柿子"：把难否的说法悄悄略过，只写自己有把握的那几条。
    """
    errors = validate(make(
        findings=[Finding("C6", ("E6", "E8"), Confidence.MEDIUM)],
    ), EVIDENCE)
    assert any("被静默跳过了" in e for e in errors)


def test_unresolved_claim_can_be_declared_instead():
    """承认没查清是合规出口，不算失败。

    有了这条，模型才敢老实写"待定"而不是硬凑一个结论。
    """
    errors = validate(make(
        findings=[Finding("C6", ("E6", "E8"), Confidence.MEDIUM,
                          rationale="NPE 更可能是连接池失效的结果")],
        open_ids=("C2",),
    ), EVIDENCE)
    assert errors == []


def test_claim_with_only_refuting_evidence_is_rejected():
    """一个说法只有反证、没有正证，就不该作为结论出现。"""
    one_sided = [Evidence("E2", "query_metrics", "p95 没涨", "C2", Stance.REFUTES)]
    errors = validate(make(
        findings=[Finding("C2", ("E2",), Confidence.LOW)],
        root_cause=None, claims=(SLOW,),
    ), one_sided)
    assert any("没有任何支持它的证据" in e for e in errors)
