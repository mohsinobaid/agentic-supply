"""Headless smoke test of the Streamlit UI (no API calls are made)."""
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parent.parent / "app.py")


@pytest.fixture(autouse=True)
def _dummy_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-used")


def box(at, label):
    return next(b for b in at.selectbox if b.label == label)


def test_app_renders_every_scenario():
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception
    assert [t.label for t in at.tabs] == ["Chat", "Execution trace", "Actions", "Data"]
    for name in ["compound", "changed_input", "failure", "failure_missing"]:
        box(at, "Data set").set_value(name).run()
        assert not at.exception, name


def test_ui_is_the_only_approval_path():
    at = AppTest.from_file(APP, default_timeout=60).run()
    gate = at.session_state.gate
    gate.log_path = None
    pa = gate.propose("baseline", "TRANSFER", {"cost": 300.0, "actions": [
        {"type": "TRANSFER", "lane": "LANE-NS", "part": "RES-200", "qty": 200, "arrives": "x", "cost": 300.0}]})
    at.run()
    next(b for b in at.button if b.label == "Try to execute without approval").click().run()
    assert gate.actions[pa.action_id].status == "AWAITING_APPROVAL"
    next(b for b in at.button if b.label == "Approve and execute").click().run()
    assert gate.actions[pa.action_id].status == "EXECUTED" and not at.exception


def _propose_alt1(gate, proposer=None):
    # SUP-ALT1 alone, $3,400: above the SOUTH planner's $3,000 limit
    return gate.propose("baseline", "ALT_SUP-ALT1", {"cost": 3400.0, "actions": [
        {"type": "ALT_SUPPLIER", "supplier_id": "SUP-ALT1", "part": "RES-200", "to_site": "SOUTH", "qty": 500,
         "arrives": "x", "cost": 3400.0}]}, proposed_by=proposer)


def test_approval_over_the_limit_is_denied_then_escalated():
    at = AppTest.from_file(APP, default_timeout=60).run()
    box(at, "User (simulated identity)").set_value("south.planner").run()
    gate = at.session_state.gate
    gate.log_path = None
    assert at.session_state.agent.scenario.scope == {"SOUTH"}
    pa = _propose_alt1(gate, gate.policy.user("south.planner"))
    at.run()
    next(b for b in at.button if b.label == "Approve and execute").click().run()
    assert gate.actions[pa.action_id].status == "AWAITING_APPROVAL"
    assert any("approval limit" in e.value for e in at.error)
    box(at, "Approve as").set_value("ops.manager").run()
    next(b for b in at.button if b.label == "Approve and execute").click().run()
    a = gate.actions[pa.action_id]
    assert (a.status, a.proposed_by, a.decided_by) == ("EXECUTED", "south.planner", "ops.manager")
    assert [e["event"] for e in gate.audit] == ["PROPOSED", "APPROVAL_DENIED", "APPROVED", "EXECUTED"]
    assert gate.verify_audit()[0] and not at.exception


def test_data_editor_is_limited_to_the_operations_manager():
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert any(b.label == "Run with edited data" for b in at.button)
    box(at, "User (simulated identity)").set_value("viewer").run()
    assert not any(b.label == "Run with edited data" for b in at.button) and not at.exception
