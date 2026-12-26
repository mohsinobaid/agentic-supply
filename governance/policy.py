"""Permission policy: site scope, who may queue actions, and who may approve them up to what cost.

The policy is data (policy.json), and it is enforced in code at three points, never by the prompt:
  1. Data access: Scenario(scope=user.sites) drops out-of-scope rows as tables load, so the engine, the
     tools and the model only ever see records the user is allowed to see.
  2. propose_action: refused for users without can_propose.
  3. ApprovalGate.approve: refused unless the approver can_approve and the plan cost is within their limit.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

POLICY_FILE = Path(__file__).resolve().parent / "policy.json"


@dataclass(frozen=True)
class User:
    user_id: str
    display_name: str
    role: str
    sites: frozenset[str]
    can_propose: bool
    can_approve: bool
    approval_limit: float | None  # None = no limit

    def describe(self) -> dict:
        return {"user_id": self.user_id, "role": self.role, "sites": sorted(self.sites),
                "can_propose": self.can_propose, "can_approve": self.can_approve,
                "approval_limit": self.approval_limit}


@dataclass(frozen=True)
class AccessDecision:
    allowed: bool
    rule: str      # which policy rule decided it, for the audit log
    reason: str


@dataclass(frozen=True)
class Policy:
    users: dict[str, User]
    default_user_id: str

    def user(self, user_id: str | None = None) -> User:
        uid = user_id or self.default_user_id
        if uid not in self.users:
            raise KeyError(f"unknown user '{uid}'")
        return self.users[uid]

    @staticmethod
    def check_propose(user: User) -> AccessDecision:
        if user.can_propose:
            return AccessDecision(True, "ROLE_CAN_PROPOSE", f"role {user.role} may queue actions")
        return AccessDecision(False, "ROLE_CANNOT_PROPOSE", f"role {user.role} may not queue actions")

    @staticmethod
    def check_approve(user: User, cost: float, sites: set[str] | None = None) -> AccessDecision:
        if not user.can_approve:
            return AccessDecision(False, "ROLE_CANNOT_APPROVE", f"role {user.role} may not approve actions")
        outside = sorted((sites or set()) - user.sites)
        if outside:
            return AccessDecision(False, "SITE_OUT_OF_SCOPE",
                                  f"the plan touches {', '.join(outside)}, outside {user.user_id}'s sites")
        if user.approval_limit is not None and cost > user.approval_limit:
            return AccessDecision(False, "OVER_APPROVAL_LIMIT",
                                  f"cost {cost:g} exceeds {user.user_id}'s approval limit {user.approval_limit:g}; "
                                  "escalate to a user with a higher limit")
        limit = "no limit" if user.approval_limit is None else f"limit {user.approval_limit:g}"
        return AccessDecision(True, "WITHIN_APPROVAL_LIMIT", f"role {user.role}, {limit}")


def load_policy(path: Path | None = None) -> Policy:
    raw = json.loads(Path(path or POLICY_FILE).read_text(encoding="utf-8"))
    users = {uid: User(uid, u["display_name"], u["role"], frozenset(u["sites"]), bool(u["can_propose"]),
                       bool(u["can_approve"]), u.get("approval_limit"))
             for uid, u in raw["users"].items()}
    if raw["default_user"] not in users:
        raise ValueError("default_user is not defined in the policy")
    return Policy(users, raw["default_user"])
