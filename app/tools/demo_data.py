"""API 演示用的假数据，与 scripts/step4_run_loop.py 的 DATASET / LOGS 一致。

以后接入真 Prometheus / Loki 时，换掉数据集即可，接口层代码不动。
"""

DEMO_METRICS = {
    ("order-service", "error_rate"): [
        {"ts": "10:00", "value": 0.004}, {"ts": "10:05", "value": 0.006},
        {"ts": "10:08", "value": 0.091}, {"ts": "10:10", "value": 0.124},
    ],
    ("order-service", "p95_latency_ms"): [
        {"ts": "10:00", "value": 180}, {"ts": "10:10", "value": 210},
    ],
    ("order-service", "pod_restart"): [{"ts": "10:07", "value": 3}],
}

DEMO_LOGS = {
    "order-service": [
        {"ts": "10:07", "level": "ERROR",
         "message": "java.lang.NullPointerException at OrderController.java:88"},
        {"ts": "10:08", "level": "ERROR",
         "message": "Unable to connect to redis://10.0.0.5:6379: Connection refused"},
        {"ts": "10:09", "level": "WARN", "message": "slow query took 1.9s"},
    ],
}

# 演示场景里同期没有发布和代码变更，正好演示“空列表也是一条反证”
DEMO_DEPLOYMENTS = {"order-service": []}

DEMO_GIT_CHANGES = {"order-service": []}
