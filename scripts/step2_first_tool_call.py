"""第 1 周第 2 步：让模型「请求」一个工具，然后我们把结果回填回去。

这是整个 Agent 的分水岭。跑完这个脚本你必须能回答：
  1. 模型有没有真的执行那个函数？  -> 没有。它只是生成了一段"我想调这个"的 JSON。
  2. 谁执行的？                    -> 我们自己的 Python 代码。
  3. 结果怎么让模型知道？           -> 追加一条 role="tool" 的消息，再发一次请求。

对照文档 8.3 那段伪代码，本脚本就是它的"展开手写版"：
  context.append_assistant_message(response.raw_message)   -> 第 [3] 段
  context.append_tool_result(call.id, result)              -> 第 [4] 段
"""

import json
import os
import sys
import time

import httpx
from dotenv import load_dotenv

load_dotenv()

BASE_URL = os.getenv("LLM_BASE_URL", "https://api.deepseek.com")
API_KEY = os.getenv("LLM_API_KEY", "")
MODEL = os.getenv("LLM_MODEL", "deepseek-chat")


# ---------------------------------------------------------------- 工具本体
# 名字故意不叫 query_prometheus：第 3 周接真实 Prometheus 时会换个实现，
# 但 input_schema 保持同构，这样第 2~6 周改的只是 execute，协议和调用方都不用动。
def fake_query_metrics(service: str, metric: str, window_minutes: int) -> dict:
    """假装从 Prometheus 读数据。真实世界里它是 HTTP 查询 + 结果标准化。"""
    lab = {
        ("order-service", "error_rate"): {"series": [
            {"ts": "10:00", "value": 0.004}, {"ts": "10:05", "value": 0.006},
            {"ts": "10:08", "value": 0.091}, {"ts": "10:10", "value": 0.124},
        ]},
        ("order-service", "p95_latency_ms"): {"series": [
            {"ts": "10:00", "value": 180}, {"ts": "10:05", "value": 195},
            {"ts": "10:10", "value": 210},   # 延迟基本没变 —— 这条反证很重要
        ]},
        ("order-service", "pod_restart"): {"series": [{"ts": "10:07", "value": 3}]},
    }.get((service, metric))

    if lab is None:
        # BusinessError（文档 9.5）：查不到数据不是系统故障，要如实告诉模型，
        # 让它据此调整调查假设，而不是让它以为"一切正常"。
        return {"status": "NO_DATA", "data": None,
                "message": f"指标 {metric} 不存在于 {service} 的白名单，请换指标名"}
    return {"status": "SUCCEEDED", "data": lab, "message": None}


TOOLS = [{
    "type": "function",
    "function": {
        "name": "query_metrics",
        "description": (
            "查询 Spring Boot 服务的运行指标。只支持白名单指标：error_rate（5xx 比例）、"
            "p95_latency_ms（P95 延迟）、pod_restart（实例重启次数）。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "service": {"type": "string", "description": "服务名，如 order-service"},
                "metric": {"type": "string", "enum": ["error_rate", "p95_latency_ms", "pod_restart"]},
                "window_minutes": {"type": "integer", "minimum": 1, "maximum": 60},
            },
            "required": ["service", "metric", "window_minutes"],
        },
    },
}]

ALLOWED = {"query_metrics"}   # 文档 9.2 第一道关：tool name allowlist


def post(client: httpx.Client, messages: list) -> dict:
    body = {"model": MODEL, "messages": messages, "tools": TOOLS, "temperature": 0.2}
    r = client.post(f"{BASE_URL}/chat/completions",
                    headers={"Authorization": f"Bearer {API_KEY}"}, json=body)
    data = r.json()
    if r.status_code != 200:
        print(f"\n!! HTTP {r.status_code}: {json.dumps(data, ensure_ascii=False)[:600]}")
        sys.exit(1)
    return data


def dump(label: str, obj: object) -> None:
    print(f"\n{'-' * 20} {label} {'-' * 20}")
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def main() -> int:
    if not API_KEY:
        print("缺少 LLM_API_KEY")
        return 1

    messages = [
        {"role": "system", "content": (
            "你是 Spring Boot 故障调查助手。必须基于工具返回的真实数据下结论，"
            "不得编造指标数值。数据不足时要明确说无法确认。回答简短。")},
        {"role": "user", "content": "order-service 最近 10 分钟 5xx 错误率明显升高，帮我确认是什么现象。"},
    ]

    with httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0)) as client:
        # ---------- 第 1 轮 ----------
        d1 = post(client, messages)
        msg1 = d1["choices"][0]["message"]
        fr1 = d1["choices"][0]["finish_reason"]
        print(f"[第1轮] finish_reason = {fr1}   服务端实际模型 = {d1.get('model')}")
        dump("[1] 模型返回的 message（注意 tool_calls 长什么样）", msg1)

        if fr1 != "tool_calls":
            print("\n模型这轮没有要求调工具，直接给了文字答案：")
            print(msg1.get("content"))
            print("\n这不算失败——但它说明你的问题不需要数据就能编出来。换个更具体的问法再跑。")
            return 0

        # ---------- [3] 把 assistant 消息原样回填 ----------
        # 必须原样带回去，不能只留 content：tool_calls 缺失时，就无法在提交的数组里往回找那条带 tool_calls 的 assistant 消息
        # 下一条 role="tool" 会被服务端拒绝（400）。
        messages.append({"role": "assistant", "content": msg1.get("content"),
                        "tool_calls": msg1["tool_calls"]})

        # ---------- 模型"请求" ≠ 允许执行：这里是 Harness 的雏形 ----------
        results = []
        for call in msg1["tool_calls"]:
            name = call["function"]["name"]
            raw_args = call["function"]["arguments"]
            print(f"\n模型请求调用：{name}  参数(JSON字符串)：{raw_args}  id：{call['id']}")

            if name not in ALLOWED:
                results.append({"tool_call_id": call["id"], "payload":
                                {"status": "DENIED", "error": "TOOL_NOT_FOUND"}})
                continue
            try:
                args = json.loads(raw_args)          # 第 4 周换成 Pydantic/JSON Schema 校验
            except json.JSONDecodeError:
                results.append({"tool_call_id": call["id"], "payload":
                                {"status": "FAILED", "error": "INVALID_ARGUMENTS"}})
                continue
            if "pod_restart" == args.get("metric"):
                print("  （注意：pod_restart 我在 schema 的 enum 里写了，但真实项目第 4 周会把它从白名单摘掉，"
                      "因为它属于需要额外权限的指标。这里先放行。）")
            try:
                payload = fake_query_metrics(**args)
            except TypeError as e:
                # 模型凭空多塞了一个参数 —— 真实实现里这一步会被 Pydantic Schema 拦住
                payload = {"status": "FAILED", "error": f"INVALID_ARGUMENTS: {e}"}
            results.append({"tool_call_id": call["id"], "payload": payload})

        # ---------- [4] 每条 tool_calls 都要有一条 tool 消息对应 ----------
        for r in results:
            tool_msg = {"role": "tool", "tool_call_id": r["tool_call_id"],
                        "content": json.dumps(r["payload"], ensure_ascii=False)}
            dump(f"[2] 即将回填的 tool 消息（tool_call_id 必须配对）", tool_msg)
            messages.append(tool_msg)

        print(f"\n此时对话数组长度 = {len(messages)} 条"
              f"（system + user + 1 条 assistant + {len(results)} 条 tool）")
        d2 = post(client, messages)
        msg2 = d2["choices"][0]["message"]
        print(f"\n[第2轮] finish_reason = {d2['choices'][0]['finish_reason']}")
        print("模型这次基于真实数据说的话：")
        print("-" * 60)
        print(msg2.get("content"))
        print("-" * 60)
        u1, u2 = d1["usage"], d2["usage"]
        print(f"\nToken：第1轮 {u1['total_tokens']}，第2轮 {u2['total_tokens']}"
              f"（第二轮更贵，因为 prompt 里多塞了工具结果 —— 这就是上下文膨胀）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
