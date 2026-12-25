"""Sanity checks on the synthetic scenario data (no business logic yet)."""
import csv
import json
from pathlib import Path

import pytest

SCENARIOS = Path(__file__).resolve().parent.parent / "data" / "scenarios"
REQUIRED = {
    "orders.csv": {"order_id", "customer", "site", "product", "qty", "priority", "due_at"},
    "bom.csv": {"product", "part", "qty_per_unit"},
    "inventory.csv": {"record_id", "site", "part", "on_hand", "safety_stock"},
    "shipments.csv": {"shipment_id", "supplier_id", "part", "dest_site", "qty", "original_eta", "revised_eta", "status"},
    "capacity.csv": {"record_id", "site", "date", "capacity_units"},
    "suppliers.csv": {"supplier_id", "part", "role", "unit_cost", "lead_time_hours", "min_order_qty"},
    "lanes.csv": {"lane_id", "from_site", "to_site", "transit_hours", "cost_per_unit"},
}


def _header(path: Path) -> set[str]:
    with path.open(newline="") as f:
        return set(next(csv.reader(f)))


ALL = sorted(p.name for p in SCENARIOS.iterdir() if p.is_dir())


def test_all_five_scenarios_exist():
    assert ALL == ["baseline", "changed_input", "compound", "failure", "failure_missing"]


@pytest.mark.parametrize("scenario", ALL)
@pytest.mark.parametrize("name,cols", REQUIRED.items())
def test_files_have_required_columns(scenario, name, cols):
    path = SCENARIOS / scenario / name
    if scenario == "failure_missing" and name == "inventory.csv":
        assert not path.exists()  # deliberately missing
        return
    assert cols <= _header(path)


@pytest.mark.parametrize("scenario", ALL)
def test_expected_references_real_orders(scenario):
    base = SCENARIOS / scenario
    with (base / "orders.csv").open(newline="") as f:
        order_ids = {r["order_id"] for r in csv.DictReader(f)}
    expected = json.loads((base / "expected.json").read_text())
    impact = expected["impact"]
    assert set(impact["at_risk_orders"]) | set(impact.get("unresolved_orders", [])) <= order_ids
    rec = expected["options"]["recommended"]
    if rec is not None:
        assert expected["options"]["plans"][rec]["feasible"]
        assert expected["options"]["plans"][expected["options"]["runner_up"]]["feasible"]


@pytest.mark.parametrize("scenario", ALL)
def test_expected_recommendation_follows_ranking_rule(scenario):
    """R12: among feasible plans, fewest late orders, then fewest late hours, then lowest cost."""
    opts = json.loads((SCENARIOS / scenario / "expected.json").read_text())["options"]
    if opts["recommended"] is None:
        return
    ranked = sorted(
        (n for n, p in opts["plans"].items() if p["feasible"]),
        key=lambda n: (len(opts["plans"][n]["late_orders"]), sum(opts["plans"][n]["late_orders"].values()),
                       opts["plans"][n]["cost"]))
    assert ranked[:2] == [opts["recommended"], opts["runner_up"]]
    for p in opts["plans"].values():
        assert p["feasible"] == (not p["violations"])
