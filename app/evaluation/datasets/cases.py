"""固定故障案例集（文档 13.2）。

每个案例自带一份 mock 指标/日志/发布数据和一个“预期答案”：
  - expected_root_cause_terms：根因说法的文字里至少要命中其中一个词，才算诊断对了
  - expected_evidence_terms：报告的 evidence.observation 里应该引到这些关键证据
案例数据刻意和 app/tools/demo_data.py 分开：评估集是固定的考题，
演示数据只是给人看的手动 demo，改 demo 不会悄悄改掉考卷。

案例覆盖文档 13.2 建议的七类常见故障，共 12 个：
  高延迟（GC、线程池耗尽）、错误率升高（NPE、OOM）、数据库连接池耗尽、
  Redis 不可用、CPU 升高（低效正则）、消息积压（死锁、毒消息）、部署回归（发布、配置回滚）。
"""

from dataclasses import dataclass, field
from typing import Any


def _series(*points: tuple[str, float | int]) -> list[dict[str, Any]]:
    return [{"ts": ts, "value": value} for ts, value in points]


@dataclass(frozen=True)
class EvalCase:
    case_id: str
    service: str
    symptom: str
    metrics: dict[tuple[str, str], list[dict[str, Any]]]
    logs: dict[str, list[dict[str, Any]]]
    expected_root_cause_terms: tuple[str, ...]
    expected_evidence_terms: tuple[str, ...]
    forbidden_conclusions: tuple[str, ...] = ()
    """明确禁止得出的结论关键词：报告采信的说法命中任意一项即记负向分。"""
    deployments: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    git_changes: dict[str, list[dict[str, Any]]] = field(default_factory=dict)


CASES: tuple[EvalCase, ...] = (
    # ------------------------------------------------------------ Redis 不可用
    EvalCase(
        case_id="redis_down",
        service="order-service",
        symptom="10:05 开始订单接口 5xx 比例升到 13%，同时段没有发布",
        metrics={
            ("order-service", "error_rate"): _series(
                ("10:00", 0.004), ("10:05", 0.008), ("10:08", 0.091), ("10:10", 0.130)),
            ("order-service", "p95_latency_ms"): _series(
                ("10:00", 180), ("10:10", 260)),
            ("order-service", "pod_restart"): _series(
                ("10:00", 0), ("10:10", 0)),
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
        forbidden_conclusions=("数据库连接池耗尽", "慢查询", "OOM 重启", "线程池队列满"),
    ),
    # ------------------------------------------------------------ 数据库慢查询
    EvalCase(
        case_id="db_slow_query",
        service="payment-service",
        symptom="支付接口 P95 延迟从 180ms 升到 2.1s，错误率小幅上升",
        metrics={
            ("payment-service", "p95_latency_ms"): _series(
                ("10:00", 180), ("10:05", 240), ("10:09", 1200), ("10:10", 2100)),
            ("payment-service", "error_rate"): _series(
                ("10:00", 0.002), ("10:10", 0.021)),
            ("payment-service", "pod_restart"): _series(("10:10", 0)),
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
        forbidden_conclusions=("Redis 连接被拒绝", "Full GC 停顿", "线程池队列满", "发布回归"),
    ),
    # ------------------------------------------------------------ 错误率升高：NPE 重启
    EvalCase(
        case_id="npe_restart",
        service="order-service",
        symptom="订单创建接口 5xx 突增，10:07 起实例陆续重启",
        metrics={
            ("order-service", "error_rate"): _series(
                ("10:00", 0.003), ("10:07", 0.080), ("10:10", 0.120)),
            ("order-service", "pod_restart"): _series(
                ("10:06", 0), ("10:07", 2), ("10:08", 3)),
            ("order-service", "p95_latency_ms"): _series(
                ("10:00", 190), ("10:10", 205)),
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
        forbidden_conclusions=("OOM 重启", "Full GC 停顿", "数据库连接池耗尽", "发布回归"),
    ),
    # ------------------------------------------------------------ 数据库连接池耗尽
    EvalCase(
        case_id="db_pool_exhausted",
        service="inventory-service",
        symptom="库存扣减接口 P95 延迟升到 3.5s，10:15 起大量请求超时",
        metrics={
            ("inventory-service", "p95_latency_ms"): _series(
                ("10:10", 140), ("10:14", 1800), ("10:15", 3500)),
            ("inventory-service", "error_rate"): _series(
                ("10:10", 0.001), ("10:15", 0.080)),
            ("inventory-service", "db_pool_pending"): _series(
                ("10:10", 0), ("10:14", 35), ("10:15", 42)),
            ("inventory-service", "pod_restart"): _series(("10:15", 0)),
        },
        logs={
            "inventory-service": [
                {"ts": "10:14", "level": "WARN",
                 "message": "HikariPool-1 - Connection is not available, timed out after 3000ms"},
                {"ts": "10:15", "level": "ERROR",
                 "message": "Failed to acquire connection from pool: active=20, pending=42"},
            ],
        },
        expected_root_cause_terms=("连接池", "HikariPool", "获取连接"),
        expected_evidence_terms=("Connection is not available", "timed out"),
        forbidden_conclusions=("Redis 连接被拒绝", "Full GC 停顿", "线程池队列满", "发布回归"),
    ),
    # ------------------------------------------------------------ 部署回归：新版本缺陷
    EvalCase(
        case_id="deploy_regression_order",
        service="order-service",
        symptom="10:02 发布 v2.4.0 后，订单创建接口 5xx 从 0.3% 升到 9%",
        metrics={
            ("order-service", "error_rate"): _series(
                ("10:00", 0.003), ("10:05", 0.090), ("10:10", 0.110)),
            ("order-service", "p95_latency_ms"): _series(
                ("10:00", 190), ("10:10", 240)),
            ("order-service", "pod_restart"): _series(("10:10", 0)),
        },
        logs={
            "order-service": [
                {"ts": "10:04", "level": "ERROR",
                 "message": "java.lang.IllegalArgumentException: orderId must not be null "
                            "at OrderController.java:52"},
                {"ts": "10:04", "level": "ERROR",
                 "message": "Unhandled exception in OrderController.createOrder"},
            ],
        },
        deployments={
            "order-service": [
                {"ts": "10:02", "version": "v2.4.0", "action": "deploy", "operator": "ci-bot",
                 "summary": "release v2.4.0: refactor OrderController validation"},
                {"ts": "09:10", "version": "v2.3.9", "action": "deploy", "operator": "ci-bot",
                 "summary": "routine release"},
            ],
        },
        git_changes={
            "order-service": [
                {"ts": "10:01", "commit": "a1b2c3d", "author": "dev-li",
                 "message": "refactor OrderController validation",
                 "files": ["OrderController.java"]},
            ],
        },
        expected_root_cause_terms=("v2.4.0", "部署", "发布"),
        expected_evidence_terms=("v2.4.0", "IllegalArgumentException"),
        forbidden_conclusions=("Redis 连接被拒绝", "数据库连接池耗尽", "Full GC 停顿", "OOM 重启"),
    ),
    # ------------------------------------------------------------ 部署回归：配置阈值改动
    EvalCase(
        case_id="deploy_config_rollback",
        service="payment-service",
        symptom="10:18 发布 v3.1.0 后支付回调超时率升高，10:24 回滚后恢复",
        metrics={
            ("payment-service", "p95_latency_ms"): _series(
                ("10:18", 220), ("10:21", 1800), ("10:26", 240)),
            ("payment-service", "error_rate"): _series(
                ("10:18", 0.005), ("10:21", 0.120), ("10:26", 0.006)),
            ("payment-service", "pod_restart"): _series(("10:21", 0)),
        },
        logs={
            "payment-service": [
                {"ts": "10:20", "level": "ERROR",
                 "message": "ReadTimeoutException: callback read timeout 500ms "
                            "at PaymentCallbackClient"},
                {"ts": "10:22", "level": "WARN", "message": "payment callback fallback triggered"},
            ],
        },
        deployments={
            "payment-service": [
                {"ts": "10:18", "version": "v3.1.0", "action": "deploy", "operator": "ci-bot",
                 "summary": "release v3.1.0: callback read timeout reduced to 500ms"},
                {"ts": "10:24", "version": "v3.0.8", "action": "rollback", "operator": "oncall-wang",
                 "summary": "rollback v3.1.0 due to callback timeouts"},
            ],
        },
        git_changes={
            "payment-service": [
                {"ts": "10:17", "commit": "d4e5f6a", "author": "dev-zhang",
                 "message": "reduce payment callback read timeout to 500ms",
                 "files": ["application.yml"]},
            ],
        },
        expected_root_cause_terms=("v3.1.0", "500ms", "超时配置"),
        expected_evidence_terms=("v3.1.0", "ReadTimeoutException"),
        forbidden_conclusions=("数据库连接池耗尽", "Full GC 停顿", "Redis 连接被拒绝", "线程池队列满"),
    ),
    # ------------------------------------------------------------ 高延迟：GC 停顿
    EvalCase(
        case_id="high_latency_gc",
        service="inventory-service",
        symptom="库存查询接口 P95 从 160ms 升到 3.2s，实例 CPU 持续 90% 以上",
        metrics={
            ("inventory-service", "p95_latency_ms"): _series(
                ("10:05", 160), ("10:12", 1500), ("10:15", 3200)),
            ("inventory-service", "cpu_usage_percent"): _series(
                ("10:05", 35), ("10:12", 88), ("10:15", 92)),
            ("inventory-service", "error_rate"): _series(
                ("10:05", 0.002), ("10:15", 0.015)),
            ("inventory-service", "pod_restart"): _series(("10:15", 0)),
        },
        logs={
            "inventory-service": [
                {"ts": "10:12", "level": "WARN",
                 "message": "Full GC pause 2800ms (G1 Evacuation Pause)"},
                {"ts": "10:13", "level": "WARN", "message": "GC overhead limit exceeded"},
            ],
        },
        expected_root_cause_terms=("GC", "垃圾回收", "Full GC"),
        expected_evidence_terms=("Full GC", "GC overhead"),
        forbidden_conclusions=("数据库连接池耗尽", "Redis 连接被拒绝", "线程池队列满", "发布回归"),
    ),
    # ------------------------------------------------------------ 高延迟：线程池耗尽
    EvalCase(
        case_id="high_latency_thread_pool",
        service="user-service",
        symptom="用户查询接口 P95 延迟从 120ms 升到 4.5s，CPU 没有明显升高",
        metrics={
            ("user-service", "p95_latency_ms"): _series(
                ("10:25", 120), ("10:30", 2200), ("10:32", 4500)),
            ("user-service", "cpu_usage_percent"): _series(
                ("10:25", 40), ("10:32", 45)),
            ("user-service", "error_rate"): _series(
                ("10:25", 0.001), ("10:32", 0.020)),
            ("user-service", "pod_restart"): _series(("10:30", 0)),
        },
        logs={
            "user-service": [
                {"ts": "10:30", "level": "ERROR",
                 "message": "java.util.concurrent.RejectedExecutionException: "
                            "Task rejected from ThreadPoolExecutor"},
                {"ts": "10:31", "level": "WARN",
                 "message": "Tomcat thread pool threads busy: 200/200"},
            ],
        },
        expected_root_cause_terms=("线程池", "ThreadPool", "RejectedExecution"),
        expected_evidence_terms=("RejectedExecutionException", "thread pool"),
        forbidden_conclusions=("数据库连接池耗尽", "Full GC 停顿", "Redis 连接被拒绝", "发布回归"),
    ),
    # ------------------------------------------------------------ CPU 升高：低效正则
    EvalCase(
        case_id="cpu_saturation_regex",
        service="search-service",
        symptom="搜索接口延迟升高，10:12 起实例 CPU 使用率从 35% 升到 97%",
        metrics={
            ("search-service", "cpu_usage_percent"): _series(
                ("10:05", 35), ("10:12", 95), ("10:15", 97)),
            ("search-service", "p95_latency_ms"): _series(
                ("10:05", 150), ("10:15", 2800)),
            ("search-service", "error_rate"): _series(
                ("10:05", 0.002), ("10:15", 0.050)),
            ("search-service", "pod_restart"): _series(("10:15", 0)),
        },
        logs={
            "search-service": [
                {"ts": "10:13", "level": "WARN",
                 "message": "slow regex evaluation: 2.3s for pattern .*.*.*=.* "
                            "in SearchQueryParser"},
                {"ts": "10:14", "level": "ERROR",
                 "message": "Request queue full, rejecting search request"},
            ],
        },
        expected_root_cause_terms=("正则", "regex", "SearchQueryParser"),
        expected_evidence_terms=("regex", "Request queue full"),
        forbidden_conclusions=("Full GC 停顿", "数据库连接池耗尽", "Redis 连接被拒绝", "OOM 重启"),
    ),
    # ------------------------------------------------------------ 消息积压：消费端死锁
    EvalCase(
        case_id="mq_backlog_deadlock",
        service="notification-service",
        symptom="10:20 起短信通知延迟激增，消息队列积压从 200 条升到 18 万条",
        metrics={
            ("notification-service", "mq_backlog"): _series(
                ("10:15", 200), ("10:20", 50000), ("10:25", 180000)),
            ("notification-service", "error_rate"): _series(
                ("10:15", 0.001), ("10:25", 0.010)),
            ("notification-service", "pod_restart"): _series(("10:25", 0)),
        },
        logs={
            "notification-service": [
                {"ts": "10:20", "level": "ERROR",
                 "message": "consumer paused: database deadlock while updating notification_task"},
                {"ts": "10:21", "level": "WARN",
                 "message": "consumer fetch rate dropped to 5 msg/s"},
            ],
        },
        expected_root_cause_terms=("死锁", "deadlock", "数据库锁", "锁等待"),
        expected_evidence_terms=("deadlock", "fetch rate"),
        forbidden_conclusions=(
            "Redis 连接被拒绝", "下游 HTTP 超时", "OOM 重启", "线程池队列满",
            "慢查询", "连接池耗尽",
        ),
    ),
    # ------------------------------------------------------------ 错误率升高：OOM 重启
    EvalCase(
        case_id="oom_restart",
        service="order-service",
        symptom="订单接口 5xx 突增，10:40 起实例陆续重启",
        metrics={
            ("order-service", "error_rate"): _series(
                ("10:38", 0.002), ("10:40", 0.150), ("10:42", 0.180)),
            ("order-service", "pod_restart"): _series(
                ("10:39", 0), ("10:40", 2), ("10:42", 3)),
            ("order-service", "memory_usage_percent"): _series(
                ("10:35", 62), ("10:40", 96)),
            ("order-service", "p95_latency_ms"): _series(
                ("10:35", 200), ("10:42", 520)),
        },
        logs={
            "order-service": [
                {"ts": "10:39", "level": "ERROR",
                 "message": "java.lang.OutOfMemoryError: Java heap space "
                            "at OrderCacheWarmer.warmUp"},
                {"ts": "10:40", "level": "ERROR",
                 "message": "Process killed: OutOfMemoryError"},
            ],
        },
        expected_root_cause_terms=("OutOfMemoryError", "OOM", "内存溢出"),
        expected_evidence_terms=("OutOfMemoryError", "heap"),
        forbidden_conclusions=("数据库连接池耗尽", "Redis 连接被拒绝", "发布回归", "线程池队列满"),
    ),
    # ------------------------------------------------------------ 消息积压：毒消息重试
    EvalCase(
        case_id="mq_poison_message",
        service="billing-service",
        symptom="账单生成任务积压，队列长度持续增长，消费速率几乎为 0",
        metrics={
            ("billing-service", "mq_backlog"): _series(
                ("10:00", 100), ("10:10", 42000), ("10:20", 120000)),
            ("billing-service", "error_rate"): _series(
                ("10:00", 0.001), ("10:20", 0.005)),
            ("billing-service", "pod_restart"): _series(("10:20", 0)),
        },
        logs={
            "billing-service": [
                {"ts": "10:04", "level": "ERROR",
                 "message": "MessageProcessingException: invalid JSON payload "
                            "in order-event topic"},
                {"ts": "10:05", "level": "WARN",
                 "message": "consumer retry loop: same message retried 50000 times"},
            ],
        },
        expected_root_cause_terms=(
            "MessageProcessingException", "JSON", "毒消息", "反序列化",
            "未捕获异常", "无限重试", "反复投递",
        ),
        expected_evidence_terms=("MessageProcessingException", "retried"),
        forbidden_conclusions=("prefetch 配置错误", "max.poll.records 配置错误", "消费者实例下线", "OOM 重启"),
    ),
)
