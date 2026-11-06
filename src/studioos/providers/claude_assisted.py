"""Claude-assisted execution via a SUPPORTED, human-in-the-loop adapter.

It prepares a brief for a person to run in interactive Claude Code, and waits. It does not
call any API, read auth tokens, or automate background Claude Code sessions.
"""
from __future__ import annotations

from ..core.models import ExecutionStatus
from .base import AIProvider, ProviderRequest, ProviderResult


class ClaudeAssistedProvider(AIProvider):
    name = "claude_assisted"
    description = ("Prepares a brief for a human to run in interactive Claude Code; the result is "
                   "attested by that human afterwards. No API or background automation.")

    def execute(self, request: ProviderRequest) -> ProviderResult:
        return ProviderResult(
            provider=self.name, model=request.model or "claude-code (interactive, human-run)",
            status=ExecutionStatus.AWAITING_HUMAN, ai_executed=False, text=request.prompt,
            usage={"note": "no automatic usage tracking; human attests the result"})
