"""Read the total shown on a checkout page and compare it with what Flaire approved."""
from __future__ import annotations

import re

_SYMBOLS = {"$": "USD", "US$": "USD", "USD": "USD", "SAR": "SAR", "SR": "SAR", "ر.س": "SAR", "€": "EUR", "£": "GBP"}
_NUM = r"(\d{1,3}(?:[,\s]\d{3})*(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)"
_CUR = r"(US\$|USD|SAR|SR|ر\.س|\$|€|£)"


def parse_total(text: str) -> tuple[int, str] | None:
    """Find the first money amount in text. Returns (minor units, ISO currency) or None when it cannot be read with confidence."""
    t = (text or "").replace(" ", " ")
    for pat in (rf"{_CUR}\s?{_NUM}", rf"{_NUM}\s?{_CUR}"):
        m = re.search(pat, t)
        if m:
            a, b = m.group(1), m.group(2)
            cur, num = (a, b) if re.match(_CUR, a) else (b, a)
            return int(round(float(re.sub(r"[,\s]", "", num)) * 100)), _SYMBOLS[cur]
    return None


def within(job: dict, minor: int, currency: str) -> bool:
    """True when the page total is no more than the approved SAR ceiling, allowing a small exchange rate tolerance."""
    cap = job["max_amount_minor"]
    if currency == "SAR":
        return minor <= cap
    if currency == "USD":
        return int(round(minor * job["fx_sar_per_usd"])) <= int(cap * (1 + job["fx_tolerance"]))
    return False
