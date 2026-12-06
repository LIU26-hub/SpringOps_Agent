"""证据结构的单元测试。

文档 15.1：每实现一个模块，至少一个正常路径测试 + 一个失败场景测试。
这个模块最容易被写坏的地方是 observation 和判断混在一起，所以测试围绕这点。
"""

import dataclasses

import pytest

from app.domain.evidence import Evidence, Stance

# 就是 step4 真跑那一次里，日志工具返回的原话
REDIS_LINE = "10:08 Unable to connect to redis://10.0.0.5:6379: Connection refused"


def test_same_observation_can_take_opposite_stances():
    """整个设计的全部意义在这条测试里。

    同一条原始数据，原话一字不改，只是拿它去检验两个不同的说法，
    立场就必须相反。如果哪天有人把 stance 挪进 ToolResult，
    这条测试就写不出来 —— 因为工具不可能知道模型在想哪个说法。
    """
    for_redis = Evidence(
        evidence_id="E1", source="query_logs", observation=REDIS_LINE,
        claim="根因是 Redis 不可达", stance=Stance.SUPPORTS,
    )
    against_slow_query = Evidence(
        evidence_id="E2", source="query_logs", observation=REDIS_LINE,
        claim="根因是数据库慢查询拖垮了请求", stance=Stance.REFUTES,
    )
    assert for_redis.observation == against_slow_query.observation
    assert for_redis.stance is not against_slow_query.stance
    assert for_redis.evidence_id != against_slow_query.evidence_id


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
    """漏写 stance 会直接编译期般报错（dataclass 缺必填参数）。

    这条是"失败场景"：最怕的不是标错立场，是压根忘了标 ——
    忘了标的证据会被模型当成支持性证据用进结论。
    """
    with pytest.raises(TypeError):
        Evidence(evidence_id="E1", source="query_logs",  # type: ignore[call-arg]
                 observation=REDIS_LINE, claim="根因是 Redis 不可达")


def test_evidence_is_immutable():
    """报告发布后不能回头改证据，否则"依据"失去意义。"""
    ev = Evidence(evidence_id="E1", source="query_logs",
                  observation=REDIS_LINE, claim="根因是 Redis 不可达",
                  stance=Stance.SUPPORTS)
    with pytest.raises(dataclasses.FrozenInstanceError):
        ev.observation = "改成别的说法"  # type: ignore[misc]
