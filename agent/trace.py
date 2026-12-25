"""Execution trace: every LLM call, tool call and guardrail decision, with timing. The UI and eval read this."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any


@dataclass
class TraceEvent:
    step: int
    kind: str  # llm_call | tool_call | guardrail | error | final
    name: str
    status: str
    latency_ms: float = 0.0
    input: Any = None
    output: Any = None
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v not in (None, "")}


@dataclass
class Trace:
    events: list[TraceEvent] = field(default_factory=list)
    started: float = field(default_factory=time.perf_counter)

    def add(self, **kw) -> TraceEvent:
        ev = TraceEvent(**kw)
        self.events.append(ev)
        return ev

    @property
    def tool_calls(self) -> list[TraceEvent]:
        return [e for e in self.events if e.kind == "tool_call"]

    def tool_success_rate(self) -> tuple[int, int]:
        """(successful, attempted). Success = the tool ran and returned a valid result envelope. A tool that
        correctly reports missing data still counts as a successful call; crashes and bad inputs do not."""
        calls = self.tool_calls
        return sum(1 for e in calls if e.status in ("ok", "partial", "error_reported", "blocked")), len(calls)

    def elapsed_ms(self) -> float:
        return round((time.perf_counter() - self.started) * 1000, 1)

    def to_list(self) -> list[dict[str, Any]]:
        return [e.to_dict() for e in self.events]

    def dumps(self) -> str:
        return json.dumps(self.to_list(), indent=2, default=str)
