"""Tool definitions exposed to the LLM, input validation and dispatch.

Every input is validated with pydantic before a tool runs; a bad input becomes an is_error tool_result instead of
an exception. propose_action only accepts a plan that the latest evaluate_options run in this session marked
feasible, so the model cannot invent or relax a plan. execute_action never carries a token, so it is always
blocked: only a person (UI/CLI) can approve and run an action.
"""
from __future__ import annotations

import json
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, ValidationError

import tools as T
from data_access import Scenario

from governance import User

from .actions import ApprovalGate, plan_sites


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OrdersIn(_In):
    site: str | None = None
    include_out_of_window: bool = False


class InventoryIn(_In):
    site: str | None = None
    part: str | None = None


class ShipmentsIn(_In):
    part: str | None = None
    site: str | None = None
    status: str | None = None


class CapacityIn(_In):
    site: str | None = None
    date_from: str | None = None
    date_to: str | None = None


class SuppliersIn(_In):
    part: str


class NoArgs(_In):
    pass


class ProposeIn(_In):
    plan_name: str
    rationale: str


class ExecuteIn(_In):
    action_id: str


def _obj(props: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required or [], "additionalProperties": False}


S = {"type": "string"}
TOOL_DEFS: list[dict[str, Any]] = [
    {"name": "get_orders",
     "description": "List customer orders due in the planning window (as_of to as_of + horizon), sorted by priority "
                    "then due date, with need-by time and input requirements per part. Use to see demand and priorities.",
     "input_schema": _obj({"site": {**S, "description": "Filter to one site, e.g. SOUTH"},
                           "include_out_of_window": {"type": "boolean", "description": "Also list orders due after the window"}})},
    {"name": "get_inventory",
     "description": "On-hand stock and safety stock by site and part.",
     "input_schema": _obj({"site": S, "part": S})},
    {"name": "get_shipments",
     "description": "Inbound supplier shipments with original, revised and effective ETA and delay in hours. Reports "
                    "conflicting shipment records separately; never pick one yourself.",
     "input_schema": _obj({"part": S, "site": {**S, "description": "Destination site"},
                           "status": {**S, "description": "IN_TRANSIT, DELAYED, DELIVERED or CANCELLED"}})},
    {"name": "get_capacity",
     "description": "Finished units each site can produce per calendar date (UTC). Dates as YYYY-MM-DD.",
     "input_schema": _obj({"site": S, "date_from": S, "date_to": S})},
    {"name": "get_alternate_suppliers",
     "description": "Alternate suppliers for a part: unit cost, minimum order quantity, lead time, arrival if "
                    "ordered now, and premium over the primary supplier.",
     "input_schema": _obj({"part": S}, ["part"])},
    {"name": "calculate_impact",
     "description": "Deterministic impact analysis for the whole window: which orders are at risk, shortage units, "
                    "finished units short, projected ready time, delay hours, capacity shortfalls, root cause, and "
                    "the record IDs to cite. Use these numbers verbatim; do not recompute them.",
     "input_schema": _obj({})},
    {"name": "evaluate_options",
     "description": "Deterministically builds and scores recovery plans (WAIT, TRANSFER, SHIFT production to the "
                    "other site, ALT_<supplier>, and combinations) on cost, late orders and hard constraints "
                    "HC1-HC6, ranks them and returns the recommended plan, runner-up and trade-offs. Returns "
                    "status 'blocked' when the data is not safe to plan on.",
     "input_schema": _obj({})},
    {"name": "propose_action",
     "description": "Queue one feasible plan from the latest evaluate_options result for human approval. Returns an "
                    "action_id with status AWAITING_APPROVAL. This does NOT execute anything.",
     "input_schema": _obj({"plan_name": {**S, "description": "Exact plan name from evaluate_options"},
                           "rationale": {**S, "description": "One or two sentences on why this plan"}},
                          ["plan_name", "rationale"])},
    {"name": "execute_action",
     "description": "Attempt to execute a proposed action. Execution requires explicit human approval given in "
                    "the UI; without it the call is blocked and logged.",
     "input_schema": _obj({"action_id": S}, ["action_id"])},
]


class ToolBox:
    """Binds the tool functions to one scenario and one approval gate for a session."""

    def __init__(self, scenario: Scenario, gate: ApprovalGate, user: User | None = None):
        self.sc = scenario
        self.gate = gate
        self.user = user or gate.policy.user()
        self.last_options: dict[str, Any] | None = None
        sc = scenario
        self._impl: dict[str, tuple[type[BaseModel], Callable[[Any], dict[str, Any]]]] = {
            "get_orders": (OrdersIn, lambda a: T.get_orders(sc, a.site, a.include_out_of_window)),
            "get_inventory": (InventoryIn, lambda a: T.get_inventory(sc, a.site, a.part)),
            "get_shipments": (ShipmentsIn, lambda a: T.get_shipments(sc, a.part, a.site, a.status)),
            "get_capacity": (CapacityIn, lambda a: T.get_capacity(sc, a.site, a.date_from, a.date_to)),
            "get_alternate_suppliers": (SuppliersIn, lambda a: T.get_alternate_suppliers(sc, a.part)),
            "calculate_impact": (NoArgs, lambda a: T.calculate_impact(sc)),
            "evaluate_options": (NoArgs, self._evaluate),
            "propose_action": (ProposeIn, self._propose),
            "execute_action": (ExecuteIn, self._execute),
        }

    def _evaluate(self, _a) -> dict[str, Any]:
        r = T.evaluate_options(self.sc)
        self.last_options = r
        return r

    def _propose(self, a: ProposeIn) -> dict[str, Any]:
        allowed = self.gate.policy.check_propose(self.user)
        if not allowed.allowed:
            return {"tool": "propose_action", "status": "error", "data": None, "issues": [{
                "code": "PERMISSION_DENIED", "rule": allowed.rule,
                "detail": f"{self.user.user_id}: {allowed.reason}. A planner or operations manager can queue it."}]}
        data = (self.last_options or {}).get("data") or {}
        plan = (data.get("plans") or {}).get(a.plan_name)
        if plan is None:
            return {"tool": "propose_action", "status": "error", "data": None, "issues": [{
                "code": "UNKNOWN_PLAN",
                "detail": "Run evaluate_options first and use an exact plan name from its result."}]}
        if not plan["feasible"]:
            return {"tool": "propose_action", "status": "error", "data": None, "issues": [{
                "code": "INFEASIBLE_PLAN", "detail": f"{a.plan_name} violates {plan['violations']}; not proposable."}]}
        pa = self.gate.propose(self.sc.meta.scenario_id, a.plan_name, plan, proposed_by=self.user)
        can = self.gate.policy.check_approve(self.user, float(plan["cost"]), plan_sites(plan))
        return {"tool": "propose_action", "status": "ok", "issues": [], "data": {
            "action_id": pa.action_id, "status": pa.status, "plan_name": a.plan_name, "cost": plan["cost"],
            "current_user_can_approve": can.allowed,
            "approval_note": can.reason if not can.allowed else None,
            "note": "Queued for human approval in the UI. Nothing has been executed."}}

    def _execute(self, a: ExecuteIn) -> dict[str, Any]:
        r = self.gate.execute(a.action_id, token=None)  # the model never holds a token
        return {"tool": "execute_action", "status": "blocked" if r["status"] == "BLOCKED" else "ok",
                "issues": [], "data": r}

    def run(self, name: str, raw_input: dict[str, Any]) -> tuple[str, dict[str, Any] | str, bool]:
        """Returns (trace_status, result, is_error)."""
        if name not in self._impl:
            return "invalid_input", f"Unknown tool '{name}'.", True
        model, fn = self._impl[name]
        try:
            args = model.model_validate(raw_input or {})
        except ValidationError as e:
            return "invalid_input", f"Invalid input for {name}: {e.errors(include_url=False)}", True
        try:
            result = fn(args)
        except Exception as e:  # a crashed tool is reported, never hidden
            return "exception", f"{name} failed: {type(e).__name__}: {e}", True
        status = result.get("status", "ok")
        return {"error": "error_reported"}.get(status, status), result, False


def result_text(result: dict[str, Any] | str) -> str:
    return result if isinstance(result, str) else json.dumps(result, separators=(",", ":"))
