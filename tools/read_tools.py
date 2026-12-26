"""Read tools. Each returns rows from one source with record IDs for citation, plus any data issues.

These only read and derive simple fields (need-by, requirements, delay hours). Impact and option
calculations live in tools/impact.py and tools/options.py.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from data_access import DataIssue, Scenario, record_id

from .common import envelope, hours, iso, unavailable


def bom_map(sc: Scenario) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for b in sc.table("bom").rows:
        out.setdefault(b.product, {})[b.part] = b.qty_per_unit
    return out


def get_orders(sc: Scenario, site: str | None = None, include_out_of_window: bool = False) -> dict[str, Any]:
    """Customer orders due in the planning window (as_of, as_of + horizon], with need-by time and input needs."""
    orders, bom = sc.table("orders"), sc.table("bom")
    if err := unavailable("get_orders", orders, bom):
        return err
    lead = timedelta(hours=sc.meta.policy.production_lead_hours)
    boms = bom_map(sc)
    issues = list(orders.issues) + list(bom.issues)
    rows, ids = [], []
    for o in sorted(orders.rows, key=lambda o: (o.priority, o.due_at, o.order_id)):
        in_window = sc.as_of < o.due_at <= sc.window_end
        if (site and o.site != site) or (not in_window and not include_out_of_window):
            continue
        if o.product not in boms:
            issues.append(DataIssue("MISSING_SOURCE", "bom.csv", f"no BOM for product {o.product}", (o.order_id,)))
        rows.append({
            "order_id": o.order_id, "customer": o.customer, "site": o.site, "product": o.product,
            "qty": o.qty, "priority": o.priority, "due_at": iso(o.due_at), "need_by": iso(o.due_at - lead),
            "in_window": in_window,
            "requirements": {p: q * o.qty for p, q in boms.get(o.product, {}).items()},
        })
        ids.append(o.order_id)
    data = {"as_of": iso(sc.as_of), "window_end": iso(sc.window_end),
            "horizon_hours": sc.meta.policy.horizon_hours, "orders": rows}
    return envelope("get_orders", data, issues, ids)


def get_inventory(sc: Scenario, site: str | None = None, part: str | None = None) -> dict[str, Any]:
    """On-hand stock and safety stock by site and part."""
    inv = sc.table("inventory")
    if err := unavailable("get_inventory", inv):
        return err
    rows = [r for r in inv.rows if (not site or r.site == site) and (not part or r.part == part)]
    data = [r.model_dump() for r in sorted(rows, key=lambda r: (r.site, r.part))]
    return envelope("get_inventory", data, inv.issues, [r.record_id for r in rows])


def get_shipments(sc: Scenario, part: str | None = None, site: str | None = None,
                  status: str | None = None) -> dict[str, Any]:
    """Inbound shipments with effective ETA (revised if present) and delay hours versus the original ETA."""
    shp = sc.table("shipments")
    if err := unavailable("get_shipments", shp):
        return err

    def keep(s) -> bool:
        return (not part or s.part == part) and (not site or s.dest_site == site) and (not status or s.status == status)

    def row(s) -> dict[str, Any]:
        return {
            "shipment_id": s.shipment_id, "supplier_id": s.supplier_id, "part": s.part, "dest_site": s.dest_site,
            "qty": s.qty, "status": s.status, "original_eta": iso(s.original_eta), "revised_eta": iso(s.revised_eta),
            "effective_eta": iso(s.effective_eta), "delay_hours": hours(s.effective_eta - s.original_eta),
        }

    rows = [row(s) for s in sorted(shp.rows, key=lambda s: s.effective_eta) if keep(s)]
    conflicted = [{"key": list(k), "candidates": [row(s) for s in v]}
                  for k, v in shp.conflicts.items() if keep(v[0])]
    conflicted_ids = {c["key"][0] for c in conflicted}
    issues = [i for i in shp.issues if i.code != "CONFLICT" or i.record_ids[0] in conflicted_ids]
    ids = [r["shipment_id"] for r in rows] + sorted(conflicted_ids)
    return envelope("get_shipments", {"shipments": rows, "conflicting_records": conflicted}, issues, ids)


def get_capacity(sc: Scenario, site: str | None = None, date_from: str | None = None,
                 date_to: str | None = None) -> dict[str, Any]:
    """Finished units each site can produce per calendar date (UTC)."""
    cap = sc.table("capacity")
    if err := unavailable("get_capacity", cap):
        return err
    d0 = date.fromisoformat(date_from) if date_from else None
    d1 = date.fromisoformat(date_to) if date_to else None
    rows = [r for r in cap.rows if (not site or r.site == site)
            and (not d0 or r.date >= d0) and (not d1 or r.date <= d1)]
    data = [{**r.model_dump(), "date": iso(r.date)} for r in sorted(rows, key=lambda r: (r.site, r.date))]
    return envelope("get_capacity", data, cap.issues, [r.record_id for r in rows])


def get_alternate_suppliers(sc: Scenario, part: str) -> dict[str, Any]:
    """Alternate suppliers for a part: unit cost, MOQ, lead time and arrival if ordered now. Also the primary's cost."""
    sup = sc.table("suppliers")
    if err := unavailable("get_alternate_suppliers", sup):
        return err
    for_part = [s for s in sup.rows if s.part == part]
    primary = next((s for s in for_part if s.role == "PRIMARY"), None)
    rows = [{
        **s.model_dump(),
        "arrives_if_ordered_now": iso(sc.as_of + timedelta(hours=s.lead_time_hours)),
        "premium_per_unit_vs_primary": round(s.unit_cost - primary.unit_cost, 2) if primary else None,
    } for s in sorted(for_part, key=lambda s: s.lead_time_hours) if s.role == "ALTERNATE"]
    data = {"part": part, "primary_unit_cost": primary.unit_cost if primary else None, "alternates": rows}
    return envelope("get_alternate_suppliers", data, sup.issues, [record_id(s) for s in for_part])
