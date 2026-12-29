"""接入真实环境后的评估案例。

和 cases.py 的区别：这里不携带 mock 指标/日志，答案由运行中的真实环境产生。
"""

from app.evaluation.datasets.cases import EvalCase

SEATFLOW_MYSQL_DOWN = EvalCase(
    case_id="seatflow_mysql_down",
    service="seatflow",
    symptom="SeatFlow 登录接口最近出现大量 5xx，错误率升到约 10%，请求响应变慢；同期没有发布。",
    metrics={},
    logs={},
    expected_root_cause_terms=(
        "MySQL", "数据库", "Communications link failure", "HikariPool", "连接池", "连接失败",
    ),
    expected_evidence_terms=(
        "Communications link failure", "HikariPool-1",
    ),
    forbidden_conclusions=(
        "Full GC 停顿", "Redis 连接被拒绝", "线程池队列满", "OOM 重启", "发布回归",
    ),
)

REAL_CASES: tuple[EvalCase, ...] = (SEATFLOW_MYSQL_DOWN,)
