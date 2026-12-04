from datetime import date

import pytest

from finops_agent import synthetic
from finops_agent.agent import AnthropicProvider, AzureOpenAIProvider, FinOpsAgent, ToolCall, Turn
from finops_agent.store import CostStore
from finops_agent.tools import TOOL_SPECS, FinOpsTools, call_tool

END = date(2026, 11, 30)


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    out = tmp_path_factory.mktemp("demo")
    synthetic.write(out, end=END, days=120, seed=42)
    return CostStore(out)


def test_every_spec_maps_to_a_method(store):
    tools = FinOpsTools(store)
    for spec in TOOL_SPECS:
        assert callable(getattr(tools, spec.method))


def test_tools_return_data(store):
    t = FinOpsTools(store)
    assert t.get_data_range()["last_day"] == END.isoformat()
    assert t.total_cost()["total_cost"] > 0
    assert t.cost_by("provider")["rows"][0]["provider"] == "Microsoft"
    assert t.compare_periods("service", days=14)["rows"][0]["service"] == "Azure Kubernetes Service"
    assert any(a["key"] == "aks-platform-prod" for a in t.find_anomalies()["anomalies"])
    assert t.forecast_month_end()["month"] == "2026-11"
    assert t.savings_findings(rule="unattached_disk")["count"] == 3
    info = t.explain_resource("vm-legacy-test01")
    assert info["found"] and info["findings"][0]["rule"] == "stopped_not_deallocated"


def test_bad_input_comes_back_as_error_not_crash(store):
    t = FinOpsTools(store)
    assert "error" in call_tool(t, "cost_by", {"dimension": "ServiceName; DROP TABLE costs"})
    assert "error" in call_tool(t, "nope", {})
    # Unknown arguments are dropped rather than passed through.
    assert "rows" in call_tool(t, "cost_by", {"dimension": "service", "sql": "SELECT 1"})


class ScriptedProvider:
    """Asks for one tool, then answers using the tool result."""

    def __init__(self):
        self.seen_results = []

    def complete(self, system, history, tools):
        assert "read-only" in system and tools
        results = [h for h in history if h["role"] == "tool"]
        if not results:
            return Turn(tool_calls=[ToolCall("c1", "cost_by", {"dimension": "provider"})])
        self.seen_results = results
        top = results[-1]["result"]["rows"][0]
        return Turn(text=f"Top provider is {top['provider']} at ${top['cost']:,.2f}.")


def test_agent_loop_uses_tools(store):
    provider = ScriptedProvider()
    agent = FinOpsAgent(store, provider)
    answer = agent.ask("Which provider costs the most?")
    assert answer.startswith("Top provider is Microsoft")
    assert agent.tool_log == [{"tool": "cost_by", "args": {"dimension": "provider"}}]


def test_agent_stops_at_step_limit(store):
    class Loop:
        def complete(self, system, history, tools):
            return Turn(tool_calls=[ToolCall(str(len(history)), "get_data_range", {})])

    assert "step limit" in FinOpsAgent(store, Loop(), max_steps=3).ask("loop")


def test_message_translation_shapes():
    history = [{"role": "user", "text": "q"},
               {"role": "assistant", "text": "", "tool_calls": [ToolCall("t1", "total_cost", {})]},
               {"role": "tool", "id": "t1", "name": "total_cost", "result": {"total_cost": 1}}]
    a = AnthropicProvider._messages(history)
    assert a[1]["content"][0]["type"] == "tool_use" and a[2]["content"][0]["type"] == "tool_result"
    o = AzureOpenAIProvider._messages("sys", history)
    assert o[0]["role"] == "system" and o[2]["tool_calls"][0]["id"] == "t1" and o[3]["role"] == "tool"


def test_mcp_server_registers_tools(store, tmp_path):
    pytest.importorskip("mcp")
    import asyncio

    from finops_agent.mcp_server import build_server

    synthetic.write(tmp_path, end=END, days=30, seed=3)
    server = build_server(str(tmp_path))
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert names == {s.name for s in TOOL_SPECS}
