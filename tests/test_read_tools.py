import json

import pytest

from data_access import Scenario
from tools import get_alternate_suppliers, get_capacity, get_inventory, get_orders, get_shipments


@pytest.fixture
def base():
    return Scenario.load("baseline")


def _expected(name):
    sc = Scenario.load(name)
    return json.loads((sc.path / "expected.json").read_text())


def test_orders_window_matches_expected(base):
    r = get_orders(base)
    assert r["status"] == "ok"
    ids = [o["order_id"] for o in r["data"]["orders"]]
    assert sorted(ids) == sorted(_expected("baseline")["window"]["orders_in_window"])
    assert ids[:2] == ["NO-2001", "SO-1001"]  # sorted by priority, then due date


def test_order_need_by_and_requirements(base):
    so = {o["order_id"]: o for o in get_orders(base, site="SOUTH")["data"]["orders"]}
    assert set(so) == {"SO-1001", "SO-1002", "SO-1003", "SO-1004"}
    assert so["SO-1003"]["need_by"] == "2027-01-05T20:00:00Z"
    assert so["SO-1003"]["requirements"] == {"RES-200": 240, "PKG-10": 120}
    assert so["SO-1002"]["requirements"] == {"RES-200": 150, "ADD-7": 150}


def test_out_of_window_orders_on_request(base):
    rows = get_orders(base, include_out_of_window=True)["data"]["orders"]
    assert {o["order_id"] for o in rows if not o["in_window"]} == {"SO-1005", "NO-2003"}


def test_inventory_filter(base):
    r = get_inventory(base, site="SOUTH", part="RES-200")
    assert r["data"] == [{"record_id": "INV-S-RES", "site": "SOUTH", "part": "RES-200",
                          "on_hand": 300, "safety_stock": 100}]
    assert r["record_ids"] == ["INV-S-RES"]


def test_shipment_delay_hours(base):
    r = get_shipments(base, part="RES-200", site="SOUTH")
    (sh,) = r["data"]["shipments"]
    assert sh["shipment_id"] == "SH-101" and sh["delay_hours"] == 96
    assert sh["effective_eta"] == "2027-01-08T20:00:00Z"


def test_capacity_reflects_compound_cut():
    r = get_capacity(Scenario.load("compound"), site="SOUTH", date_from="2027-01-05", date_to="2027-01-05")
    assert r["data"][0]["capacity_units"] == 180 and r["record_ids"] == ["CAP-S-0105"]


def test_alternate_suppliers(base):
    d = get_alternate_suppliers(base, "RES-200")["data"]
    assert d["primary_unit_cost"] == 4.2
    alts = {a["supplier_id"]: a for a in d["alternates"]}
    assert alts["SUP-ALT1"]["arrives_if_ordered_now"] == "2027-01-05T14:00:00Z"
    assert alts["SUP-ALT1"]["premium_per_unit_vs_primary"] == 2.6
    assert alts["SUP-ALT2"]["arrives_if_ordered_now"] == "2027-01-06T20:00:00Z"


def test_changed_input_flows_through_without_code_change():
    sc = Scenario.load("changed_input")
    alts = {a["supplier_id"]: a for a in get_alternate_suppliers(sc, "RES-200")["data"]["alternates"]}
    assert alts["SUP-ALT2"]["arrives_if_ordered_now"] == "2027-01-05T18:00:00Z"
    so = {o["order_id"]: o for o in get_orders(sc)["data"]["orders"]}
    assert so["SO-1004"]["priority"] == 1 and so["SO-1002"]["qty"] == 180


def test_conflict_surfaced_by_shipments_tool():
    r = get_shipments(Scenario.load("failure"), part="RES-200")
    assert r["status"] == "partial"
    assert [s["shipment_id"] for s in r["data"]["shipments"]] == ["SH-102"]
    (c,) = r["data"]["conflicting_records"]
    assert sorted(x["effective_eta"] for x in c["candidates"]) == ["2027-01-05T06:00:00Z", "2027-01-08T20:00:00Z"]
    assert r["issues"][0]["code"] == "CONFLICT"


def test_unavailable_source_returns_error_without_data():
    r = get_alternate_suppliers(Scenario.load("failure"), "RES-200")
    assert r["status"] == "error" and r["data"] is None
    assert r["issues"][0]["code"] == "SOURCE_UNAVAILABLE"
    r = get_inventory(Scenario.load("failure_missing"))
    assert r["status"] == "error" and r["issues"][0]["code"] == "MISSING_SOURCE"


@pytest.mark.parametrize("scenario", ["baseline", "compound", "changed_input", "failure", "failure_missing"])
def test_all_tool_outputs_are_json_serialisable(scenario):
    sc = Scenario.load(scenario)
    for r in [get_orders(sc), get_inventory(sc), get_shipments(sc), get_capacity(sc),
              get_alternate_suppliers(sc, "RES-200")]:
        json.dumps(r)
