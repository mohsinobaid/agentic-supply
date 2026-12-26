"""Scoring helpers: parse the agent's answer, check it against tool outputs and known answers.

Unsupported-claim check (deterministic, no LLM judge): every number and record ID in the final answer must be
traceable to a tool output from the same run. Numbers that are not are counted as unsupported claims.
"""
from __future__ import annotations

import json
import re
from typing import Any, Iterable

ID_RE = re.compile(r"\b(?:[A-Z]{1,6}_)?[A-Z]{1,6}-[A-Z0-9]+(?:-[A-Z0-9]+)*\b")
ORDER_RE = re.compile(r"\b(?:SO|NO)-\d{4}\b")
NUM_RE = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")
SMALL_COUNT = 10  # small integers are counts or list numbering ("three orders", "1.")


# ---- what the agent said -------------------------------------------------------------------------------------
def at_risk_section(answer: str) -> str:
    """Text of the 'At-risk orders' section (up to the next numbered/heading section)."""
    # Only a heading-like line counts: "## At-risk orders", "**2. At-risk orders**", "2. At-risk orders".
    m = re.search(r"^[ \t]*(?:#{1,6}[ \t]*)?(?:\*\*)?[ \t]*(?:\d+\.[ \t]*)?(?:\*\*)?[ \t]*at[- ]risk orders",
                  answer, re.I | re.M)
    if not m:
        return ""
    rest = answer[m.end():]
    end = re.search(r"\n\s*(?:#{1,6}\s|\*\*\s*\d+\.|\d+\.\s+\*\*|\*\*options|\**\s*unresolved orders)", rest, re.I)
    return rest[: end.start()] if end else rest


def claimed_at_risk(answer: str) -> set[str]:
    """Order IDs in the first column of the at-risk table."""
    ids = set()
    for line in at_risk_section(answer).splitlines():
        if line.strip().startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            m = ORDER_RE.search(cells[0]) if cells else None
            if m:
                ids.add(m.group(0))
    return ids


# ---- what the tools said -------------------------------------------------------------------------------------
def _walk(x: Any) -> Iterable[Any]:
    if isinstance(x, dict):
        for k, v in x.items():
            yield k
            yield from _walk(v)
    elif isinstance(x, list):
        for v in x:
            yield from _walk(v)
    else:
        yield x


def tool_evidence(outputs: list[Any]) -> tuple[set[float], str]:
    """All numbers (values and digit groups inside strings such as dates and IDs) and the raw text of the
    tool outputs of one run."""
    nums: set[float] = set()
    for out in outputs:
        for v in _walk(out):
            if isinstance(v, bool) or v is None:
                continue
            if isinstance(v, (int, float)):
                nums.add(abs(float(v)))
            elif isinstance(v, str):
                for g in re.findall(r"\d+(?:\.\d+)?", v):
                    nums.add(float(g))
    return nums, json.dumps(outputs, default=str)


def unsupported_claims(answer: str, outputs: list[Any]) -> dict[str, list[str]]:
    nums, text = tool_evidence(outputs)
    ids = sorted({i for i in ID_RE.findall(answer) if i not in text})
    stripped = ID_RE.sub(" ", answer)
    stripped = re.sub(r"\b(?:P|HC)\d+\b", " ", stripped)
    bad_nums = []
    for tok in NUM_RE.findall(stripped):
        v = float(tok.replace(",", ""))
        if v <= SMALL_COUNT or v in nums:
            continue
        bad_nums.append(tok)
    return {"numbers": bad_nums, "ids": ids}


# ---- deterministic calculation accuracy ----------------------------------------------------------------------
def calculation_checks(impact: dict[str, Any], options: dict[str, Any], expected: dict[str, Any]) -> list[tuple]:
    """(label, expected, actual) for every known-answer field."""
    checks: list[tuple] = []
    e_imp, a_imp = expected["impact"], impact.get("data") or {}
    checks.append(("impact.at_risk_orders", sorted(e_imp["at_risk_orders"]), sorted(a_imp.get("at_risk_orders", []))))
    if "unresolved_orders" in e_imp:
        checks.append(("impact.unresolved_orders", sorted(e_imp["unresolved_orders"]),
                       sorted(a_imp.get("unresolved_orders", []))))
    for oid, e in e_imp.get("orders", {}).items():
        a = (a_imp.get("orders") or {}).get(oid, {})
        part = (a.get("parts") or {}).get(e["part"], {})
        for f in ("required_units", "allocated_on_time", "shortage_units"):
            checks.append((f"{oid}.{f}", e[f], part.get(f)))
        for f in ("need_by", "fg_units_short", "projected_ready", "delay_hours", "capacity_shortfall_fg",
                  "capacity_delay_hours"):
            if f in e:
                checks.append((f"{oid}.{f}", e[f], a.get(f)))
    for k, v in e_imp.get("totals", {}).items():
        checks.append((f"totals.{k}", v, (a_imp.get("totals") or {}).get(k)))
    if "capacity_shortfalls" in e_imp:
        checks.append(("capacity_shortfalls", e_imp["capacity_shortfalls"], a_imp.get("capacity_shortfalls")))

    e_opt, a_opt = expected["options"], options.get("data") or {}
    checks.append(("options.recommended", e_opt["recommended"], a_opt.get("recommended")))
    if e_opt.get("runner_up"):
        checks.append(("options.runner_up", e_opt["runner_up"], a_opt.get("runner_up")))
    for name, e in e_opt.get("plans", {}).items():
        a = (a_opt.get("plans") or {}).get(name, {})
        for f in ("cost", "late_orders", "feasible", "violations"):
            checks.append((f"plan[{name}].{f}", e[f], a.get(f)))
    if "transferable" in expected:
        # Compare the figures only; record_id is a citation, not a calculated value.
        figures = {k: {f: v for f, v in x.items() if f != "record_id"}
                   for k, x in (a_opt.get("transferable") or {}).items()}
        checks.append(("transferable", expected["transferable"], figures))
    return checks
