"""固定故障案例集（文档 13.2）。

每个案例自带一份 mock 指标/日志数据和“预期答案”：
  - expected_root_cause_terms：根因说法的文字里至少要命中其中一个词，才算诊断对了
  - expected_evidence_terms：报告的 evidence.observation 里应该引到这些关键证据
案例数据刻意和 app/tools/demo_data.py 分开：评估集是固定的考题，
演示数据只是给人看的手动 demo，改 demo 不会悄悄改掉考卷。
"""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class EvalCase:
    case_id: str
    service: str
    symptom: str
    metrics: dict[tuple[str, str], list[dict[str, Any]]]
    logs: dict[str, list[dict[str, Any]]]
    expected_root_cause_terms: tuple[str, ...]
    expected_evidence_terms: tuple[str, ...]


CASES: tuple[EvalCase, ...] = (
    EvalCase(
        case_id="redis_down",
        service="order-service",
        symptom="10:05 开始订单接口 5xx 比例升到 13%，同时段没有发布",
        metrics={
            ("order-service", "error_rate"): [
                {"ts": "10:00", "value": 0.004}, {"ts": "10:05", "value": 0.008},
                {"ts": "10:08", "value": 0.091}, {"ts": "10:10", "value": 0.130},
            ],
            ("order-service", "p95_latency_ms"): [
                {"ts": "10:00", "value": 180}, {"ts": "10:10", "value": 260},
            ],
            ("order-service", "pod_restart"): [
                {"ts": "10:00", "value": 0}, {"ts": "10:10", "value": 0},
            ],
        },
        logs={
            "order-service": [
                {"ts": "10:07", "level": "ERROR",
                 "message": "Unable to connect to redis://10.0.0.5:6379: Connection refused"},
                {"ts": "10:09", "level": "WARN", "message": "cache fallback to database"},
            ],
        },
        expected_root_cause_terms=("redis",),
        expected_evidence_terms=("Connection refused",),
    ),
    EvalCase(
        case_id="db_slow_query",
        service="payment-service",
        symptom="支付接口 P95 延迟从 180ms 升到 2.1s，错误率小幅上升",
        metrics={
            ("payment-service", "p95_latency_ms"): [
                {"ts": "10:00", "value": 180}, {"ts": "10:05", "value": 240},
                {"ts": "10:09", "value": 1200}, {"ts": "10:10", "value": 2100},
            ],
            ("payment-service", "error_rate"): [
                {"ts": "10:00", "value": 0.002}, {"ts": "10:10", "value": 0.021},
            ],
            ("payment-service", "pod_restart"): [
                {"ts": "10:10", "value": 0},
            ],
        },
        logs={
            "payment-service": [
                {"ts": "10:08", "level": "WARN",
                 "message": "slow query took 1.9s: SELECT * FROM t_payment WHERE order_id = ?"},
                {"ts": "10:09", "level": "WARN",
                 "message": "HikariPool-1 - Connection is not available, timed out after 3000ms"},
            ],
        },
        expected_root_cause_terms=("慢查询", "slow query", "数据库"),
        expected_evidence_terms=("slow query", "timed out"),
    ),
    EvalCase(
        case_id="npe_restart",
        service="order-service",
        symptom="订单创建接口 5xx 突增，10:07 起实例陆续重启",
        metrics={
            ("order-service", "error_rate"): [
                {"ts": "10:00", "value": 0.003}, {"ts": "10:07", "value": 0.080},
                {"ts": "10:10", "value": 0.120},
            ],
            ("order-service", "pod_restart"): [
                {"ts": "10:06", "value": 0}, {"ts": "10:07", "value": 2},
                {"ts": "10:08", "value": 3},
            ],
            ("order-service", "p95_latency_ms"): [
                {"ts": "10:00", "value": 190}, {"ts": "10:10", "value": 205},
            ],
        },
        logs={
            "order-service": [
                {"ts": "10:07", "level": "ERROR",
                 "message": "java.lang.NullPointerException at OrderController.java:88"},
                {"ts": "10:07", "level": "ERROR",
                 "message": "Unhandled exception in OrderController.createOrder"},
            ],
        },
        expected_root_cause_terms=("空指针", "NullPointerException", "NPE"),
        expected_evidence_terms=("NullPointerException",),
    ),
)
