"""证据结构的单元测试。

文档 15.1：每实现一个模块，至少一个正常路径测试 + 一个失败场景测试。
这个模块最容易被写坏的地方是 observation 和判断混在一起，所以测试围绕这点。
"""

import dataclasses

import pytest

from app.domain.evidence import Claim, Evidence, Stance

# 就是 step4 真跑那一次里，日志工具返回的原话
REDIS_LINE = "10:08 Unable to connect to redis://10.0.0.5:6379: Connection refused"
NPE_LINE = "10:07 java.lang.NullPointerException at OrderController.java:88"


def test_same_observation_can_take_opposite_stances():
    """整个设计的全部意义在这条测试里。

    同一条原始数据，原话一字不改，只是拿它去检验两个不同的说法，
    立场就必须相反。如果哪天有人把 stance 挪进 ToolResult，
    这条测试就写不出来 —— 因为工具不可能知道模型在想哪个说法。
    """
    for_redis = Evidence("E1", "query_logs", REDIS_LINE, "C6", Stance.SUPPORTS)
    against_slow_query = Evidence("E2", "query_logs", REDIS_LINE, "C2", Stance.REFUTES)
    assert for_redis.observation == against_slow_query.observation
    assert for_redis.stance is not against_slow_query.stance
    assert for_redis.claim_id != against_slow_query.claim_id


def test_one_observation_tested_by_two_claims_stays_joinable():
    """编号化之后新增的保护。

    说法原文改了（"Redis 不可达" -> "Redis 连不上"），只要 claim_id 不变，
    E5 和 E8 仍然能被一起捞出来。文本相等版本在这里就会静默漏掉一条。
    """
    same_claim = [ev for ev in (
        Evidence("E5", "query_logs", NPE_LINE, "C6", Stance.REFUTES),
        Evidence("E6", "query_logs", REDIS_LINE, "C6", Stance.SUPPORTS),
    ) if ev.claim_id == "C6"]
    assert len(same_claim) == 2


def test_evidence_cannot_carry_claim_text():
    """Evidence 只有 claim_id，没有 claim 这个字段了。

    锁的是"没法绕过 Claim 表直接抄一份原文"。
    一旦允许抄，模型就能在两处写出不一致的说法文本，编号关联形同虚设。
    """
    ev = Evidence("E1", "query_logs", REDIS_LINE, "C6", Stance.SUPPORTS)
    assert not hasattr(ev, "claim")
    with pytest.raises(TypeError):
        Evidence("E1", "query_logs", REDIS_LINE, "C6", Stance.SUPPORTS, claim="多余字段")  # type: ignore[call-arg]


def test_stance_has_no_neutral_option():
    """刻意不提供 NEUTRAL。

    标成"中性"的证据其实没在检验任何说法，它该留在原始日志里，
    不该进证据表 —— 否则报告会塞满一堆"看到了但和结论无关"的条目，
    读的人分不清哪几条是真正的依据。
    """
    assert {s.value for s in Stance} == {"supports", "refutes"}
    with pytest.raises(ValueError):
        Stance("neutral")


def test_missing_stance_cannot_be_constructed():
    """漏写 stance 会直接报错（dataclass 缺必填参数）。

    这条是"失败场景"：最怕的不是标错立场，是压根忘了标 ——
    忘了标的证据会被模型当成支持性证据用进结论。
    """
    with pytest.raises(TypeError):
        Evidence("E1", "query_logs", REDIS_LINE, "C6")  # type: ignore[call-arg]


def test_evidence_is_immutable():
    """报告发布后不能回头改证据，否则"依据"失去意义。"""
    ev = Evidence("E1", "query_logs", REDIS_LINE, "C6", Stance.SUPPORTS)
    with pytest.raises(dataclasses.FrozenInstanceError):
        ev.observation = "改成别的说法"  # type: ignore[misc]
