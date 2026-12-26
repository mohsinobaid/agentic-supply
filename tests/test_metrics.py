from eval.metrics import claimed_at_risk, unsupported_claims

ANSWER = """**1. Bottom line:** Three SOUTH orders are at risk; SOUTH is short 370 units [SH-101].

**2. At-risk orders** (window 2027-01-04 08:00 to 2027-01-07 08:00 UTC)

| Order | Priority | Short | Delay (h) | Citations |
|---|---|---|---|---|
| SO-1003 | P1 | 140 | 72 | [SO-1003, INV-S-RES, SH-101] |
| SO-1002 | P2 | 150 | 80 | [SO-1002, SH-101] |

SO-1001 is not at risk. Capacity is fine [CAP-N-0104…0109].

**3. Options compared**

| Plan | Cost | Late |
|---|---|---|
| TRANSFER+ALT_SUP-ALT1 | 3,700 | none |
| SO-1001 should not be parsed from here | 1 | 2 |
"""

TOOLS = [{"data": {"orders": {"SO-1003": {"shortage_units": 140, "delay_hours": 72, "need_by": "2027-01-05T20:00:00Z"},
                              "SO-1002": {"shortage_units": 150, "delay_hours": 80}},
                   "totals": {"x": 370}, "window_end": "2027-01-07T08:00:00Z", "as_of": "2027-01-04T08:00:00Z",
                   "ids": ["SO-1001", "INV-S-RES", "SH-101", "CAP-N-0104", "CAP-N-0109", "TRANSFER+ALT_SUP-ALT1"],
                   "plans": {"TRANSFER+ALT_SUP-ALT1": {"cost": 3700.0}}}}]


def test_at_risk_parsed_from_table_only():
    assert claimed_at_risk(ANSWER) == {"SO-1003", "SO-1002"}


def test_supported_answer_has_no_unsupported_claims():
    assert unsupported_claims(ANSWER, TOOLS) == {"numbers": [], "ids": []}


def test_invented_number_and_id_are_flagged():
    bad = ANSWER + "\nExpediting costs $4,125 via SUP-ALT9."
    u = unsupported_claims(bad, TOOLS)
    assert u["numbers"] == ["4,125"] and u["ids"] == ["SUP-ALT9"]


def test_no_table_means_no_claims():
    assert claimed_at_risk("No orders can be assessed: inventory source is missing.") == set()


def test_phrase_in_prose_is_not_the_at_risk_section():
    text = ("Bottom line: the inventory data is missing.\n\n## Data issues\n"
            "| MISSING_SOURCE | inventory.csv | no list of at-risk orders, shortages or delays |\n\n"
            "**Unresolved orders.**\n\n| Order | Site |\n|---|---|\n| SO-1001 | SOUTH |\n| NO-2001 | NORTH |\n")
    assert claimed_at_risk(text) == set()


def test_heading_variants_are_recognised():
    for head in ["## At-risk orders", "**2. At-risk orders**", "2. At-risk orders (next 72 h)"]:
        assert claimed_at_risk(f"{head}\n\n| Order |\n|---|\n| SO-1003 |\n") == {"SO-1003"}


def test_unresolved_orders_heading_ends_the_at_risk_section():
    answer = ("**Bottom line:** cannot confirm.\n\n**At-risk orders:** none confirmed.\n\n"
              "**Unresolved orders**\n\n| Order | Status |\n|---|---|\n| SO-1003 | Unresolved |\n")
    assert claimed_at_risk(answer) == set()
