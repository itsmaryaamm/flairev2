"""Payhip hosted checkout (payhip.com/buy?...). Payhip is a creator store platform: one host, guest checkout, card or PayPal.

Built from the live checkout page layout (email box, "card" radio, country list, "Buy Now", a "Total USD $x" summary). The card inputs are
embedded payment fields that were NOT visible to the build environment, so they are located by common field names inside any frame.
Run `python -m flaire_executor selftest <checkout url>` first. It types no card data and shows what was found.
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

from ..amounts import within
from .base import Outcome, Report
from .form import FormCheckoutAdapter

CARD_SELECTORS = {
    "number": "input[name='cardnumber'], input[name='number'], input[autocomplete='cc-number'], input[data-elements-stable-field-name='cardNumber']",
    "expiry": "input[name='exp-date'], input[name='expiry'], input[autocomplete='cc-exp'], input[data-elements-stable-field-name='cardExpiry']",
    "cvc": "input[name='cvc'], input[autocomplete='cc-csc'], input[data-elements-stable-field-name='cardCvc']",
}


class PayhipAdapter(FormCheckoutAdapter):
    name = "payhip"
    hosts = ("payhip.com",)
    sel = {"error": ".error, .alert-danger, [role='alert'], .StripeElement--invalid"}
    success_words = ("thank you for your purchase", "your purchase", "order confirmed", "payment successful", "download your")
    country = "Saudi Arabia"

    def matches(self, url: str) -> bool:
        p = urlparse(url)
        return super().matches(url) and p.path.startswith("/buy")

    # -- page reading
    @staticmethod
    def merchant_from_title(title: str) -> str:
        return re.sub(r"^\s*checkout\s*[-:]\s*", "", title or "", flags=re.I).strip()

    @staticmethod
    def usd_total(body: str):
        m = re.search(r"Total\s*(?:USD)?\s*\$\s?(\d+(?:\.\d{1,2})?)", body or "", re.I)
        return (int(round(float(m.group(1)) * 100)), "USD") if m else None

    def _frame_field(self, page, key: str):
        for fr in page.frames:
            loc = fr.locator(CARD_SELECTORS[key])
            try:
                if loc.count() > 0:
                    return loc.first
            except Exception:
                continue
        return None

    def inspect(self, page, url: str) -> dict:
        """Everything the run needs, without typing any card data."""
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(2500)
        info = {"merchant": self.merchant_from_title(page.title()), "total": self.usd_total(self._body_raw(page))}
        info["email_box"] = page.get_by_placeholder("Your email address").count() > 0
        radio = page.get_by_role("radio", name=re.compile("card", re.I))
        info["card_radio"] = radio.count() > 0
        if info["card_radio"]:
            radio.first.check(timeout=5000)
            page.wait_for_timeout(2500)
        info["country_list"] = page.locator(f"select:has(option:text-is('{self.country}'))").count() > 0
        info["card_fields"] = {k: self._frame_field(page, k) is not None for k in CARD_SELECTORS}
        info["buy_button"] = page.get_by_role("button", name=re.compile("buy now", re.I)).count() > 0
        info["frames"] = [(urlparse(f.url).hostname or "") for f in page.frames if f.url][:8]
        return info

    @staticmethod
    def _body_raw(page) -> str:
        try:
            return page.inner_text("body", timeout=3000) or ""
        except Exception:
            return ""

    # -- run
    def run(self, page, job: dict, card, report: Report) -> Outcome:
        info = self.inspect(page, job["checkout_url"])
        if not self._merchant_ok(info["merchant"], job["merchant"]):
            return Outcome("FAILED", f"merchant on the page ('{info['merchant'][:60]}') does not match the approved merchant")
        if not info["total"]:
            return Outcome("FAILED", "could not read the total on the checkout page, so nothing was entered")
        minor, cur = info["total"]
        if not within(job, minor, cur):
            return Outcome("FAILED", f"checkout total {cur} {minor / 100:.2f} is above what Flaire approved; nothing was entered")
        if not (info["email_box"] and info["card_radio"] and info["buy_button"] and all(info["card_fields"].values())):
            return Outcome("FAILED", "the Payhip card form was not in the expected layout; nothing was entered")
        if card.email:
            page.get_by_placeholder("Your email address").fill(card.email, timeout=10000)
        if info["country_list"]:
            page.locator(f"select:has(option:text-is('{self.country}'))").first.select_option(label=self.country, timeout=5000)
        for key, value in (("number", card.number), ("expiry", f"{card.exp_month}{card.exp_year}"), ("cvc", card.cvv)):
            field = self._frame_field(page, key)
            field.click(timeout=5000)
            page.keyboard.type(value, delay=40)  # typed like a person, into the embedded field only
        report("PAYMENT_SUBMITTED", "submitting the payment")
        page.get_by_role("button", name=re.compile("buy now", re.I)).first.click(timeout=10000)
        return self._outcome(page, minor, cur, report)
