"""A generic hosted card form: read merchant and total, verify them against the approved job, fill, submit, then read the real outcome.

Subclasses only supply selectors. The safety logic (identity check, amount check, never trusting a click, stopping at bank authentication)
lives here once so every merchant gets it.
"""
from __future__ import annotations

import re
import time
from urllib.parse import urlparse

from ..amounts import parse_total, within
from .base import Outcome, Report


class FormCheckoutAdapter:
    name = "form"
    hosts: tuple[str, ...] = ()
    sel: dict[str, str] = {}
    declined_words = ("declined", "insufficient funds", "do not honor", "not supported", "restricted", "lost or stolen", "limit")
    entry_error_words = ("incomplete", "invalid", "incorrect", "expired", "required")
    success_words = ("payment successful", "thank you", "thanks for your payment", "order confirmed", "payment received")
    auth_words = ("3d secure", "verify your identity", "authenticate", "one-time code", "complete authentication")
    auth_wait_seconds = 300
    submit_wait_seconds = 45

    def matches(self, url: str) -> bool:
        h = (urlparse(url).hostname or "").lower()
        return any(h == x or h.endswith("." + x) for x in self.hosts)

    # -- helpers
    def _text(self, page, key: str) -> str:
        sel = self.sel.get(key)
        if not sel:
            return ""
        try:
            loc = page.locator(sel).first
            return (loc.inner_text(timeout=2500) or "").strip()
        except Exception:
            return ""

    def _body(self, page) -> str:
        try:
            return (page.inner_text("body", timeout=2500) or "").lower()
        except Exception:
            return ""

    @staticmethod
    def _merchant_ok(shown: str, approved: str) -> bool:
        toks = [t for t in re.findall(r"[a-z0-9]+", approved.lower()) if len(t) >= 3]
        return bool(toks) and any(t in shown.lower() for t in toks)

    # -- run
    def run(self, page, job: dict, card, report: Report) -> Outcome:
        page.goto(job["checkout_url"], wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(1500)
        shown_merchant = self._text(page, "merchant")
        if not self._merchant_ok(shown_merchant, job["merchant"]):
            return Outcome("FAILED", f"merchant on the page ('{shown_merchant[:60]}') does not match the approved merchant")
        parsed = parse_total(self._text(page, "total"))
        if not parsed:
            return Outcome("FAILED", "could not read the total on the checkout page, so nothing was entered")
        minor, cur = parsed
        if not within(job, minor, cur):
            return Outcome("FAILED", f"checkout total {cur} {minor / 100:.2f} is above what Flaire approved; nothing was entered")
        for key, value in (("email", card.email), ("number", card.number), ("expiry", f"{card.exp_month}/{card.exp_year}"), ("cvc", card.cvv), ("name", card.name)):
            if self.sel.get(key) and value:
                page.locator(self.sel[key]).first.fill(value, timeout=10000)
        report("PAYMENT_SUBMITTED", "submitting the payment")
        page.locator(self.sel["submit"]).first.click(timeout=10000)
        return self._outcome(page, minor, cur, report)

    def _outcome(self, page, minor: int, cur: str, report: Report) -> Outcome:
        deadline = time.time() + self.submit_wait_seconds
        asked_auth = False
        while True:
            body = self._body(page)
            err = self._text(page, "error").lower()
            if err and any(w in err for w in self.declined_words):
                if asked_auth:
                    report("PAYMENT_SUBMITTED", "bank authentication finished")
                return Outcome("PAYMENT_DECLINED", err[:200], minor, cur)
            if err and any(w in err for w in self.entry_error_words):
                return Outcome("FAILED", f"the checkout rejected the card details before any charge: {err[:160]}")
            if self._success(page, body):
                if asked_auth:
                    report("PAYMENT_SUBMITTED", "bank authentication finished")
                return Outcome("PAYMENT_CONFIRMED", "merchant confirmed the payment", minor, cur, ref=self._ref(page, body))
            if any(w in body for w in self.auth_words) or self._auth_frame(page):
                if not asked_auth:
                    report("AUTHENTICATION_REQUIRED", "bank authentication needed; complete it in the open browser window")
                    asked_auth = True
                    deadline = time.time() + self.auth_wait_seconds
            if time.time() > deadline:
                return Outcome("UNKNOWN", "no clear confirmation or decline before the time limit", minor, cur)
            page.wait_for_timeout(1000)

    def _auth_frame(self, page) -> bool:
        try:
            return any(("3d" in (f.url or "").lower() or "acs" in (f.url or "").lower() or "authenticat" in (f.url or "").lower()) for f in page.frames)
        except Exception:
            return False

    def _success(self, page, body: str) -> bool:
        if self.sel.get("success"):
            try:
                if page.locator(self.sel["success"]).first.is_visible(timeout=500):
                    return True
            except Exception:
                pass
        return any(w in body for w in self.success_words) and "declined" not in body

    def _ref(self, page, body: str) -> str | None:
        try:
            body = page.inner_text("body", timeout=2500) or body  # keep the merchant's own capitalisation
        except Exception:
            pass
        m = re.search(r"(?:order|reference|receipt)\s*(?:#|no\.?|number|id)?[:\s]*([A-Za-z0-9_-]{5,40})", body, re.I)
        return m.group(1) if m else None
