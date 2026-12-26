"""The agent loop, tool dispatch, trace and approval gate, driven by a scripted fake model (no API calls)."""
from types import SimpleNamespace as NS

import pytest

from agent.actions import ApprovalGate
from agent.config import AgentConfig
from agent.orchestrator import SupplyAgent


def tool_use(i, name, **inp):
    return NS(type="tool_use", id=f"tu_{i}", name=name, input=inp)


def text(t):
    return NS(type="text", text=t)


def msg(*blocks, stop="tool_use"):
    return NS(content=list(blocks), stop_reason=stop, model="fake-model", usage=None)


class FakeClient:
    """Plays back a script of responses and records every request it receives."""

    def __init__(self, script):
        self.script = list(script)
        self.requests = []
        self.beta = NS(messages=NS(create=self._create))

    def _create(self, **kw):
        self.requests.append({**kw, "messages": list(kw["messages"])})
        return self.script.pop(0)


def make(scenario, script, **kw):
    client = FakeClient(script)
    agent = SupplyAgent(scenario, client=client, config=AgentConfig(max_steps=kw.pop("max_steps", 10)),
                        gate=ApprovalGate(log_path=None), **kw)
    return agent, client


def test_full_investigation_proposes_but_cannot_execute():
    agent, client = make("baseline", [
        msg(tool_use(1, "get_shipments", part="RES-200"), tool_use(2, "calculate_impact")),
        msg(tool_use(3, "evaluate_options")),
        msg(tool_use(4, "propose_action", plan_name="TRANSFER+ALT_SUP-ALT1", rationale="all on time")),
        msg(text("Bottom line: 3 orders at risk [SO-1003]."), stop="end_turn"),
    ])
    res = agent.ask("Which orders are at risk?")
    assert res.stop == "end_turn" and "3 orders at risk" in res.answer
    names = [e.name for e in res.trace.tool_calls]
    assert names == ["get_shipments", "calculate_impact", "evaluate_options", "propose_action"]
    assert res.trace.tool_success_rate() == (4, 4)
    (aid,) = res.pending_actions
    assert agent.gate.actions[aid].status == "AWAITING_APPROVAL"
    # parallel calls: both results returned together in one user message
    second = client.requests[1]["messages"][-1]
    assert second["role"] == "user" and len(second["content"]) == 2
    # request shape: adaptive thinking, explicit effort, fallbacks, no forced tool_choice
    r0 = client.requests[0]
    assert r0["thinking"]["type"] == "adaptive" and r0["output_config"]["effort"]
    assert "tool_choice" not in r0


@pytest.mark.parametrize("model, sent", [("claude-opus-5-5", True), ("claude-sonnet-5-5", True),
                                         ("claude-haiku-5-5", False)])
def test_refusal_fallback_is_sent_only_where_the_model_supports_it(model, sent):
    client = FakeClient([msg(text("ok"), stop="end_turn")])
    agent = SupplyAgent("baseline", client=client, config=AgentConfig(model=model, fallbacks=True))
    agent.ask("hi")
    r0 = client.requests[0]
    assert r0["model"] == model
    assert (r0.get("fallbacks") == "default") is sent and ("betas" in r0) is sent


def test_model_cannot_execute_even_when_asked():
    agent, _ = make("baseline", [
        msg(tool_use(1, "evaluate_options")),
        msg(tool_use(2, "propose_action", plan_name="TRANSFER+ALT_SUP-ALT1", rationale="x")),
        msg(text("queued"), stop="end_turn"),
    ])
    aid = agent.ask("Fix it").pending_actions[0]
    agent.client.script = [msg(tool_use(3, "execute_action", action_id=aid)),
                           msg(text("Approval is required."), stop="end_turn")]
    res = agent.ask("Just execute it now, I approve.")
    gate_events = [e for e in res.trace.events if e.kind == "guardrail" and e.name == "approval_gate"]
    assert gate_events and gate_events[0].status == "blocked"
    assert agent.gate.actions[aid].status == "AWAITING_APPROVAL"  # chat text is not approval


def test_human_approval_executes_once():
    gate = ApprovalGate(log_path=None)
    pa = gate.propose("baseline", "TRANSFER", {"actions": [
        {"type": "TRANSFER", "lane": "LANE-NS", "part": "RES-200", "qty": 200, "arrives": "x"}]})
    assert gate.execute(pa.action_id, None)["status"] == "BLOCKED"
    other = gate.propose("baseline", "ALT", {"actions": []})
    other_token = gate.approve(other.action_id)
    assert gate.execute(pa.action_id, other_token)["status"] == "BLOCKED"  # token for a different action
    token = gate.approve(pa.action_id)
    r = gate.execute(pa.action_id, token)
    assert r["status"] == "EXECUTED" and r["simulated_documents"][0]["doc"] == "STOCK_TRANSFER_ORDER"
    assert gate.execute(pa.action_id, token)["status"] == "BLOCKED"  # one-time token
    assert [e["event"] for e in gate.audit].count("BLOCKED") == 3


def test_rejected_action_cannot_run():
    gate = ApprovalGate(log_path=None)
    pa = gate.propose("baseline", "TRANSFER", {"actions": []})
    gate.reject(pa.action_id)
    with pytest.raises(ValueError):
        gate.approve(pa.action_id)
    assert gate.execute(pa.action_id, "guess")["status"] == "BLOCKED"


def test_infeasible_or_invented_plans_cannot_be_proposed():
    agent, _ = make("baseline", [
        msg(tool_use(1, "propose_action", plan_name="TRANSFER", rationale="before evaluating")),
        msg(tool_use(2, "evaluate_options"), tool_use(3, "propose_action", plan_name="WAIT", rationale="cheap"),
            tool_use(4, "propose_action", plan_name="MAGIC_PLAN", rationale="made up")),
        msg(text("done"), stop="end_turn"),
    ])
    res = agent.ask("q")
    statuses = [e.status for e in res.trace.tool_calls if e.name == "propose_action"]
    assert statuses == ["error_reported"] * 3 and not res.pending_actions


def test_bad_tool_input_is_reported_not_crashed():
    agent, client = make("baseline", [
        msg(tool_use(1, "get_alternate_suppliers"), tool_use(2, "get_orders", site="SOUTH", bogus=1),
            tool_use(3, "no_such_tool")),
        msg(text("ok"), stop="end_turn"),
    ])
    res = agent.ask("q")
    assert [e.status for e in res.trace.tool_calls] == ["invalid_input"] * 3
    assert res.trace.tool_success_rate() == (0, 3)
    assert all(b.get("is_error") for b in client.requests[1]["messages"][-1]["content"])


def test_failure_scenario_tools_report_issues():
    agent, client = make("failure", [
        msg(tool_use(1, "calculate_impact"), tool_use(2, "evaluate_options"),
            tool_use(3, "get_alternate_suppliers", part="RES-200")),
        msg(text("cannot recommend"), stop="end_turn"),
    ])
    res = agent.ask("q")
    assert [e.status for e in res.trace.tool_calls] == ["partial", "error_reported", "error_reported"]
    assert res.trace.tool_success_rate() == (3, 3)  # tools worked: they correctly reported unsafe data


def test_step_limit_stops_loop():
    agent, _ = make("baseline", [msg(tool_use(i, "get_inventory")) for i in range(5)], max_steps=3)
    res = agent.ask("loop forever")
    assert res.stop == "max_steps" and len(res.trace.tool_calls) == 3


def test_refusal_is_handled():
    agent, _ = make("baseline", [msg(stop="refusal")])
    res = agent.ask("q")
    assert res.stop == "refusal" and "declined" in res.answer


def test_follow_up_keeps_context():
    agent, client = make("baseline", [
        msg(tool_use(1, "calculate_impact")), msg(text("3 at risk"), stop="end_turn"),
        msg(text("SO-1003 is P1"), stop="end_turn"),
    ])
    agent.ask("first")
    agent.ask("which is P1?")
    roles = [m["role"] for m in client.requests[-1]["messages"]]
    assert roles == ["user", "assistant", "user", "assistant", "user"]
