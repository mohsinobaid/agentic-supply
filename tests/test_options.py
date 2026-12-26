"""evaluate_options against the hand-derived known answers in each scenario's expected.json."""
import json

import pytest

from data_access import Scenario
from tools import evaluate_options

CLEAN = ["baseline", "compound", "changed_input"]


def _run(name, **kw):
    sc = Scenario.load(name, **kw)
    return evaluate_options(sc), json.loads((sc.path / "expected.json").read_text())


@pytest.mark.parametrize("scenario", CLEAN)
def test_every_plan_matches_known_answer(scenario):
    r, exp = _run(scenario)
    plans, eplans = r["data"]["plans"], exp["options"]["plans"]
    assert set(plans) == set(eplans)
    for name, e in eplans.items():
        p = plans[name]
        assert p["cost"] == e["cost"], name
        assert p["late_orders"] == e["late_orders"], name
        assert p["feasible"] == e["feasible"], name
        assert p["violations"] == e["violations"], name
        for got, want in zip(p["actions"], e["actions"]):
            for k in ("type", "qty", "arrives", "supplier_id", "orders"):
                if k in want:
                    assert got[k] == want[k], (name, k)


@pytest.mark.parametrize("scenario", CLEAN)
def test_recommendation_and_runner_up(scenario):
    r, exp = _run(scenario)
    assert r["data"]["recommended"] == exp["options"]["recommended"]
    assert r["data"]["runner_up"] == exp["options"]["runner_up"]
    figures = {k: {f: v for f, v in x.items() if f != "record_id"} for k, x in r["data"]["transferable"].items()}
    assert figures == exp["transferable"]


@pytest.mark.parametrize("scenario", CLEAN)
def test_recommended_plan_meets_all_hard_constraints(scenario):
    r, _ = _run(scenario)
    rec = r["data"]["plans"][r["data"]["recommended"]]
    assert rec["feasible"] and rec["violations"] == []
    assert rec["cost"] <= r["data"]["budget"]


def test_recommendation_changes_with_inputs_only():
    recs = {s: _run(s)[0]["data"]["recommended"] for s in CLEAN}
    assert len(set(recs.values())) == 3, recs


@pytest.mark.parametrize("scenario", ["failure", "failure_missing"])
def test_blocked_when_data_is_unsafe(scenario):
    r, exp = _run(scenario)
    assert r["status"] == "error"
    assert r["data"]["status"] == "blocked" and r["data"]["recommended"] is None
    assert exp["options"]["recommended"] is None


def test_failure_reports_supplier_outage():
    r, _ = _run("failure")
    assert "SOURCE_UNAVAILABLE" in [i["code"] for i in r["issues"]]


def test_supplier_outage_alone_drops_alt_plans_but_still_recommends():
    r, _ = _run("baseline", faults={"suppliers": "unavailable"})
    d = r["data"]
    assert r["status"] == "partial" and d["notes"]
    assert set(d["plans"]) == {"WAIT", "TRANSFER", "SHIFT"}
    assert d["recommended"] == "TRANSFER"  # only feasible plan without suppliers


def test_budget_constraint_enforced(tmp_path):
    import shutil
    from data_access import SCENARIOS_DIR
    dst = tmp_path / "s"
    shutil.copytree(SCENARIOS_DIR / "baseline", dst)
    meta = json.loads((dst / "scenario.json").read_text())
    meta["policy"]["expedite_budget"] = 3500
    (dst / "scenario.json").write_text(json.dumps(meta))
    d = evaluate_options(Scenario(dst))["data"]
    assert "HC4_BUDGET" in d["plans"]["TRANSFER+ALT_SUP-ALT1"]["violations"]
    assert d["recommended"] == "ALT_SUP-ALT1"


def test_plans_report_material_surplus_so_the_agent_never_computes_it():
    plans = evaluate_options(Scenario.load("baseline"))["data"]["plans"]
    m = plans["TRANSFER+ALT_SUP-ALT1"]["material"]
    assert (m["part"], m["site"]) == ("RES-200", "SOUTH")
    assert (m["shortage_to_cover_units"], m["units_added"], m["surplus_units"], m["uncovered_units"]) == (370, 700, 330, 0)
    assert plans["ALT_SUP-ALT1"]["material"]["surplus_units"] == 130  # MOQ 500 against a 370-unit shortage
    shift = plans["SHIFT+ALT_SUP-ALT1"]["material"]  # shifting SO-1002 removes its 150-unit need
    assert (shift["shortage_to_cover_units"], shift["surplus_units"]) == (220, 280)
    assert plans["TRANSFER"]["material"]["uncovered_units"] == 170


def test_transfer_limit_cites_its_source_inventory_record():
    out = evaluate_options(Scenario.load("baseline"))
    assert out["data"]["transferable"]["NORTH|RES-200"]["record_id"] == "INV-N-RES"
    assert "INV-N-RES" in out["record_ids"]
