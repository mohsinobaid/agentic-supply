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


@pytest.mark.parametrize("name,cols", REQUIRED.items())
def test_baseline_files_have_required_columns(name, cols):
    assert cols <= _header(SCENARIOS / "baseline" / name)


def test_baseline_expected_references_real_orders():
    base = SCENARIOS / "baseline"
    with (base / "orders.csv").open(newline="") as f:
        order_ids = {r["order_id"] for r in csv.DictReader(f)}
    expected = json.loads((base / "expected.json").read_text())
    assert set(expected["impact"]["at_risk_orders"]) <= order_ids
    assert expected["options"]["recommended"] in expected["options"]["plans"]
    assert expected["options"]["plans"][expected["options"]["recommended"]]["feasible"]
