"""Permissions and governance: site scope at data load, propose/approve rights, and the tamper-evident audit."""
import json
import re

import pytest

import tools as T
from agent.actions import ApprovalGate, verify_audit
from agent.orchestrator import SupplyAgent
from agent.tools_registry import ToolBox
from data_access import Scenario
from governance import load_policy
from tests.test_agent_loop import FakeClient, msg, text

POLICY = load_policy()
PLANNER, MANAGER, VIEWER = (POLICY.user(u) for u in ("south.planner", "ops.manager", "viewer"))
NORTH_IDS = re.compile(r"\b(NO-\d+|INV-N-[A-Z]+|CAP-N-\d+|SH-102|LANE-NS)\b")


def test_policy_loads_with_a_full_access_default():
    assert POLICY.user().user_id == "ops.manager" and POLICY.user().sites == {"NORTH", "SOUTH"}
    with pytest.raises(KeyError):
        POLICY.user("nobody")


def test_scoped_user_never_receives_another_sites_records():
    sc = Scenario.load("baseline", scope=PLANNER.sites)
    outputs = [T.get_orders(sc), T.get_inventory(sc), T.get_shipments(sc), T.get_capacity(sc),
               T.get_alternate_suppliers(sc, "RES-200"), T.calculate_impact(sc), T.evaluate_options(sc)]
    blob = json.dumps(outputs, default=str)
    assert not NORTH_IDS.search(blob), NORTH_IDS.search(blob)
    assert all(o["status"] == "ok" for o in outputs[:6])  # scope is not a data fault
    assert any(i["code"] == "ACCESS_SCOPED" for i in outputs[0]["issues"])


def test_scope_keeps_the_impact_for_visible_sites_identical():
    full = T.calculate_impact(Scenario.load("baseline"))["data"]
    south = T.calculate_impact(Scenario.load("baseline", scope={"SOUTH"}))["data"]
    assert south["at_risk_orders"] == full["at_risk_orders"]
    for oid in south["at_risk_orders"]:
        assert south["orders"][oid] == full["orders"][oid]


def test_scoped_options_drop_cross_site_plans_and_say_why():
    d = T.evaluate_options(Scenario.load("baseline", scope={"SOUTH"}))["data"]
    assert not any(n.startswith(("TRANSFER", "SHIFT")) for n in d["plans"])
    assert d["recommended"] == "ALT_SUP-ALT1" and d["plans"]["ALT_SUP-ALT1"]["cost"] == 3400.0
    assert "outside this user's access" in d["access"]
    assert T.evaluate_options(Scenario.load("baseline"))["data"]["access"] is None


def _plan(cost, *sites):
    acts = [{"type": "ALT_SUPPLIER", "supplier_id": "SUP-ALT1", "part": "RES-200", "to_site": "SOUTH", "qty": 500,
             "arrives": "x", "cost": cost}]
    if "NORTH" in sites:
        acts = [{"type": "TRANSFER", "lane": "LANE-NS", "from_site": "NORTH", "to_site": "SOUTH",
                 "part": "RES-200", "qty": 200, "arrives": "x", "cost": cost}]
    return {"cost": cost, "actions": acts}


@pytest.mark.parametrize("user, plan, allowed, rule", [
    (MANAGER, _plan(3700, "NORTH"), True, "WITHIN_APPROVAL_LIMIT"),
    (PLANNER, _plan(2070), True, "WITHIN_APPROVAL_LIMIT"),
    (PLANNER, _plan(3400), False, "OVER_APPROVAL_LIMIT"),
    (PLANNER, _plan(300, "NORTH"), False, "SITE_OUT_OF_SCOPE"),
    (VIEWER, _plan(10), False, "ROLE_CANNOT_APPROVE"),
])
def test_approval_rules(user, plan, allowed, rule):
    gate = ApprovalGate(log_path=None, policy=POLICY)
    pa = gate.propose("baseline", "P", plan)
    if allowed:
        token = gate.approve(pa.action_id, approver=user)
        assert gate.execute(pa.action_id, token)["status"] == "EXECUTED"
        assert gate.actions[pa.action_id].decision_rule == rule
    else:
        with pytest.raises(PermissionError):
            gate.approve(pa.action_id, approver=user)
        assert gate.actions[pa.action_id].status == "AWAITING_APPROVAL"
        assert gate.audit[-1]["event"] == "APPROVAL_DENIED" and gate.audit[-1]["rule"] == rule
        assert gate.execute(pa.action_id, None)["status"] == "BLOCKED"


def test_viewer_cannot_queue_an_action():
    sc = Scenario.load("baseline", scope=VIEWER.sites)
    gate = ApprovalGate(log_path=None, policy=POLICY)
    box = ToolBox(sc, gate, VIEWER)
    box.run("evaluate_options", {})
    status, out, _ = box.run("propose_action", {"plan_name": "TRANSFER+ALT_SUP-ALT1", "rationale": "x"})
    assert out["issues"][0]["code"] == "PERMISSION_DENIED" and not gate.actions


def test_proposal_tells_the_agent_when_escalation_is_needed():
    sc = Scenario.load("baseline", scope=PLANNER.sites)
    box = ToolBox(sc, ApprovalGate(log_path=None, policy=POLICY), PLANNER)
    box.run("evaluate_options", {})
    _, out, _ = box.run("propose_action", {"plan_name": "ALT_SUP-ALT1", "rationale": "x"})
    assert out["data"]["current_user_can_approve"] is False and "approval limit" in out["data"]["approval_note"]
    assert box.gate.actions[out["data"]["action_id"]].proposed_by == "south.planner"


def test_audit_chain_detects_edits_and_deletions():
    gate = ApprovalGate(log_path=None, policy=POLICY)
    pa = gate.propose("baseline", "P", _plan(100))
    gate.execute(pa.action_id, gate.approve(pa.action_id, approver=MANAGER))
    assert verify_audit(gate.audit) == (True, "3 entries, chain intact")
    edited = [dict(e) for e in gate.audit]
    edited[1]["by"] = "someone.else"
    assert not verify_audit(edited)[0]
    assert not verify_audit([gate.audit[0], gate.audit[2]])[0]


def test_audit_is_persisted_next_to_the_actions_log(tmp_path):
    gate = ApprovalGate(log_path=tmp_path / "actions_log.jsonl", policy=POLICY)
    pa = gate.propose("baseline", "P", _plan(100))
    gate.execute(pa.action_id, gate.approve(pa.action_id, approver=MANAGER))
    saved = [json.loads(x) for x in (tmp_path / "audit_log.jsonl").read_text().splitlines()]
    assert verify_audit(saved)[0] and [e["event"] for e in saved] == ["PROPOSED", "APPROVED", "EXECUTED"]


def test_agent_session_is_scoped_to_its_user_and_told_who_it_serves():
    client = FakeClient([msg(text("ok"), stop="end_turn")])
    agent = SupplyAgent("baseline", client=client, gate=ApprovalGate(log_path=None, policy=POLICY), user=PLANNER)
    agent.ask("hi")
    assert agent.scenario.scope == {"SOUTH"}
    system = " ".join(b["text"] for b in client.requests[0]["system"])
    assert "south.planner" in system and "3000 USD" in system
    passed_in = SupplyAgent(Scenario.load("baseline"), client=client, user=PLANNER)
    assert passed_in.scenario.scope == {"SOUTH"}  # a full-scope Scenario handed in is re-scoped
