"""Headless smoke test of the Streamlit UI (no API calls are made)."""
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parent.parent / "app.py")


@pytest.fixture(autouse=True)
def _dummy_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-used")


def test_app_renders_every_scenario():
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception
    assert [t.label for t in at.tabs] == ["Chat", "Execution trace", "Actions", "Data"]
    for name in ["compound", "changed_input", "failure", "failure_missing"]:
        at.selectbox[0].set_value(name).run()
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
