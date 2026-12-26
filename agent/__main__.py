"""Command-line runner.

    python -m agent --scenario baseline "Which orders are at risk in the next 72 hours?"
    python -m agent --scenario failure --trace "..."
    python -m agent --scenario baseline --fault suppliers=unavailable "..."
    python -m agent --scenario baseline --user south.planner "..."     # users: governance/policy.json

After the answer, any proposed action is shown and you are asked to approve it. Approval happens here, in a
human prompt, never inside the agent.
"""
from __future__ import annotations

import argparse
import json
import sys

from governance import load_policy

from .orchestrator import SupplyAgent


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m agent")
    p.add_argument("question", nargs="?", default="Which orders are at risk in the next 72 hours? Can we fulfil "
                   "them by transferring inventory, rescheduling work or using an alternate supplier?")
    p.add_argument("--scenario", default="baseline")
    p.add_argument("--fault", action="append", default=[], help="inject a fault, e.g. suppliers=unavailable")
    p.add_argument("--trace", action="store_true", help="print the full execution trace as JSON")
    p.add_argument("--no-approve-prompt", action="store_true", help="never ask to approve proposed actions")
    p.add_argument("--user", default=None, help="simulated signed-in user from governance/policy.json "
                   "(sets data scope and approval rights); default: the policy's default user")
    a = p.parse_args(argv)

    faults = dict(f.split("=", 1) for f in a.fault)
    user = load_policy().user(a.user)
    agent = SupplyAgent(a.scenario, faults=faults, user=user)
    res = agent.ask(a.question)
    print(res.answer)
    ok, total = res.trace.tool_success_rate()
    print(f"\n--- {len(res.trace.tool_calls)} tool calls ({ok}/{total} succeeded), stop={res.stop}, "
          f"{res.latency_ms / 1000:.1f}s ---")
    for e in res.trace.events:
        if e.kind in ("tool_call", "guardrail"):
            print(f"  [{e.step}] {e.kind:<9} {e.name:<24} {e.status:<15} {e.latency_ms:>8.1f} ms")
    if a.trace:
        print(res.trace.dumps())

    for action_id in res.pending_actions:
        pa = agent.gate.actions[action_id]
        print(f"\nProposed {action_id}: {pa.plan_name} (cost {pa.plan['cost']})")
        for act in pa.plan["actions"]:
            print("   ", json.dumps(act))
        if a.no_approve_prompt or not sys.stdin.isatty():
            print("   Not approved (no interactive approval). Blocked unless a person approves.")
            continue
        if input(f"Approve this action as {user.user_id}? [y/N] ").strip().lower() == "y":
            try:
                token = agent.gate.approve(action_id, approver=user)
            except PermissionError as e:
                print(f"Approval denied: {e}")
                continue
            print(json.dumps(agent.gate.execute(action_id, token), indent=2))
        else:
            agent.gate.reject(action_id, approver=user)
            print("Rejected. Nothing was executed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
