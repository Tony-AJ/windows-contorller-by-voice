"""Policy gate: decides every tool call by risk tier, before it runs (docs/adr/0003).

The model's wishes never lower a tier. Confirmation comes from the user through a
`Confirmer` (text prompt now, spoken yes/no in Phase 2), never from the model.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from jarvis.tools.base import RiskTier


class Decision(StrEnum):
    ALLOW = "allow"
    CONFIRM = "confirm"
    DENY = "deny"


# description, tier -> True if the user said yes
Confirmer = Callable[[str, RiskTier], bool]


def deny_all(description: str, tier: RiskTier) -> bool:
    return False


@dataclass(frozen=True)
class Policy:
    confirm_from: RiskTier = RiskTier.DESTRUCTIVE
    # Tier 3 needs the elevated broker (Phase 7); until it exists, system actions are refused.
    deny_from: RiskTier = RiskTier.SYSTEM

    @classmethod
    def from_setting(cls, confirm_from: str) -> Policy:
        """CONFIRM_FROM can only make Jarvis stricter: 'reversible' confirms every change; anything else is default."""
        if confirm_from.strip().lower() == "reversible":
            return cls(confirm_from=RiskTier.REVERSIBLE)
        return cls()

    def decide(self, tier: RiskTier) -> Decision:
        if tier >= self.deny_from:
            return Decision.DENY
        if tier >= self.confirm_from:
            return Decision.CONFIRM
        return Decision.ALLOW
