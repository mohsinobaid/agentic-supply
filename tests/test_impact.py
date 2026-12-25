"""calculate_impact against the hand-derived known answers in each scenario's expected.json."""
import json

import pytest

from data_access import Scenario
from tools import calculate_impact

CLEAN = ["baseline", "compound", "changed_input"]


def _run(name):
    sc = Scenario.load(name)
    return calculate_impact(sc), json.loads((sc.path / "expected.json").read_text())


@pytest.mark.parametrize("scenario", CLEAN)
def test_at_risk_orders_exact(scenario):
    r, exp = _run(scenario)
    assert r["status"] == "ok"
    d, e = r["data"], exp["impact"]
    assert set(d["at_risk_orders"]) == set(e["at_risk_orders"])
    assert set(d["not_at_risk_in_window"]) == set(e["not_at_risk_in_window"])
    assert set(d["orders_in_window"]) == set(exp["window"]["orders_in_window"])
    assert set(d["orders_out_of_window"]) == set(exp["window"]["orders_out_of_window"])


@pytest.mark.parametrize("scenario", CLEAN)
def test_per_order_figures_and_citations(scenario):
    r, exp = _run(scenario)
    for oid, e in exp["impact"]["orders"].items():
        got = r["data"]["orders"][oid]
        part = got["parts"][e["part"]]
        assert part["required_units"] == e["required_units"], oid
        assert part["allocated_on_time"] == e["allocated_on_time"], oid
        assert part["shortage_units"] == e["shortage_units"], oid
        assert got["fg_units_short"] == e["fg_units_short"], oid
        assert got["need_by"] == e["need_by"], oid
        assert got["projected_ready"] == e["projected_ready"], oid
        assert got["delay_hours"] == e["delay_hours"], oid
        assert set(e["citations"]) <= set(got["citations"]), oid
        if "capacity_shortfall_fg" in e:
            assert got["capacity_shortfall_fg"] == e["capacity_shortfall_fg"]
            assert got["capacity_delay_hours"] == e["capacity_delay_hours"]


@pytest.mark.parametrize("scenario", CLEAN)
def test_totals_root_cause_and_capacity(scenario):
    r, exp = _run(scenario)
    assert r["data"]["totals"] == exp["impact"]["totals"]
    assert r["data"]["root_cause"] == [exp["impact"]["root_cause"]]
    assert r["data"]["capacity_shortfalls"] == exp["impact"]["capacity_shortfalls"]


def test_every_citation_is_a_real_record():
    r, _ = _run("compound")
    sc = Scenario.load("compound")
    real = {rid for n in ["orders", "inventory", "shipments", "capacity"]
            for row in sc.table(n).rows for rid in [getattr(row, "record_id", None) or getattr(row, "order_id", None)
                                                   or getattr(row, "shipment_id", None)]}
    assert set(r["record_ids"]) <= real


def test_counterfactual_delay_is_root_cause():
    from tools.engine import build_state, run_impact
    sc = Scenario.load("baseline")
    assert run_impact(build_state(sc, use_original_eta=True))["at_risk_orders"] == []


def test_conflict_gives_unresolved_not_a_guess():
    r, exp = _run("failure")
    assert r["status"] == "partial"
    d = r["data"]
    assert d["at_risk_orders"] == exp["impact"]["at_risk_orders"]
    assert set(d["unresolved_orders"]) == set(exp["impact"]["unresolved_orders"])
    assert set(d["not_at_risk_in_window"]) == set(exp["impact"]["not_at_risk_in_window"])
    assert "orders" not in d  # no figures for unresolved orders
    assumed = sorted(v["assumes"]["SH-101.revised_eta"] for v in d["conflict_variants"])
    assert assumed == sorted(exp["impact"]["conflicts"][0]["values"])


def test_missing_source_refuses():
    r, exp = _run("failure_missing")
    assert r["status"] == "error" and r["data"] is None
    assert [i["code"] for i in r["issues"]] == [e["code"] for e in exp["impact"]["errors"]]
