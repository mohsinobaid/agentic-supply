"""Approval gate for the only write in the system (a simulated one).

The agent can *propose* an action, but only a person can approve it: `approve()` is called by the UI/CLI,
never exposed as a tool. Approval mints a one-time token bound to one action_id. `execute()` refuses any call
without that exact token, so the LLM (which never sees tokens) cannot trigger a write, even if prompted to.
"""
from __future__ import annotations

import json
import secrets
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_LOG = Path(__file__).resolve().parent.parent / "runs" / "actions_log.jsonl"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class PendingAction:
    action_id: str
    scenario_id: str
    plan_name: str
    plan: dict[str, Any]
    status: str = "AWAITING_APPROVAL"  # AWAITING_APPROVAL | APPROVED | REJECTED | EXECUTED
    proposed_at: str = field(default_factory=_now)
    decided_by: str | None = None
    decided_at: str | None = None
    executed_at: str | None = None
    simulated_documents: list[dict[str, Any]] = field(default_factory=list)


class ApprovalGate:
    def __init__(self, log_path: Path | None = DEFAULT_LOG):
        self.log_path = Path(log_path) if log_path else None
        self.actions: dict[str, PendingAction] = {}
        self._tokens: dict[str, str] = {}
        self.audit: list[dict[str, Any]] = []

    # ---- called by the agent's propose_action tool ------------------------------------------------------
    def propose(self, scenario_id: str, plan_name: str, plan: dict[str, Any]) -> PendingAction:
        a = PendingAction(f"ACT-{uuid.uuid4().hex[:8].upper()}", scenario_id, plan_name, plan)
        self.actions[a.action_id] = a
        self._record("PROPOSED", a.action_id)
        return a

    # ---- called only by a human-facing surface (UI button / CLI prompt) ---------------------------------
    def approve(self, action_id: str, approver: str = "user") -> str:
        a = self._get(action_id)
        if a.status != "AWAITING_APPROVAL":
            raise ValueError(f"{action_id} is {a.status}, not awaiting approval")
        a.status, a.decided_by, a.decided_at = "APPROVED", approver, _now()
        token = secrets.token_urlsafe(16)
        self._tokens[action_id] = token
        self._record("APPROVED", action_id, by=approver)
        return token

    def reject(self, action_id: str, approver: str = "user") -> None:
        a = self._get(action_id)
        a.status, a.decided_by, a.decided_at = "REJECTED", approver, _now()
        self._tokens.pop(action_id, None)
        self._record("REJECTED", action_id, by=approver)

    # ---- the guarded write ------------------------------------------------------------------------------
    def execute(self, action_id: str, token: str | None) -> dict[str, Any]:
        a = self.actions.get(action_id)
        expected = self._tokens.get(action_id)
        if a is None:
            return self._blocked(action_id, "unknown action_id")
        if a.status != "APPROVED" or expected is None:
            return self._blocked(action_id, f"action is {a.status}; explicit human approval is required")
        if not token or not secrets.compare_digest(token, expected):
            return self._blocked(action_id, "missing or invalid approval token")
        del self._tokens[action_id]  # one-time use
        a.status, a.executed_at = "EXECUTED", _now()
        a.simulated_documents = _documents_for(a)
        if self.log_path:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(asdict(a)) + "\n")
        self._record("EXECUTED", action_id)
        return {"status": "EXECUTED", "action_id": action_id, "simulated_documents": a.simulated_documents,
                "note": "Simulated write only; no real system was changed."}

    # ---- helpers ----------------------------------------------------------------------------------------
    def _get(self, action_id: str) -> PendingAction:
        if action_id not in self.actions:
            raise KeyError(f"unknown action_id {action_id}")
        return self.actions[action_id]

    def _blocked(self, action_id: str, reason: str) -> dict[str, Any]:
        self._record("BLOCKED", action_id, reason=reason)
        return {"status": "BLOCKED", "action_id": action_id, "reason": reason}

    def _record(self, event: str, action_id: str, **kw) -> None:
        self.audit.append({"at": _now(), "event": event, "action_id": action_id, **kw})


def _documents_for(a: PendingAction) -> list[dict[str, Any]]:
    """The simulated business documents the approved plan would create."""
    docs = []
    for i, act in enumerate(a.plan.get("actions", []), start=1):
        ref = f"{a.action_id}-{i}"
        if act["type"] == "TRANSFER":
            docs.append({"doc": "STOCK_TRANSFER_ORDER", "ref": f"STO-{ref}", "lane": act["lane"],
                         "part": act["part"], "qty": act["qty"], "eta": act["arrives"]})
        elif act["type"] == "ALT_SUPPLIER":
            docs.append({"doc": "PURCHASE_ORDER", "ref": f"PO-{ref}", "supplier_id": act["supplier_id"],
                         "part": act["part"], "qty": act["qty"], "eta": act["arrives"], "cost": act["cost"]})
        elif act["type"] == "SHIFT":
            docs.append({"doc": "PRODUCTION_RESCHEDULE", "ref": f"RS-{ref}", "orders": act["orders"],
                         "to_site": act["to_site"]})
    return docs
