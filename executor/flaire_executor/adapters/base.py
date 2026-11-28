from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Protocol


@dataclass
class Outcome:
    state: str  # PAYMENT_CONFIRMED | PAYMENT_DECLINED | AUTHENTICATION_REQUIRED (only reported mid flow) | FAILED | UNKNOWN
    note: str = ""
    amount_minor: int | None = None
    currency: str | None = None
    ref: str | None = None


Report = Callable[[str, str], None]  # (state, note)


class MerchantAdapter(Protocol):
    name: str

    def matches(self, url: str) -> bool: ...

    def run(self, page, job: dict, card, report: Report) -> Outcome: ...
