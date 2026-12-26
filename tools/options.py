"""evaluate_options tool: build recovery plans (R9-R10), score each by re-running the impact engine on a copy
of the data with the plan applied, check hard constraints (R11) and rank (R12).
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from data_access import Scenario

from .common import envelope
from .engine import Lot, State, build_state, run_impact, transferable
from .impact import impact_for


def _iso(dt) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _shortage(result: dict[str, Any], site: str, part: str) -> int:
    return result["totals"]["shortage_units_by_site_part"].get(f"{site}|{part}", 0)


# ---- actions: each mutates a State copy and returns a JSON description -------------------------------------

def apply_transfer(st: State, lane, part: str, qty: int) -> dict[str, Any]:
    src = next(lot for lot in st.lots if lot.kind == "on_hand" and lot.site == lane.from_site and lot.part == part)
    src.qty -= qty
    arrives = st.as_of + timedelta(hours=lane.transit_hours)
    st.lots.append(Lot(f"TRANSFER:{lane.lane_id}", lane.to_site, part, qty, arrives, "transfer"))
    return {"type": "TRANSFER", "lane": lane.lane_id, "from_site": lane.from_site, "to_site": lane.to_site,
            "part": part, "qty": qty, "arrives": _iso(arrives), "cost": round(qty * lane.cost_per_unit, 2)}


def apply_shift(st: State, lane, order_ids: list[str]) -> dict[str, Any]:
    """Move whole orders to the lane's source site; finished goods then travel the lane (R9 SHIFT)."""
    lead = timedelta(hours=st.lead_h + lane.transit_hours)
    units = 0
    for o in st.orders:
        if o.order_id in order_ids:
            o.shifted_from, o.site = o.site, lane.from_site
            o.need_by = o.due_at - lead
            o.extra_transit_h = lane.transit_hours
            units += o.qty
    return {"type": "SHIFT", "lane": lane.lane_id, "orders": order_ids, "from_site": lane.to_site, "to_site": lane.from_site,
            "fg_units": units, "cost": round(units * lane.fg_cost_per_unit, 2)}


def apply_alt(st: State, supplier, site: str, qty: int) -> dict[str, Any]:
    arrives = st.as_of + timedelta(hours=supplier.lead_time_hours)
    st.lots.append(Lot(supplier.supplier_id, site, supplier.part, qty, arrives, "alt_supplier"))
    return {"type": "ALT_SUPPLIER", "supplier_id": supplier.supplier_id, "part": supplier.part, "to_site": site,
            "qty": qty, "min_order_qty": supplier.min_order_qty, "arrives": _iso(arrives),
            "cost": round(qty * supplier.unit_cost, 2)}


def pick_shift_orders(st: State, base: dict[str, Any], lane, target: str) -> list[str]:
    """Greedy, in priority sequence: move an at-risk order only if the source can cover all of its inputs from
    transferable stock and has spare capacity on the new production date."""
    src = lane.from_site
    lead = timedelta(hours=st.lead_h + lane.transit_hours)
    by_id = {o.order_id: o for o in st.orders}
    budget: dict[str, int] = {}
    load: dict = {}
    for o in st.window_orders():
        if o.site == src:
            load[o.need_by.date()] = load.get(o.need_by.date(), 0) + o.qty
    moved = []
    for oid in base["at_risk_orders"]:
        o = by_id[oid]
        if o.site != target:
            continue
        need_by = o.due_at - lead
        cap = st.capacity.get((src, need_by.date()))
        reqs = {p: q * o.qty for p, q in st.bom.get(o.product, {}).items()}
        for p in reqs:
            budget.setdefault(p, transferable(st, src, p)["transferable"])
        if need_by < st.as_of or cap is None or load.get(need_by.date(), 0) + o.qty > cap[0]:
            continue
        if all(budget[p] >= q for p, q in reqs.items()):
            moved.append(oid)
            for p, q in reqs.items():
                budget[p] -= q
            load[need_by.date()] = load.get(need_by.date(), 0) + o.qty
    return moved


def _access_note(sc: Scenario) -> str | None:
    """Plans this user cannot see because they need another site's data (permission scope, not a data fault)."""
    if sc.scope is None:
        return None
    if any(i.code == "ACCESS_SCOPED" for i in sc.table("lanes").issues):
        return ("transfer and shift plans need data for sites outside this user's access, so they were not "
                "evaluated; a user with access to all sites may see more options")
    return None


# ---- plan evaluation ------------------------------------------------------------------------------------------

def _evaluate(name: str, st: State, actions: list[dict], wait_risk: set[str], limits: dict) -> dict[str, Any]:
    r = run_impact(st)
    late = {oid: r["orders"][oid]["delay_hours"] for oid in r["at_risk_orders"]}
    cost = round(sum(a["cost"] for a in actions), 2)
    v = []
    drawn = {}
    for a in actions:
        if a["type"] == "TRANSFER":
            drawn[a["part"]] = drawn.get(a["part"], 0) + a["qty"]
        if a["type"] == "SHIFT":
            for p, q in limits["shift_inputs"].items():
                drawn[p] = drawn.get(p, 0) + q
        if a["type"] == "ALT_SUPPLIER" and a["qty"] < a["min_order_qty"]:
            v.append("HC2_MOQ")
    if any(q > limits["transferable"].get(p, 0) for p, q in drawn.items()):
        v.append("HC1_SOURCE_PROTECTED")
    if any(r["orders"][oid]["priority"] == 1 for oid in late):
        v.append("HC3_P1_ON_TIME")
    if cost > st.budget:
        v.append("HC4_BUDGET")
    moved = {o for a in actions if a["type"] == "SHIFT" for o in a["orders"]}
    if any(s["order_id"] in moved for s in r["capacity_shortfalls"]):
        v.append("HC5_CAPACITY")
    if set(late) - wait_risk:
        v.append("HC6_NO_NEW_RISK")
    return {"name": name, "actions": actions, "cost": cost, "late_orders": late,
            "late_hours_total": None if None in late.values() else sum(late.values()),
            "on_time_in_window": [o for o in r["orders_in_window"] if o not in late],
            "feasible": not v, "violations": v}


def _rank_key(p: dict[str, Any]) -> tuple:
    known = [h for h in p["late_orders"].values() if h is not None]
    unknown = len(p["late_orders"]) - len(known)
    return (len(p["late_orders"]), unknown, sum(known), p["cost"])


def evaluate_options(sc: Scenario) -> dict[str, Any]:
    """Compare recovery plans (wait, transfer, shift production, alternate suppliers and combinations) on cost,
    lateness and hard constraints, using the same deterministic engine as calculate_impact."""
    base, issues, blocked = impact_for(sc)
    issues = issues + [i for n in ("lanes", "suppliers") for i in sc.table(n).issues]
    reasons = []
    if blocked:
        reasons.append("impact cannot be calculated: a required source is missing or unavailable")
    elif base.get("unresolved_orders"):
        reasons.append("conflicting source records leave orders unresolved; confirm the conflicting values first")
    if reasons:
        return envelope("evaluate_options", {"status": "blocked", "recommended": None, "reasons": reasons},
                        issues, blocked=True)
    if not base["at_risk_orders"]:
        return envelope("evaluate_options", {"status": "no_action_needed", "recommended": None, "plans": {}},
                        issues)

    st0 = build_state(sc)
    lanes_t, sup_t = sc.table("lanes"), sc.table("suppliers")
    notes = []
    if not lanes_t.available:
        notes.append("lanes source unavailable: no transfer or shift plans evaluated")
    if not sup_t.available:
        notes.append("supplier source unavailable: no alternate-supplier plans evaluated")

    # Focus: the site with most at-risk orders, and its part with the largest shortage.
    sites = [base["orders"][o]["site"] for o in base["at_risk_orders"]]
    target = max(set(sites), key=lambda s: (sites.count(s), s))
    shorts = {k.split("|")[1]: v for k, v in base["totals"]["shortage_units_by_site_part"].items()
              if k.startswith(f"{target}|")}
    part = max(shorts, key=shorts.get) if shorts else None
    lanes = [ln for ln in lanes_t.rows if ln.to_site == target]
    alts = [s for s in sup_t.rows if s.part == part and s.role == "ALTERNATE"] if part else []

    wait_risk = set(base["at_risk_orders"])
    xfer_info = {f"{ln.from_site}|{part}": transferable(st0, ln.from_site, part) for ln in lanes} if part else {}

    # First-stage actions: none, transfer per lane, shift per lane.
    firsts: list[tuple[str, callable, dict]] = [("WAIT", None, {"transferable": {}, "shift_inputs": {}})]
    for ln in lanes:
        tag = "" if len(lanes) == 1 else f"@{ln.lane_id}"
        limit = {p: transferable(st0, ln.from_site, p)["transferable"] for parts in st0.bom.values() for p in parts}
        if part:
            qty = min(_shortage(base, target, part), limit.get(part, 0))
            if qty > 0:
                firsts.append((f"TRANSFER{tag}", lambda st, ln=ln, q=qty: apply_transfer(st, ln, part, q),
                               {"transferable": limit, "shift_inputs": {}}))
        moved = pick_shift_orders(st0, base, ln, target)
        if moved:
            by_id = {o.order_id: o for o in st0.orders}
            inputs: dict[str, int] = {}
            for oid in moved:
                for p, q in st0.bom[by_id[oid].product].items():
                    inputs[p] = inputs.get(p, 0) + q * by_id[oid].qty
            firsts.append((f"SHIFT{tag}", lambda st, ln=ln, m=moved: apply_shift(st, ln, m),
                           {"transferable": limit, "shift_inputs": inputs}))

    base_short = _shortage(base, target, part) if part else 0

    def material(actions: list[dict], need: int) -> dict[str, Any]:
        # Units of the short part this plan brings to the focus site, against the shortage it has to cover
        # (a SHIFT removes the moved orders' need instead of adding stock). Computed here so the agent never
        # has to do this arithmetic itself.
        added = sum(a["qty"] for a in actions
                    if a["type"] in ("TRANSFER", "ALT_SUPPLIER") and a["part"] == part and a["to_site"] == target)
        return {"part": part, "site": target, "shortage_to_cover_units": need, "units_added": added,
                "surplus_units": max(0, added - need), "uncovered_units": max(0, need - added)}

    plans: dict[str, dict[str, Any]] = {}
    for fname, fapply, limits in firsts:
        st1 = st0.clone()
        a1 = [fapply(st1)] if fapply else []
        left = _shortage(run_impact(st1), target, part) if part else 0
        need = left if fname.startswith("SHIFT") else base_short
        plans[fname] = _evaluate(fname, st1, a1, wait_risk, limits)
        plans[fname]["material"] = material(a1, need)
        for s in alts if left > 0 else []:
            st2 = st1.clone()
            a2 = a1 + [apply_alt(st2, s, target, max(left, s.min_order_qty))]
            name = f"ALT_{s.supplier_id}" if fname == "WAIT" else f"{fname}+ALT_{s.supplier_id}"
            plans[name] = _evaluate(name, st2, a2, wait_risk, limits)
            plans[name]["material"] = material(a2, need)

    feasible = sorted((p for p in plans.values() if p["feasible"]), key=_rank_key)
    rec = feasible[0] if feasible else None
    tradeoffs = []
    for p in feasible[1:]:
        tradeoffs.append({"plan": p["name"], "cost_vs_recommended": round(p["cost"] - rec["cost"], 2),
                          "extra_late_orders": len(p["late_orders"]) - len(rec["late_orders"]),
                          "late_orders": p["late_orders"]})
    data = {
        "status": "ok" if rec else "no_feasible_plan",
        "focus": {"site": target, "part": part, "shortage_units": _shortage(base, target, part) if part else 0,
                  "at_risk_orders": base["at_risk_orders"]},
        "transferable": xfer_info,
        "budget": st0.budget, "currency": st0.currency,
        "hard_constraints": {
            "HC1_SOURCE_PROTECTED": "transfers/shifts never take a source below its in-window needs + safety stock",
            "HC2_MOQ": "alternate supplier orders meet the minimum order quantity",
            "HC3_P1_ON_TIME": "every in-window priority-1 order is on time",
            "HC4_BUDGET": "total plan cost within the expedite budget",
            "HC5_CAPACITY": "shifted orders fit the receiving site's capacity",
            "HC6_NO_NEW_RISK": "the plan puts no order at risk that waiting would not"},
        "plans": plans,
        "ranking": [p["name"] for p in feasible],
        "recommended": rec["name"] if rec else None,
        "runner_up": feasible[1]["name"] if len(feasible) > 1 else None,
        "tradeoffs_vs_recommended": tradeoffs,
        "least_bad_if_none_feasible": [p["name"] for p in sorted(plans.values(), key=_rank_key)[:3]] if not rec else [],
        "notes": notes,
        "access": _access_note(sc),
    }
    ids = [a.get("supplier_id") or a.get("lane") for p in plans.values() for a in p["actions"]]
    ids += [x["record_id"] for x in xfer_info.values()]  # the source inventory behind each transfer limit
    out = envelope("evaluate_options", data, issues, [i for i in ids if i] + base["at_risk_orders"])
    if notes:
        out["status"] = "partial"
    return out
