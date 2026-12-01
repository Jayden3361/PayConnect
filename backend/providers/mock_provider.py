from dataclasses import dataclass

from .base import ChargeOutcome


@dataclass(frozen=True)
class MockProvider:
    outcome: ChargeOutcome = "succeeded"

    def charge(self, *, amount_minor: int, currency: str) -> ChargeOutcome:
        return self.outcome
