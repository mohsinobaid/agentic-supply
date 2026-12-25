import shutil

import pytest

from data_access import SCENARIOS_DIR, Scenario, ScenarioError

TABLES = ["orders", "bom", "inventory", "shipments", "capacity", "suppliers", "lanes"]


@pytest.mark.parametrize("scenario", ["baseline", "compound", "changed_input"])
def test_clean_scenarios_load_without_issues(scenario):
    sc = Scenario.load(scenario)
    for name in TABLES:
        t = sc.table(name)
        assert t.available and t.rows and not t.issues, name


def test_window_from_policy():
    sc = Scenario.load("baseline")
    assert sc.as_of.isoformat() == "2027-01-04T08:00:00+00:00"
    assert sc.window_end.isoformat() == "2027-01-07T08:00:00+00:00"


def test_missing_source_is_reported_not_fabricated():
    t = Scenario.load("failure_missing").table("inventory")
    assert not t.available and t.rows == []
    assert [i.code for i in t.issues] == ["MISSING_SOURCE"]


def test_conflicting_records_are_set_aside():
    t = Scenario.load("failure").table("shipments")
    assert {s.shipment_id for s in t.rows} == {"SH-102", "SH-103"}
    (key, rows), = t.conflicts.items()
    assert key == ("SH-101",)
    assert sorted(r.revised_eta.isoformat() for r in rows) == [
        "2027-01-05T06:00:00+00:00", "2027-01-08T20:00:00+00:00"]
    issue = t.issues[0].to_dict()
    assert issue["code"] == "CONFLICT" and issue["record_ids"] == ["SH-101"]


def test_fault_injection_from_scenario_and_override():
    assert Scenario.load("failure").table("suppliers").issues[0].code == "SOURCE_UNAVAILABLE"
    t = Scenario.load("baseline", faults={"orders": "timeout"}).table("orders")
    assert not t.available and t.issues[0].code == "SOURCE_UNAVAILABLE"


@pytest.fixture
def scratch(tmp_path):
    dst = tmp_path / "s"
    shutil.copytree(SCENARIOS_DIR / "baseline", dst)
    return dst


def test_bad_row_rejected_others_kept(scratch):
    with (scratch / "orders.csv").open("a") as f:
        f.write("SO-9999,Bad Co,SOUTH,FG-A,abc,1,2027-01-05T10:00:00Z\n")
    t = Scenario(scratch).table("orders")
    assert len(t.rows) == 8
    assert t.issues[0].code == "SCHEMA_ERROR" and "SO-9999" in t.issues[0].record_ids


def test_identical_duplicate_kept_once(scratch):
    with (scratch / "lanes.csv").open("a") as f:
        f.write("LANE-NS,NORTH,SOUTH,12,1.50,3.00\n")
    t = Scenario(scratch).table("lanes")
    assert len(t.rows) == 2 and t.issues[0].code == "DUPLICATE"


def test_missing_column_makes_source_unavailable(scratch):
    (scratch / "capacity.csv").write_text("record_id,site,date\nCAP-X,NORTH,2027-01-04\n")
    t = Scenario(scratch).table("capacity")
    assert not t.available and t.issues[0].code == "SCHEMA_ERROR"


def test_missing_scenario_file_raises(tmp_path):
    with pytest.raises(ScenarioError):
        Scenario(tmp_path)
