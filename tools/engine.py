"""Deterministic impact engine implementing docs/business_rules.md (R1-R7).

The engine works on a plain in-memory State so that option plans (tools/options.py) can apply actions to a copy
and re-run exactly the same calculation. No LLM is involved anywhere in this module.
"""
from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from data_access import Scenario

REQUIRED_TABLES = ("orders", "bom", "inventory", "shipments", "capacity")
DAY = timedelta(days=1)


@dataclass
class Lot:
    lot_id: str  # citation id: inventory record_id, shipment_id, supplier_id or TRANSFER:<lane>
    site: str
    part: str
    qty: int
    arrival: datetime
    kind: str  # on_hand | shipment | transfer | alt_supplier


@dataclass
class OrderState:
    order_id: str
    customer: str
    site: str
    product: str
    qty: int
    priority: int
    due_at: datetime
    need_by: datetime
    extra_transit_h: float = 0.0  # finished-goods transit after production (shifted orders)
    shifted_from: str | None = None

    @property
    def seq(self) -> tuple:
        return (self.priority, self.due_at, self.order_id)


@dataclass
class State:
    as_of: datetime
    window_end: datetime
    lead_h: float
    budget: float
    currency: str
    orders: list[OrderState]
    bom: dict[str, dict[str, int]]
    lots: list[Lot]
    capacity: dict[tuple[str, date], tuple[int, str]]  # (site, date) -> (units, record_id)
    inventory: dict[tuple[str, str], Any]  # (site, part) -> InventoryRecord
    delayed_shipments: dict[str, dict[str, Any]] = field(default_factory=dict)

    def in_window(self, o: OrderState) -> bool:
        return self.as_of < o.due_at <= self.window_end

    def window_orders(self) -> list[OrderState]:
        return sorted((o for o in self.orders if self.in_window(o)), key=lambda o: o.seq)

    def clone(self) -> "State":
        return copy.deepcopy(self)


def build_state(sc: Scenario, choice: dict[str, dict[tuple, Any]] | None = None,
                use_original_eta: bool = False) -> State:
    """Build a State from clean rows plus, for conflicting keys, the candidate rows chosen in `choice`."""
    choice = choice or {}

    def rows(name: str) -> list[Any]:
        return list(sc.table(name).rows) + list(choice.get(name, {}).values())

    lead_h = sc.meta.policy.production_lead_hours
    lead = timedelta(hours=lead_h)
    orders = [OrderState(o.order_id, o.customer, o.site, o.product, o.qty, o.priority, o.due_at, o.due_at - lead)
              for o in rows("orders")]
    bom: dict[str, dict[str, int]] = {}
    for b in rows("bom"):
        bom.setdefault(b.product, {})[b.part] = b.qty_per_unit
    inventory = {(r.site, r.part): r for r in rows("inventory")}
    lots = [Lot(r.record_id, r.site, r.part, r.on_hand, sc.as_of, "on_hand") for r in inventory.values()]
    delayed = {}
    for s in rows("shipments"):
        if s.status in ("CANCELLED", "DELIVERED"):
            continue
        eta = s.original_eta if use_original_eta else s.effective_eta
        lots.append(Lot(s.shipment_id, s.dest_site, s.part, s.qty, eta, "shipment"))
        if s.effective_eta > s.original_eta:
            delayed[s.shipment_id] = {"site": s.dest_site, "part": s.part,
                                      "delay_hours": _hours(s.effective_eta - s.original_eta)}
    capacity = {(c.site, c.date): (c.capacity_units, c.record_id) for c in rows("capacity")}
    return State(sc.as_of, sc.window_end, lead_h, sc.meta.policy.expedite_budget, sc.meta.policy.currency,
                 orders, bom, lots, capacity, inventory, delayed)


def _hours(td: timedelta) -> float:
    h = td.total_seconds() / 3600
    return int(h) if h == int(h) else round(h, 2)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def window_requirements(st: State, site: str, part: str) -> int:
    return sum(st.bom.get(o.product, {}).get(part, 0) * o.qty for o in st.window_orders() if o.site == site)


def transferable(st: State, site: str, part: str) -> dict[str, Any]:
    """R8: stock a site can give away without hurting its own in-window orders or its safety stock."""
    inv = st.inventory.get((site, part))
    on_hand = inv.on_hand if inv else 0
    safety = inv.safety_stock if inv else 0
    commit = window_requirements(st, site, part)
    return {"record_id": inv.record_id if inv else None, "on_hand": on_hand, "in_window_commitments": commit,
            "safety_stock": safety, "transferable": max(0, on_hand - commit - safety)}


def run_impact(st: State) -> dict[str, Any]:
    """R1-R7. Returns per-order results, capacity shortfalls, totals and issues (all JSON-ready)."""
    lead = timedelta(hours=st.lead_h)
    seq = st.window_orders()
    remaining = [lot.qty for lot in st.lots]
    issues: list[dict[str, Any]] = []
    res: dict[str, dict[str, Any]] = {}

    # ---- R3 material allocation, pass 1: on-time stock, latest-arriving lot first ----
    for o in seq:
        r = res[o.order_id] = {"order_id": o.order_id, "customer": o.customer, "priority": o.priority,
                               "site": o.site, "product": o.product, "qty": o.qty,
                               "due_at": _iso(o.due_at), "need_by": _iso(o.need_by), "parts": {},
                               "citations": [o.order_id]}
        if o.shifted_from:
            r["shifted_from"] = o.shifted_from
        if o.product not in st.bom:
            issues.append({"code": "MISSING_SOURCE", "source": "bom.csv",
                           "detail": f"no BOM for {o.product}", "record_ids": [o.order_id]})
            r["unknown"] = True
            continue
        for part, per_unit in st.bom[o.product].items():
            need = per_unit * o.qty
            cands = sorted((i for i, lot in enumerate(st.lots) if lot.site == o.site and lot.part == part
                            and lot.arrival <= o.need_by and remaining[i] > 0),
                           key=lambda i: (st.lots[i].arrival, st.lots[i].lot_id), reverse=True)
            filled, used = 0, []
            for i in cands:
                if filled >= need:
                    break
                take = min(remaining[i], need - filled)
                remaining[i] -= take
                filled += take
                used.append({"lot": st.lots[i].lot_id, "qty": take, "arrives": _iso(st.lots[i].arrival)})
            r["parts"][part] = {"per_unit": per_unit, "required_units": need, "allocated_on_time": filled,
                                "shortage_units": need - filled, "on_time_lots": used, "late_lots": []}

    # ---- R6 pass 2: short orders completed from later lots, earliest first ----
    for o in seq:
        r = res[o.order_id]
        ready: datetime | None = None
        unknown = r.get("unknown", False)
        for part, p in r["parts"].items():
            left = p["shortage_units"]
            if left <= 0:
                continue
            cands = sorted((i for i, lot in enumerate(st.lots) if lot.site == o.site and lot.part == part
                            and lot.arrival > o.need_by and remaining[i] > 0),
                           key=lambda i: (st.lots[i].arrival, st.lots[i].lot_id))
            last = None
            for i in cands:
                if left <= 0:
                    break
                take = min(remaining[i], left)
                remaining[i] -= take
                left -= take
                last = st.lots[i].arrival
                p["late_lots"].append({"lot": st.lots[i].lot_id, "qty": take, "arrives": _iso(last)})
            if left > 0:
                p["uncovered_units"] = left
                unknown = True
            elif last is not None:
                ready = last if ready is None or last > ready else ready
        mat_short = any(p["shortage_units"] > 0 for p in r["parts"].values())
        r["material_delay_hours"] = (None if unknown else
                                     _hours(ready + lead + timedelta(hours=o.extra_transit_h) - o.due_at)
                                     if mat_short else 0)
        if mat_short and not unknown:
            r["projected_ready"] = _iso(ready + lead + timedelta(hours=o.extra_transit_h))
        r["unknown"] = unknown

    # ---- R4 / R6b capacity per site and production date, rolling unmet units forward ----
    shortfalls: list[dict[str, Any]] = []
    rolled: dict[str, int] = {}
    cap_unknown: set[str] = set()
    for site in sorted({o.site for o in seq}):
        prod: dict[date, list[OrderState]] = {}
        for o in seq:
            if o.site == site:
                prod.setdefault(o.need_by.date(), []).append(o)
        d, last_date = min(prod), max(prod)
        carry: list[tuple[OrderState, int, int]] = []
        while carry or d <= last_date:
            queue = sorted(carry + [(o, o.qty, 0) for o in prod.get(d, [])], key=lambda x: x[0].seq)
            carry = []
            if queue and (site, d) not in st.capacity:
                for o, _, _ in queue:
                    cap_unknown.add(o.order_id)
                issues.append({"code": "MISSING_SOURCE", "source": "capacity.csv",
                               "detail": f"no capacity record for {site} on {d.isoformat()}",
                               "record_ids": sorted({o.order_id for o, _, _ in queue})})
                d += DAY
                continue
            avail, cap_id = st.capacity.get((site, d), (0, None))
            for o, units, days in queue:
                take = min(avail, units)
                avail -= take
                left = units - take
                if days > 0 or left > 0:
                    res[o.order_id]["citations"].append(cap_id)
                if left > 0:
                    if days == 0:
                        shortfalls.append({"site": site, "date": d.isoformat(), "order_id": o.order_id,
                                           "fg_units": left, "citations": [cap_id]})
                        res[o.order_id]["capacity_shortfall_fg"] = left
                    carry.append((o, left, days + 1))
                elif days > 0:
                    rolled[o.order_id] = days
                    for s in shortfalls:
                        if s["order_id"] == o.order_id and "rolled_to" not in s:
                            s["rolled_to"] = d.isoformat()
                            s["citations"].append(cap_id)
            d += DAY

    # ---- R5 / R7 per-order verdicts ----
    at_risk, safe, unresolved = [], [], []
    for o in seq:
        r = res[o.order_id]
        cap_short = r.get("capacity_shortfall_fg", 0)
        mat_short = any(p["shortage_units"] > 0 for p in r["parts"].values())
        cap_delay = None if o.order_id in cap_unknown or (cap_short and o.order_id not in rolled) else \
            24 * rolled.get(o.order_id, 0)
        if cap_short:
            r["capacity_delay_hours"] = cap_delay
        if o.order_id in cap_unknown and not (mat_short or cap_short):
            unresolved.append(o.order_id)
            continue
        if not (mat_short or cap_short or r["unknown"]):
            safe.append(o.order_id)
            continue
        at_risk.append(o.order_id)
        delays = [r["material_delay_hours"], cap_delay if cap_short else 0]
        r["delay_hours"] = None if any(x is None for x in delays) else max(delays)
        r["fg_units_short"] = max([math.ceil(p["shortage_units"] / p["per_unit"]) for p in r["parts"].values()]
                                  + [cap_short])
        for part, p in r["parts"].items():
            if p["shortage_units"] > 0:
                inv = st.inventory.get((o.site, part))
                if inv:
                    r["citations"].append(inv.record_id)
        for p in r["parts"].values():
            r["citations"] += [u["lot"] for u in p["on_time_lots"] + p["late_lots"]]
        r["citations"] = list(dict.fromkeys(c for c in r["citations"] if c))

    shortage_by: dict[str, int] = {}
    for oid in at_risk:
        r = res[oid]
        for part, p in r["parts"].items():
            if p["shortage_units"] > 0:
                k = f"{r['site']}|{part}"
                shortage_by[k] = shortage_by.get(k, 0) + p["shortage_units"]
    delays = [res[o]["delay_hours"] for o in at_risk]
    root = sorted(sid for sid, d in st.delayed_shipments.items() if f"{d['site']}|{d['part']}" in shortage_by)
    return {
        "as_of": _iso(st.as_of), "window_end": _iso(st.window_end),
        "orders_in_window": [o.order_id for o in seq],
        "orders_out_of_window": sorted(o.order_id for o in st.orders if not st.in_window(o)),
        "at_risk_orders": at_risk, "not_at_risk_in_window": safe, "unresolved_orders": unresolved,
        "orders": {oid: res[oid] for oid in at_risk},
        "capacity_shortfalls": shortfalls,
        "root_cause": root,
        "totals": {
            "shortage_units_by_site_part": shortage_by,
            "fg_units_at_risk": sum(res[o]["fg_units_short"] for o in at_risk),
            "at_risk_p1_orders": sum(1 for o in at_risk if res[o]["priority"] == 1),
            "max_delay_hours": None if any(d is None for d in delays) else max(delays, default=0),
        },
        "issues": issues,
    }
