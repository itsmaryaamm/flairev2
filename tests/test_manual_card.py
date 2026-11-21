"""Manual card drop: an approved purchase waits for a card, the card is validated and capped, shown to the agent once, then wiped."""
import json
import os

os.environ["DATABASE_URL"] = "sqlite:///./test_flaire_mc.db"
os.environ["ANTHROPIC_API_KEY"] = ""
os.environ["AUTH_ENGINE"] = "native"

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.db import Base, SessionLocal, engine
from app.main import app
from app.manual_card import luhn_ok
from app.models import CardDrop

client = TestClient(app)
GOOD = {"number": "4111 1111 1111 1111", "exp_month": "12", "exp_year": "2031", "cvv": "123"}


@pytest.fixture(autouse=True, scope="module")
def _fresh_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)
    engine.dispose()
    if os.path.exists("test_flaire_mc.db"):
        os.remove("test_flaire_mc.db")


@pytest.fixture(scope="module")
def ctx():
    r = client.post("/api/v1/auth/register", json={"company_name": "McCo", "email": "owner@mc.sa", "password": "password123", "full_name": "Owner"})
    assert r.status_code == 201, r.text
    H = {"Authorization": f"Bearer {r.json()['access_token']}"}
    client.patch("/api/v1/company", json={"trusted_merchants": ["Meta Ads"]}, headers=H)
    dept = client.post("/api/v1/departments", json={"name": "Marketing", "monthly_budget": 500_000}, headers=H).json()
    client.post("/api/v1/cards", json={"label": "Mock", "provider": "mock_snb", "last4": "4471", "credit_limit": 1_000_000, "is_default": True}, headers=H)
    ag = client.post("/api/v1/agents", json={"name": "Marketing AI", "role": "marketing", "department_id": dept["id"], "per_transaction_limit": 100_000, "monthly_limit": 400_000,
                                            "approval_threshold": 100_000, "allowed_categories": ["advertising"], "max_requests_per_hour": 50}, headers=H).json()
    return {"H": H, "key": ag["api_key"], "A": {"X-Agent-Key": ag["api_key"]}}


@pytest.fixture
def manual(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "manual_card_mode", True)
    monkeypatch.setattr(s, "manual_card_per_purchase_cap", 3750)
    monkeypatch.setattr(s, "manual_card_total_cap", 7500)


def buy(ctx, amount):
    r = client.post("/api/v1/agent/purchase-requests", json={"amount": amount, "merchant": "Meta Ads", "category": "advertising", "description": "test"}, headers=ctx["A"])
    assert r.status_code == 201, r.text
    return r.json()


def mcp(ctx, name, args):
    r = client.post(f"/api/v1/mcp/{ctx['key']}", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}).json()
    return json.loads(r["result"]["content"][0]["text"]), r["result"]["isError"]


def test_luhn():
    assert luhn_ok("4111111111111111") and not luhn_ok("4111111111111112")


def test_full_flow_reveals_once_then_wipes(ctx, manual):
    from app.core import guard
    guard.reset()
    pr = buy(ctx, 3000)  # SAR 30
    assert pr["status"] == "awaiting_card"
    # the agent cannot get a card before the owner adds one
    body, err = mcp(ctx, "get_one_time_card", {"request_id": pr["id"]})
    assert err is True
    # validation
    assert client.post(f"/api/v1/purchase-requests/{pr['id']}/card-drop", json={**GOOD, "number": "4111111111111112"}, headers=ctx["H"]).status_code == 400
    assert client.post(f"/api/v1/purchase-requests/{pr['id']}/card-drop", json={**GOOD, "exp_year": "2020"}, headers=ctx["H"]).status_code == 400
    # agent key cannot add a card
    assert client.post(f"/api/v1/purchase-requests/{pr['id']}/card-drop", json=GOOD, headers=ctx["A"]).status_code in (401, 403)
    ok = client.post(f"/api/v1/purchase-requests/{pr['id']}/card-drop", json=GOOD, headers=ctx["H"])
    assert ok.status_code == 200 and ok.json()["last4"] == "1111"
    # the number never appears in any API view
    view = client.get(f"/api/v1/purchase-requests/{pr['id']}", headers=ctx["H"]).text
    assert "4111111111111111" not in view and "123" not in json.loads(view).get("decision", {}).get("one_time_card", {}).values()
    status, _ = mcp(ctx, "get_purchase_status", {"request_id": pr["id"]})
    assert status["simulated"] is False and status["payment_mode"] == "real_one_time_card" and status["one_time_card"]["last4"] == "1111"
    # first reveal works, second refuses
    first, err = mcp(ctx, "get_one_time_card", {"request_id": pr["id"]})
    assert err is False and first["number"] == "4111111111111111" and first["cvv"] == "123" and first["real_money"] is True
    again, err = mcp(ctx, "get_one_time_card", {"request_id": pr["id"]})
    assert err is True and "already used" in again["error"]
    db = SessionLocal()
    drop = db.query(CardDrop).filter(CardDrop.purchase_request_id == pr["id"]).one()
    assert drop.enc_payload is None and drop.wiped_at is not None
    db.close()


def test_caps_and_kill_switch(ctx, manual):
    from app.core import guard
    guard.reset()
    big = buy(ctx, 5000)  # SAR 50, over the per purchase cap of SAR 37.50
    assert big["status"] == "failed"
    second = buy(ctx, 3500)  # SAR 35, total so far 30 -> 65 <= 75 OK
    assert second["status"] == "awaiting_card"
    assert client.post(f"/api/v1/purchase-requests/{second['id']}/card-drop", json=GOOD, headers=ctx["H"]).status_code == 200
    third = buy(ctx, 3400)  # total would be 99 > 75 (different amount, so the duplicate guard stays out of it)
    assert third["status"] == "failed"


def test_off_by_default(ctx):
    from app.core import guard
    guard.reset()
    pr = buy(ctx, 1000)
    assert pr["status"] != "awaiting_card"
