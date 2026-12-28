"""Agent Loop 的离线测试：不调真实模型，不花钱，0.1 秒跑完。

对应文档 15.1「先用 FakeTool / MockLLM 验证控制逻辑，再接真实模型和数据源」。
你在 Java 里往单测里塞假 RestTemplate 是同一件事。

为什么必须这么干：step4 那个真模型脚本永远测不出 max_rounds 有没有生效 ——
模型不一定跑那么多轮，那条分支根本没执行，测试却是绿的。
只有假的客户端能被你逼着跑 100 轮。
"""

import json

import pytest

from app.agent.llm_client import LLMResponse, ToolCall
from app.agent.loop import AgentLoop
from app.domain.enums import ToolStatus
from app.harness.budget import ExecutionBudget
from app.harness.tool_registry import ToolRegistry
from app.tools.base import MockMetricsTool


class GreedyClient:
    """永远要求调用工具，永远不给最终答案。用来逼出 max_rounds 那条分支。"""

    def __init__(self) -> None:
        self.calls = 0

    async def complete(self, messages, tools=None) -> LLMResponse:
        self.calls += 1
        call_id = f"call_{self.calls}"
        arguments = json.dumps({"service": "ghost", "metric": "error_rate"})
        return LLMResponse(
            content="",
            tool_calls=[ToolCall(id=call_id, name="query_metrics", arguments=arguments)],
            finish_reason="tool_calls",
            model="fake",
            usage={"total_tokens": 100},
            # 必须自己拼出原样的 assistant 消息：loop 会把它塞进 messages，
            # 少了 tool_calls 字段，回填的那条 role=tool 就配不上对。
            raw_message={
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": call_id, "type": "function",
                    "function": {"name": "query_metrics", "arguments": arguments},
                }],
            },
        )


class BadToolClient(GreedyClient):
    """只使坏一次：第一轮回一个没注册的工具。"""

    async def complete(self, messages, tools=None) -> LLMResponse:
        resp = await super().complete(messages, tools)
        if self.calls == 1:
            resp.tool_calls = [ToolCall(id="call_evil", name="execute_shell", arguments="{}")]
            # 回填的 assistant 消息必须和 tool_calls 保持一致，否则这个假客户端
            # 自己就先违反了配对规则，测出来的东西不可信。
            resp.raw_message["tool_calls"] = [{
                "id": "call_evil", "type": "function",
                "function": {"name": "execute_shell", "arguments": "{}"},
            }]
        return resp


def make_loop(client, max_rounds: int = 5, **overrides) -> AgentLoop:
    """造一个只放开某一个约束的循环。

    默认把其他预算全部调到几乎不可能触发。这不是啰嗦，是必须的：
    如果 max_total_tokens 保持默认 25000，而你想测"轮数到 5 会不会停"，
    模型每次报 100 token 永远撞不到，但换成真实客户端每轮几千 token，
    先停下来的可能就是 token 那条 —— 你以为测的是轮数，其实测的是别的。
    """
    registry = ToolRegistry()
    registry.register(MockMetricsTool(dataset={}))
    limits = {
        "max_rounds": max_rounds,
        "max_tool_calls": 10000,
        "max_calls_per_tool": 10000,
        "max_total_tokens": 10 ** 9,
    }
    limits.update(overrides)
    return AgentLoop(client=client, registry=registry, budget=ExecutionBudget(**limits))


def test_default_token_budget_is_25000(monkeypatch):
    monkeypatch.delenv("MAX_CONTEXT_TOKENS", raising=False)
    assert ExecutionBudget().max_total_tokens == 25000
    assert ExecutionBudget.from_env().max_total_tokens == 25000


async def test_max_rounds_actually_stops_the_loop():
    """这条测试的存在理由：模型可以无限要工具，上限必须是我们定的。"""
    client = GreedyClient()
    outcome = await make_loop(client, max_rounds=5).investigate("查一下")

    assert "轮数" in outcome.stopped_by
    assert outcome.rounds == 5
    assert client.calls == 5            # 真就调了 5 次模型，没多花一分钱
    assert outcome.answer is None       # 超预算时绝不能伪造一个答案交出去


async def test_tool_call_ids_stay_paired():
    """把你撞过的那个 400 变成一条永久测试。

    规则：每个 assistant.tool_calls 里的 id，都必须有且只有一条对应的 role=tool 消息。
    漏一条、多条、写错一个字符，服务端就会拒绝，任务永久残缺。
    """
    outcome = await make_loop(GreedyClient(), max_rounds=4).investigate("查一下")

    requested = {
        c["id"] for m in outcome.messages if m.get("tool_calls") for c in m["tool_calls"]
    }
    answered = {m["tool_call_id"] for m in outcome.messages if m["role"] == "tool"}
    assert requested == answered
    assert len(answered) == 4


async def test_unknown_metric_is_not_counted_as_an_error():
    """数据集为空 -> 工具回 NO_DATA。NO_DATA 不是失败，不该计入 tool_errors。

    这就是你上次没答上来的那个问题在代码里的样子：
    "查到了，结果是零" 和 "这次查不了" 必须是两个状态，
    否则模型会把一条有效结论当成数据缺失丢掉。
    """
    outcome = await make_loop(GreedyClient(), max_rounds=2).investigate("查一下")

    tool_msgs = [json.loads(m["content"]) for m in outcome.messages if m["role"] == "tool"]
    assert all(t["status"] == ToolStatus.NO_DATA.value for t in tool_msgs)
    assert outcome.tool_errors == 0


async def test_unregistered_tool_is_denied_before_execution():
    """execute_shell 没注册过 -> DENIED，且外部数据源一次都没被访问。

    这条对应文档 9.2：allowlist 排在 execute 之前。
    MockMetricsTool 的 dataset 是空的，若真被执行会返回 NO_DATA 而不是 DENIED ——
    状态码本身就证明了拦截发生在执行之前。
    """
    outcome = await make_loop(BadToolClient(), max_rounds=1).investigate("查一下")

    first = json.loads(outcome.messages[3]["content"])
    assert first["status"] == ToolStatus.DENIED.value
    assert first["error_code"] == "TOOL_NOT_FOUND"
    assert outcome.tool_errors == 1


# ------------------------------------------------ 预算：三条独立的线
async def test_per_tool_limit_denies_call_but_keeps_task_alive():
    """单个工具查太多次：只拒这一次，**不**掐死整个任务。

    这是"花光了"和"走偏了"的区别。走偏了要给模型一个改正的机会 ——
    它看到"你查太多次了，换个思路"之后，很可能换个工具真查出根因。
    """
    outcome = await make_loop(
        GreedyClient(), max_rounds=4, max_calls_per_tool=2
    ).investigate("查一下")

    tool_msgs = [json.loads(m["content"]) for m in outcome.messages if m["role"] == "tool"]
    denied = [t for t in tool_msgs if t.get("error_code") == "BUDGET_EXCEEDED"]
    assert len(denied) == 2                      # 第 3、4 轮被拒
    assert "轮数" in outcome.stopped_by           # 任务是被轮数结束的，不是被预算结束的


async def test_total_tool_calls_exhaustion_stops_everything():
    """调用总数用完 = 钱花光了，整个任务收尾，不再问模型。"""
    client = GreedyClient()
    outcome = await make_loop(client, max_rounds=100, max_tool_calls=2).investigate("查一下")

    assert "工具调用总数" in outcome.stopped_by
    assert client.calls == 3          # 第 3 轮问完发现预算没了，不会再问第 4 次
    assert outcome.answer is None


async def test_token_exhaustion_stops_before_the_next_request():
    """token 超限要在**发请求之前**拦住。事后检查等于钱已经花了。"""
    client = GreedyClient()            # 每次回 100 token
    outcome = await make_loop(client, max_rounds=100, max_total_tokens=250).investigate("查一下")

    assert "token" in outcome.stopped_by
    assert client.calls == 3          # 100→200→300，到 300 时已超，第 4 次没发出去
    assert outcome.total_tokens == 300
