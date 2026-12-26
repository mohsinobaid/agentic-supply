"""Shared helpers: one JSON envelope for every tool result, so the agent and the trace see the same shape."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Iterable

from data_access import DataIssue, TableResult


INFO_CODES = {"DUPLICATE", "ACCESS_SCOPED"}


def iso(v: datetime | date | None) -> str | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%dT%H:%M:%SZ")
    return v.isoformat()


def hours(td: timedelta) -> float:
    h = td.total_seconds() / 3600
    return int(h) if h == int(h) else round(h, 2)


def envelope(tool: str, data: Any, issues: Iterable[DataIssue] = (), record_ids: Iterable[str] = (),
             blocked: bool = False) -> dict[str, Any]:
    """status: ok (clean), partial (data returned but some issues), error (nothing usable returned)."""
    issues = list(issues)
    # DUPLICATE (identical rows merged) and ACCESS_SCOPED (rows outside the user's sites) are informational:
    # the data returned is complete for what this user may see.
    status = "error" if blocked else ("partial" if any(i.code not in INFO_CODES for i in issues) else "ok")
    return {
        "tool": tool,
        "status": status,
        "data": data,
        "issues": [i.to_dict() for i in issues],
        "record_ids": sorted(set(record_ids)),
    }


def unavailable(tool: str, *tables: TableResult) -> dict[str, Any] | None:
    """If any required table could not be loaded, return the error envelope (no data, no guesses)."""
    missing = [t for t in tables if not t.available]
    if not missing:
        return None
    return envelope(tool, None, [i for t in missing for i in t.issues], blocked=True)
