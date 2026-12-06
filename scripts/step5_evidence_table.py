"""第 3 周第 4 步：证据表按 Claim 编号关联，并补上那句 NPE 的反驳证据。

跑法：  python scripts\\step5_evidence_table.py

两处变化：
  1. Evidence 不再抄写说法原文，只存 claim_id。关联从"文本相等"变成"编号相等"。
  2. 新增 E8 —— 它和 E5 的 observation 一模一样，只是拿去检验了另一个说法。
     这条是上一轮抓出来的漏洞：少了它，「根因是 Redis 不可达」就能躲过反驳检查。
"""

from app.domain.evidence import Claim, Evidence, Stance

CLAIMS = [
    Claim("C1", "order-service 的 5xx 错误率确实在恶化，不是监控抖动"),
    Claim("C2", "根因是数据库慢查询（1.9s）拖垮了请求"),
    Claim("C3", "失败是快速被拒绝，不是排队等到超时"),
    Claim("C4", "10:07 发生过实例重启"),
    Claim("C5", "10:07 的重启伴随着一次应用代码异常"),
    Claim("C6", "根因是 Redis 不可达"),
]

NPE_LINE = "10:07 java.lang.NullPointerException at OrderController.java:88"

rows = [
    # ---- query_metrics(error_rate) 这一次调用，产出一条证据 ----
    Evidence("E1", "query_metrics",
             "error_rate: 10:00=0.004, 10:05=0.006, 10:08=0.091, 10:10=0.124",
             "C1", Stance.SUPPORTS),

    # ==== 同一次调用（p95），两条立场相反的证据 ====
    # 原话一字不改，只是拿它去检验两个不同的说法。
    # 这就是 stance 不能放进 ToolResult 的原因：工具返回那一刻，
    # 模型还没决定要检验哪个说法，立场根本还不存在。
    Evidence("E2", "query_metrics", "p95_latency_ms: 10:00=180, 10:10=210",
             "C2", Stance.REFUTES),
    Evidence("E3", "query_metrics", "p95_latency_ms: 10:00=180, 10:10=210",
             "C3", Stance.SUPPORTS),

    # ---- query_metrics(pod_restart) ----
    Evidence("E4", "query_metrics", "pod_restart: 10:07 记录到 3 次",
             "C4", Stance.SUPPORTS),

    # ==== 一次 query_logs 调用返回 3 条，拆成独立证据；NPE 那句用了两次 ====
    Evidence("E5", "query_logs", NPE_LINE, "C5", Stance.SUPPORTS),
    Evidence("E8", "query_logs", NPE_LINE, "C6", Stance.REFUTES),

    Evidence("E6", "query_logs",
             "10:08 Unable to connect to redis://10.0.0.5:6379: Connection refused",
             "C6", Stance.SUPPORTS),
    Evidence("E7", "query_logs", "10:09 WARN slow query took 1.9s",
             "C2", Stance.SUPPORTS),
]


def main() -> None:
    print(f"{len(CLAIMS)} 个候选说法 -> {len(rows)} 条证据\n")
    for ev in rows:
        mark = "支持" if ev.stance is Stance.SUPPORTS else "反驳"
        print(f"  {ev.evidence_id} [{mark}] {ev.claim_id} ({ev.source})")
        print(f"       观察：{ev.observation}")

    print("\n同一条原始数据，被拿去检验了两个不同说法的：")
    by_obs: dict[str, list[str]] = {}
    for ev in rows:
        by_obs.setdefault(ev.observation, []).append(f"{ev.evidence_id}:{ev.stance.value}")
    for obs, ids in by_obs.items():
        if len(ids) > 1:
            print(f"  {obs}\n    -> {ids}")

    # 按说法归类。打架不是坏事 —— 恰恰是报告最有价值的地方：它必须说明为什么站在某一边。
    # 遍历候选清单而不是证据表，这样"一条证据都没有的说法"也会被点名。
    print("\n各候选说法的证据分布：")
    for claim in CLAIMS:
        hits = [(ev.evidence_id, ev.stance.value)
                for ev in rows if ev.claim_id == claim.claim_id]
        sides = {s for _, s in hits}
        flag = "  <-- 打架，报告必须解释取舍" if len(sides) > 1 else ""
        ids = "、".join(f"{i}({s})" for i, s in hits) or "（一条证据都没有）"
        print(f"  {claim.claim_id} {claim.text}\n    {ids}{flag}")


if __name__ == "__main__":
    main()
