"""Runtime settings from the environment (.env supported). No secrets are read or stored here: the Anthropic
client resolves its own credentials (ANTHROPIC_API_KEY or an `ant auth login` profile)."""
from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class AgentConfig:
    model: str = os.getenv("AGENT_MODEL", "claude-haiku-5-5")
    effort: str = os.getenv("AGENT_EFFORT", "medium")
    max_steps: int = int(os.getenv("AGENT_MAX_STEPS", "15"))
    max_tokens: int = int(os.getenv("AGENT_MAX_TOKENS", "16000"))
    # Server-side refusal fallback (Claude API only); set AGENT_FALLBACKS=off to disable.
    fallbacks: bool = os.getenv("AGENT_FALLBACKS", "on").lower() != "off"

    @property
    def use_fallbacks(self) -> bool:
        """Haiku models have no server-side refusal fallback, so it is never sent for them."""
        return self.fallbacks and not self.model.startswith("claude-haiku")
