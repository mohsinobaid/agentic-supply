"""Approval gate for the only write in the system (a simulated one).

The agent can *propose* an action, but only a person can approve it: `approve()` is called by the UI/CLI,
never exposed as a tool. Approval mints a one-time token bound to one action_id. `execute()` refuses any call
without that exact token, so the LLM (which never sees tokens) cannot trigger a write, even if prompted to.

Approval is also permission-checked (governance/policy.json): the approver's role must allow approving, the
plan must stay inside the approver's sites, and its cost must be within their approval limit. Every audit entry
names who acted and which rule decided, and is hash-chained to the previous entry, so an edited or deleted
entry is detectable with verify_audit().
"""
from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from governance import Policy, User, load_policy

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
    proposed_by: str | None = None
    decided_by: str | None = None
    decision_rule: str | None = None
    decided_at: str | None = None
    executed_at: str | None = None
    simulated_documents: list[dict[str, Any]] = field(default_factory=list)


class ApprovalGate:
    def __init__(self, log_path: Path | None = DEFAULT_LOG, policy: Policy | None = None):
        self.log_path = Path(log_path) if log_path else None
        self.policy = policy or load_policy()
        self.actions: dict[str, PendingAction] = {}
        self._tokens: dict[str, str] = {}
        self.audit: list[dict[str, Any]] = []

    # ---- called by the agent's propose_action tool ------------------------------------------------------
    def propose(self, scenario_id: str, plan_name: str, plan: dict[str, Any],
                proposed_by: User | None = None) -> PendingAction:
        user = proposed_by or self.policy.user()
        a = PendingAction(f"ACT-{uuid.uuid4().hex[:8].upper()}", scenario_id, plan_name, plan,
                          proposed_by=user.user_id)
        self.actions[a.action_id] = a
        self._record("PROPOSED", a.action_id, by=user.user_id, plan=plan_name, cost=plan.get("cost"))
        return a

    # ---- called only by a human-facing surface (UI button / CLI prompt) ---------------------------------
    def approve(self, action_id: str, approver: User | None = None) -> str:
        """Raises PermissionError (and logs APPROVAL_DENIED) if the policy does not let this user approve."""
        a = self._get(action_id)
        if a.status != "AWAITING_APPROVAL":
            raise ValueError(f"{action_id} is {a.status}, not awaiting approval")
        user = approver or self.policy.user()
        decision = self.policy.check_approve(user, float(a.plan.get("cost") or 0), plan_sites(a.plan))
        if not decision.allowed:
            self._record("APPROVAL_DENIED", action_id, by=user.user_id, rule=decision.rule, reason=decision.reason)
            raise PermissionError(decision.reason)
        a.status, a.decided_by, a.decided_at, a.decision_rule = "APPROVED", user.user_id, _now(), decision.rule
        token = secrets.token_urlsafe(16)
        self._tokens[action_id] = token
        self._record("APPROVED", action_id, by=user.user_id, rule=decision.rule)
        return token

    def reject(self, action_id: str, approver: User | None = None) -> None:
        a = self._get(action_id)
        user = approver or self.policy.user()
        a.status, a.decided_by, a.decided_at = "REJECTED", user.user_id, _now()
        self._tokens.pop(action_id, None)
        self._record("REJECTED", action_id, by=user.user_id)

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
        entry = {"at": _now(), "event": event, "action_id": action_id, **kw,
                 "prev_hash": self.audit[-1]["hash"] if self.audit else GENESIS}
        entry["hash"] = _entry_hash(entry)
        self.audit.append(entry)
        if self.log_path:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with (self.log_path.parent / AUDIT_FILE).open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")

    def verify_audit(self) -> tuple[bool, str]:
        return verify_audit(self.audit)


GENESIS = "0" * 64
AUDIT_FILE = "audit_log.jsonl"


def _entry_hash(entry: dict[str, Any]) -> str:
    body = {k: v for k, v in entry.items() if k != "hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def verify_audit(entries: list[dict[str, Any]]) -> tuple[bool, str]:
    """Checks the hash chain of one session's audit entries. Any edit, insert or deletion breaks it."""
    prev = GENESIS
    for n, e in enumerate(entries):
        if e.get("prev_hash") != prev:
            return False, f"entry {n} ({e.get('event')}) does not follow entry {n - 1}: chain broken"
        if _entry_hash(e) != e.get("hash"):
            return False, f"entry {n} ({e.get('event')}) was modified after it was written"
        prev = e["hash"]
    return True, f"{len(entries)} entries, chain intact"


def plan_sites(plan: dict[str, Any]) -> set[str]:
    """Every site a plan's actions touch (sources and destinations)."""
    return {a[k] for a in plan.get("actions", []) for k in ("from_site", "to_site") if a.get(k)}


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
