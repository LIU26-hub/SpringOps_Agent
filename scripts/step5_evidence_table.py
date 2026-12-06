"""第 3 周第 2 步：把 step4 真跑那次的工具结果，拆成可引用的证据表。

跑法：  python scripts\\step5_evidence_table.py

这一步不做任何新逻辑，只干一件事：把"模型那份报告"倒推成"它当时依据了哪几条证据"。
写完你会发现两个和直觉不一样的地方，这是本文件真正要教的东西。
"""

from app.domain.evidence import Evidence, Stance

rows = [
    # ---- query_metrics(error_rate) 这一条调用，产出一条证据 ----
    Evidence(
        evidence_id="E1",
        source="query_metrics",
        observation="error_rate: 10:00=0.004, 10:05=0.006, 10:08=0.091, 10:10=0.124",
        claim="order-service 的 5xx 错误率确实在恶化，不是监控抖动",
        stance=Stance.SUPPORTS,
    ),

    # ==== 同一次调用（p95），两条立场相反的证据 ====
    # 原话一字不改，只是拿它去检验两个不同的说法。
    # 这就是 stance 不能放进 ToolResult 的原因：工具返回那一刻，
    # 模型还没决定要检验哪个说法，立场根本还不存在。
    Evidence(
        evidence_id="E2",
        source="query_metrics",
        observation="p95_latency_ms: 10:00=180, 10:10=210",
        claim="根因是数据库慢查询（1.9s）拖垮了请求",
        stance=Stance.REFUTES,
    ),
    Evidence(
        evidence_id="E3",
        source="query_metrics",
        observation="p95_latency_ms: 10:00=180, 10:10=210",
        claim="失败是快速被拒绝，不是排队等到超时",
        stance=Stance.SUPPORTS,
    ),

    # ---- query_metrics(pod_restart) ----
    Evidence(
        evidence_id="E4",
        source="query_metrics",
        observation="pod_restart: 10:07 记录到 3 次",
        claim="10:07 发生过实例重启",
        stance=Stance.SUPPORTS,
    ),

    # ==== 一次 query_logs 调用返回 2 条 ERROR，拆成两条独立证据 ====
    # 证据的颗粒度比"一次调用"更细：调用是取数动作，证据是一个可被引用的事实。
    # 合成一条的话，报告就没法只引用 NPE 而不引用 Redis 那条。
    Evidence(
        evidence_id="E5",
        source="query_logs",
        observation="10:07 java.lang.NullPointerException at OrderController.java:88",
        claim="10:07 的重启伴随着一次应用代码异常",
        stance=Stance.SUPPORTS,
    ),
    Evidence(
        evidence_id="E6",
        source="query_logs",
        observation="10:08 Unable to connect to redis://10.0.0.5:6379: Connection refused",
        claim="根因是 Redis 不可达",
        stance=Stance.SUPPORTS,
    ),
    Evidence(
    evidence_id="E7",
    source="query_logs",
    observation="10:09 WARN slow query took 1.9s",
    claim="根因是数据库慢查询（1.9s）拖垮了请求",   # 和 E2 用同一句，一字别改
    stance=Stance.SUPPORTS,
)
]


def main() -> None:
    print(f"4 次工具调用 -> {len(rows)} 条证据\n")
    for ev in rows:
        mark = "支持" if ev.stance is Stance.SUPPORTS else "反驳"
        print(f"  {ev.evidence_id} [{mark}] ({ev.source})")
        print(f"       观察：{ev.observation}")
        print(f"       检验：{ev.claim}")

    print("\n同一条原始数据，被拿去检验了两个不同说法的：")
    by_obs: dict[str, list[str]] = {}
    for ev in rows:
        by_obs.setdefault(ev.observation, []).append(f"{ev.evidence_id}:{ev.stance.value}")
    for obs, ids in by_obs.items():
        if len(ids) > 1:
            print(f"  {obs}\n    -> {ids}")

    # 按说法归类，看哪个说法同时有支持和反驳它的证据。
    # 打架不是坏事 —— 恰恰是报告最有价值的地方：它必须说明为什么站在某一边。
    print("\n各说法的证据分布：")
    by_claim: dict[str, list[tuple[str, str]]] = {}
    for ev in rows:
        by_claim.setdefault(ev.claim, []).append((ev.evidence_id, ev.stance.value))
    for claim, hits in by_claim.items():
        sides = {s for _, s in hits}
        flag = "  <-- 打架，报告必须解释取舍" if len(sides) > 1 else ""
        ids = "、".join(f"{i}({s})" for i, s in hits)
        print(f"  {claim}\n    {ids}{flag}")


if __name__ == "__main__":
    main()
