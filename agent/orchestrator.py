"""The orchestrator agent: a manual Claude tool-use loop with a full execution trace.

A manual loop (rather than the SDK tool runner) keeps every decision point in our code: input validation, the
approval gate, step limits and per-call tracing. The conversation history is kept append-only and assistant
content is passed back unchanged, so follow-up questions keep context.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

import anthropic

from data_access import Scenario
from governance import User

from .actions import ApprovalGate
from .config import AgentConfig
from .prompts import SYSTEM_PROMPT, user_context
from .tools_registry import TOOL_DEFS, ToolBox, result_text
from .trace import Trace

FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass
class AgentResult:
    answer: str
    stop: str  # end_turn | max_steps | refusal | max_tokens | api_error
    trace: Trace
    pending_actions: list[str] = field(default_factory=list)

    @property
    def latency_ms(self) -> float:
        return self.trace.elapsed_ms()


class SupplyAgent:
    def __init__(self, scenario: str | Scenario, client: Any = None, config: AgentConfig | None = None,
                 gate: ApprovalGate | None = None, faults: dict[str, str] | None = None, user: User | None = None):
        self.gate = gate or ApprovalGate()
        self.user = user or self.gate.policy.user()
        # Permission scope is applied when data loads: the session only ever reads the user's sites.
        if isinstance(scenario, Scenario):
            sc = scenario if scenario.scope == self.user.sites else Scenario(scenario.path, scenario.faults,
                                                                             self.user.sites)
        else:
            sc = Scenario.load(scenario, faults=faults, scope=self.user.sites)
        self.scenario = sc
        self.config = config or AgentConfig()
        self.client = client or anthropic.Anthropic()
        self.toolbox = ToolBox(self.scenario, self.gate, self.user)
        self.messages: list[dict[str, Any]] = []
        self.system = [{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}},
                       {"type": "text", "text": user_context(self.user)}]

    def _create(self):
        kw: dict[str, Any] = dict(
            model=self.config.model, max_tokens=self.config.max_tokens, system=self.system,
            tools=TOOL_DEFS, messages=self.messages,
            thinking={"type": "adaptive", "display": "summarized"},
            output_config={"effort": self.config.effort},
        )
        if self.config.use_fallbacks:
            kw.update(betas=[FALLBACK_BETA], fallbacks="default")
        return self.client.beta.messages.create(**kw)

    def ask(self, question: str) -> AgentResult:
        trace = Trace()
        self.messages.append({"role": "user", "content": question})
        before = {a for a in self.gate.actions}
        step = 0
        while True:
            step += 1
            if step > self.config.max_steps:
                trace.add(step=step, kind="guardrail", name="max_steps", status="stopped",
                          detail=f"stopped after {self.config.max_steps} model calls")
                return self._finish(trace, "Stopped: the investigation hit the step limit before finishing. "
                                           "The trace shows what was checked.", "max_steps", before)
            t0 = time.perf_counter()
            try:
                resp = self._create()
            except anthropic.APIError as e:
                trace.add(step=step, kind="error", name="llm_call", status="api_error",
                          latency_ms=_ms(t0), detail=f"{type(e).__name__}: {e}")
                return self._finish(trace, f"The model call failed ({type(e).__name__}: "
                                           f"{getattr(e, 'message', e)}). No answer was produced; nothing was "
                                           "changed.", "api_error", before)
            thinking = " ".join(getattr(b, "thinking", "") or "" for b in resp.content if b.type == "thinking").strip()
            calls = [b for b in resp.content if b.type == "tool_use"]
            trace.add(step=step, kind="llm_call", name=getattr(resp, "model", self.config.model),
                      status=resp.stop_reason, latency_ms=_ms(t0),
                      output={"tool_calls": [c.name for c in calls], "thinking_summary": thinking[:2000] or None,
                              "usage": _usage(resp)})

            if resp.stop_reason == "refusal":
                return self._finish(trace, "The model declined this request. No action was taken.", "refusal", before)

            self.messages.append({"role": "assistant", "content": resp.content})

            if resp.stop_reason == "pause_turn":
                continue
            if resp.stop_reason == "max_tokens":
                return self._finish(trace, _text(resp) + "\n\n(Answer cut off at the output limit.)", "max_tokens",
                                    before)
            if not calls:
                return self._finish(trace, _text(resp), "end_turn", before)

            results = []
            for c in calls:  # all results go back in one user message
                t1 = time.perf_counter()
                status, result, is_error = self.toolbox.run(c.name, c.input)
                trace.add(step=step, kind="tool_call", name=c.name, status=status, latency_ms=_ms(t1),
                          input=c.input, output=result)
                if c.name == "execute_action" and status == "blocked":
                    trace.add(step=step, kind="guardrail", name="approval_gate", status="blocked",
                              detail=result["data"]["reason"] if isinstance(result, dict) else str(result))
                block = {"type": "tool_result", "tool_use_id": c.id, "content": result_text(result)}
                if is_error:
                    block["is_error"] = True
                results.append(block)
            self.messages.append({"role": "user", "content": results})

    def _finish(self, trace: Trace, answer: str, stop: str, before: set[str]) -> AgentResult:
        trace.add(step=len(trace.events), kind="final", name="answer", status=stop, latency_ms=trace.elapsed_ms())
        new = [a for a in self.gate.actions if a not in before and self.gate.actions[a].status == "AWAITING_APPROVAL"]
        return AgentResult(answer, stop, trace, new)


def _ms(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000, 1)


def _text(resp) -> str:
    return "\n".join(b.text for b in resp.content if b.type == "text").strip()


def _usage(resp) -> dict[str, Any] | None:
    u = getattr(resp, "usage", None)
    if u is None:
        return None
    keys = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    return {k: getattr(u, k, None) for k in keys}
