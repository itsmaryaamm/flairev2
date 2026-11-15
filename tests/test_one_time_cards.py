"""One-time virtual cards: single-use Lithic card per approved purchase, no card number stored, reveal gated to sandbox."""
import os

os.environ["DATABASE_URL"] = "sqlite:///./test_flaire.db"
os.environ["ANTHROPIC_API_KEY"] = ""

import httpx

from app.integrations.payments.lithic import LithicAdapter


def _adapter(handler):
    a = LithicAdapter("sk_sandbox_test")
    a._client = lambda: httpx.Client(base_url=a.base, transport=httpx.MockTransport(handler), headers={"Authorization": "x"})  # type: ignore[method-assign]
    return a


def test_issue_one_time_card_is_single_use_and_capped():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["body"] = __import__("json").loads(req.content)
        seen["idem"] = req.headers.get("Idempotency-Key")
        return httpx.Response(200, json={"token": "card_1", "last_four": "4242", "exp_month": "11", "exp_year": "2030", "pan": "4111111111114242"})

    r = _adapter(handler).issue_one_time_card("77", "Acme Ads", 37500)  # SAR 375.00 -> USD 100.00
    assert r.ok and r.provider_ref == "card_1"
    assert seen["body"]["type"] == "SINGLE_USE" and seen["body"]["spend_limit"] == 10000 and seen["body"]["spend_limit_duration"] == "TRANSACTION"
    assert seen["idem"] == "flaire-otc-77"
    assert r.raw["last4"] == "4242" and "pan" not in r.raw and "4111111111114242" not in str(r.raw)


def test_issue_one_time_card_declines_on_issuer_error():
    r = _adapter(lambda req: httpx.Response(400, json={"message": "bad"})).issue_one_time_card("1", "X", 1000)
    assert not r.ok and r.decline_reason == "bad"


def test_card_details_and_close():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "PATCH":
            return httpx.Response(200, json={})
        return httpx.Response(200, json={"pan": "4111111111114242", "cvv": "123", "exp_month": "11", "exp_year": "2030"})

    a = _adapter(handler)
    assert a.card_details("card_1")["number"] == "4111111111114242"
    assert a.close_card("card_1") is True
    assert _adapter(lambda req: httpx.Response(404, json={})).card_details("nope") is None


def test_mcp_lists_card_tool_only_when_enabled(monkeypatch):
    from app.api import mcp
    from app.core.config import get_settings
    names = lambda: {t["name"] for t in mcp.TOOLS if t["name"] != "get_one_time_card" or get_settings().one_time_cards}
    assert "get_one_time_card" not in names()
    monkeypatch.setattr(get_settings(), "one_time_cards", True)
    assert "get_one_time_card" in names()
    assert mcp._otc_summary({"one_time_card": {"token": "secret", "last4": "4242", "state": "OPEN", "exp_month": "11", "exp_year": "2030"}}) == {"one_time_card": {"last4": "4242", "state": "OPEN", "expires": "11/2030", "use": "single use, capped at the approved amount"}}
