from typing import Literal, Protocol

ChargeOutcome = Literal["succeeded", "failed"]


class PaymentProvider(Protocol):
    def charge(self, *, amount_minor: int, currency: str) -> ChargeOutcome: ...
