"""calculate_impact tool: which in-window orders are at risk, by how much and why, with citations.

R7b: missing sources stop the calculation. Conflicting records are not guessed: the engine runs once per
candidate value, and orders whose verdict differs between candidates are reported as unresolved.
"""
from __future__ import annotations

import itertools
from typing import Any

from data_access import Scenario

from .common import envelope, unavailable
from .engine import REQUIRED_TABLES, build_state, run_impact

MAX_VARIANTS = 32


def conflict_variants(sc: Scenario) -> list[tuple[dict[str, dict[tuple, Any]], dict[str, Any]]]:
    """Every combination of candidate rows for conflicting keys, with a readable label for each."""
    slots = [(name, key, rows) for name in REQUIRED_TABLES for key, rows in sc.table(name).conflicts.items()]
    if not slots:
        return [({}, {})]
    out = []
    for combo in itertools.islice(itertools.product(*[rows for _, _, rows in slots]), MAX_VARIANTS):
        choice: dict[str, dict[tuple, Any]] = {}
        label: dict[str, Any] = {}
        for (name, key, rows), row in zip(slots, combo):
            choice.setdefault(name, {})[key] = row
            others = [r for r in rows if r is not row]
            diff = [f for f in type(row).model_fields if any(getattr(r, f) != getattr(row, f) for r in others)]
            for f in diff:
                v = getattr(row, f)
                label[f"{'/'.join(map(str, key))}.{f}"] = v.strftime("%Y-%m-%dT%H:%M:%SZ") if hasattr(v, "strftime") else v
        out.append((choice, label))
    return out


def impact_for(sc: Scenario) -> tuple[dict[str, Any] | None, list, bool]:
    """Shared by calculate_impact and evaluate_options. Returns (result, issues, blocked)."""
    tables = [sc.table(n) for n in REQUIRED_TABLES]
    issues = [i for t in tables for i in t.issues]
    if unavailable("calculate_impact", *tables):
        return None, issues, True

    variants = conflict_variants(sc)
    if len(variants) == 1:
        return run_impact(build_state(sc)), issues, False

    runs = [(label, run_impact(build_state(sc, choice))) for choice, label in variants]
    in_window = runs[0][1]["orders_in_window"]
    risk_sets = [set(r["at_risk_orders"]) for _, r in runs]
    always, ever = set.intersection(*risk_sets), set.union(*risk_sets)
    first = runs[0][1]
    result = {
        "as_of": first["as_of"], "window_end": first["window_end"],
        "orders_in_window": in_window, "orders_out_of_window": first["orders_out_of_window"],
        "at_risk_orders": [o for o in in_window if o in always],
        "unresolved_orders": [o for o in in_window if o in ever - always],
        "not_at_risk_in_window": [o for o in in_window if o not in ever],
        "conflict_variants": [{"assumes": label, "at_risk_orders": r["at_risk_orders"],
                               "totals": r["totals"]} for label, r in runs],
        "note": "Source records conflict. Orders listed as unresolved are at risk under some candidate values "
                "and safe under others; no figures are given for them until the conflict is resolved.",
    }
    return result, issues, False


def calculate_impact(sc: Scenario) -> dict[str, Any]:
    """Identify at-risk orders in the window, quantify shortages and delays, and cite the source records."""
    result, issues, blocked = impact_for(sc)
    if blocked:
        return envelope("calculate_impact", None, issues, blocked=True)
    ids = list(result["orders_in_window"])
    for r in result.get("orders", {}).values():
        ids += r["citations"]
    for s in result.get("capacity_shortfalls", []):
        ids += s["citations"]
    engine_issues = result.pop("issues", [])
    out = envelope("calculate_impact", result, issues, ids)
    out["issues"] += engine_issues
    if engine_issues or result.get("unresolved_orders"):
        out["status"] = "partial"
    return out
