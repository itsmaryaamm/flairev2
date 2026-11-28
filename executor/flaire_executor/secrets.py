"""Card data lives in this process's memory only. It is typed in at startup, never written to disk, logged, screenshotted or sent to the cloud."""
from __future__ import annotations

import getpass
import re
from dataclasses import dataclass, field


@dataclass
class Card:
    number: str = field(repr=False)
    exp_month: str = field(repr=False)
    exp_year: str = field(repr=False)
    cvv: str = field(repr=False)
    name: str = field(repr=False, default="")
    email: str = field(repr=False, default="")

    @property
    def last4(self) -> str:
        return self.number[-4:]

    def __repr__(self) -> str:
        return f"Card(****{self.last4})"

    def redact(self, text: str) -> str:
        out = text or ""
        for v in (self.number, self.cvv):
            if v:
                out = out.replace(v, "***")
        return re.sub(r"\b\d{13,19}\b", "***", out)

    def wipe(self) -> None:
        self.number = self.exp_month = self.exp_year = self.cvv = ""


def prompt_card() -> Card:
    print("Enter the dedicated card. Nothing is saved to disk.")
    number = re.sub(r"\D", "", getpass.getpass("Card number: "))
    exp = getpass.getpass("Expiry MM/YY: ").strip()
    m, y = (exp.split("/") + [""])[:2]
    cvv = re.sub(r"\D", "", getpass.getpass("CVV: "))
    name = input("Name on card: ").strip()
    email = input("Receipt email: ").strip()
    if not (13 <= len(number) <= 19 and m and y and 3 <= len(cvv) <= 4):
        raise SystemExit("That card entry is not valid.")
    return Card(number=number, exp_month=m.zfill(2), exp_year=y[-2:], cvv=cvv, name=name, email=email)
