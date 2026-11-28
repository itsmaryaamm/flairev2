"""V3 real money: approved purchases become signed, single-use jobs for a local executor. Nothing is paid until the executor reports it."""
import json
import os

os.environ["DATABASE_URL"] = "sqlite:///./test_flaire_v3.db"
os.environ["ANTHROPIC_API_KEY"] = ""
os.environ["AUTH_ENGINE"] = "native"

import pytest
from fastapi.testclient import TestClient

from app.core import guard
from app.core.config import get_settings
from app.core.db import Base, SessionLocal, engine
from app.main import app
from app.models import Agent, Department, PaymentJob
from app.v3 import sign_job

client = TestClient(app)
URL = "https://shop.example.com/checkout/abc"


@pytest.fixture(autouse=True, scope="module")
def _fresh_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)
    engine.dispose()
    if os.path.exists("test_flaire_v3.db"):
        os.remove("test_flaire_v3.db")


@pytest.fixture(autouse=True)
def v3(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "v3_real_money", True)
    monkeypatch.setattr(s, "v3_hard_cap_per_purchase", 2000)
    guard.reset()


@pytest.fixture(scope="module")
def ctx():
    r = client.post("/api/v1/auth/register", json={"company_name": "V3Co", "email": "owner@v3.sa", "password": "password123", "full_name": "Owner"})
    assert r.status_code == 201, r.text
    H = {"Authorization": f"Bearer {r.json()['access_token']}"}
    client.patch("/api/v1/company", json={"trusted_merchants": ["Acme Shop"]}, headers=H)
    dept = client.post("/api/v1/departments", json={"name": "Marketing", "monthly_budget": 500_000}, headers=H).json()
    ag = client.post("/api/v1/agents", json={"name": "Marketing AI", "role": "marketing", "department_id": dept["id"], "per_transaction_limit": 100_000, "monthly_limit": 400_000,
                                            "approval_threshold": 100_000, "allowed_categories": ["advertising", "software"], "max_requests_per_hour": 50}, headers=H).json()
    ex = client.post("/api/v1/executors", json={"name": "Maryam laptop", "card_nickname": "Test card", "card_network": "Visa", "card_last4": "4242"}, headers=H).json()
    return {"H": H, "key": ag["api_key"], "agent": ag["agent"], "dept": dept, "E": {"X-Executor-Key": ex["api_key"]}, "secret": ex["signing_secret"], "ex": ex}


def mcp(ctx, name, args):
    r = client.post(f"/api/v1/mcp/{ctx['key']}", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}).json()
    return json.loads(r["result"]["content"][0]["text"]), r["result"]["isError"]


def buy(ctx, amount_sar=5, merchant="Acme Shop", url=URL):
    body, err = mcp(ctx, "request_purchase", {"amount": amount_sar, "merchant": merchant, "category": "software", "description": "test", "checkout_url": url})
    return body


def spent(ctx):
    db = SessionLocal()
    try:
        return db.get(Agent, ctx["agent"]["id"]).spent_this_period, db.get(Department, ctx["dept"]["id"]).spent_this_period
    finally:
        db.close()


def event(ctx, job_id, state, **kw):
    return client.post(f"/api/v1/executor/jobs/{job_id}/events", json={"state": state, **kw}, headers=ctx["E"])


def test_tools_are_live_and_never_say_paid(ctx):
    tools = client.post(f"/api/v1/mcp/{ctx['key']}", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json()["result"]["tools"]
    names = {t["name"] for t in tools}
    assert {"execute_purchase", "get_spending_policy", "cancel_purchase"} <= names
    rp = next(t for t in tools if t["name"] == "request_purchase")
    assert "checkout_url" in rp["inputSchema"]["required"]
    assert not any("approve" in n for n in names)


def test_approved_purchase_queues_signed_job_and_is_not_paid(ctx):
    before = spent(ctx)
    body = buy(ctx, 5)
    assert body["status"] == "authorized" and body["live"] is True and body["simulated"] is False
    assert "paid" not in body["message"].lower().replace("nothing is paid", "")
    assert spent(ctx)[0] == before[0] + 500  # reserved
    claim = client.post("/api/v1/executor/claim", headers=ctx["E"]).json()
    job = claim["job"]
    assert job["request_id"] == body["request_id"] and job["max_amount_minor"] == 500 and job["checkout_url"] == URL
    sig = job.pop("signature")
    assert sig == sign_job(ctx["secret"], job)  # the executor can verify it independently
    assert "number" not in json.dumps(job) and "cvv" not in json.dumps(job).lower()


def test_confirmed_payment_needs_executor_report(ctx):
    job = client.post("/api/v1/executor/claim", headers=ctx["E"]).json()["job"]
    assert job is not None
    jid = job["job_id"]
    pr_id = job["request_id"]
    status, _ = mcp(ctx, "get_purchase_status", {"request_id": pr_id})
    assert status["status"] == "authorized"
    assert event(ctx, jid, "EXECUTING").status_code == 200
    assert event(ctx, jid, "PAYMENT_SUBMITTED").status_code == 200
    assert mcp(ctx, "get_purchase_status", {"request_id": pr_id})[0]["status"] != "payment_confirmed"
    assert event(ctx, jid, "PAYMENT_CONFIRMED", merchant_amount_minor=500, merchant_currency="SAR", merchant_ref="ord_123").status_code == 200
    done, _ = mcp(ctx, "get_purchase_status", {"request_id": pr_id})
    assert done["status"] == "payment_confirmed" and done["payment"]["merchant_ref"] == "ord_123"
    assert event(ctx, jid, "EXECUTING").status_code == 409  # states only move forward
    live = client.get("/api/v1/live-transactions", headers=ctx["H"]).json()
    assert live[0]["live"] is True and live[0]["state"] == "PAYMENT_CONFIRMED"


def test_decline_releases_budget(ctx):
    a0 = spent(ctx)[0]
    body = buy(ctx, 6)
    assert spent(ctx)[0] == a0 + 600
    job = client.post("/api/v1/executor/claim", headers=ctx["E"]).json()["job"]
    event(ctx, job["job_id"], "EXECUTING")
    event(ctx, job["job_id"], "PAYMENT_SUBMITTED")
    assert event(ctx, job["job_id"], "PAYMENT_DECLINED", note="Card declined: insufficient funds").status_code == 200
    assert spent(ctx)[0] == a0
    st, _ = mcp(ctx, "get_purchase_status", {"request_id": body["request_id"]})
    assert st["status"] == "failed" and "insufficient" in st["payment_error"]


def test_unknown_outcome_keeps_reservation_and_is_not_retried(ctx):
    a0 = spent(ctx)[0]
    body = buy(ctx, 7)
    job = client.post("/api/v1/executor/claim", headers=ctx["E"]).json()["job"]
    event(ctx, job["job_id"], "EXECUTING")
    event(ctx, job["job_id"], "PAYMENT_SUBMITTED")
    assert event(ctx, job["job_id"], "UNKNOWN", note="page timed out after submit").status_code == 200
    assert spent(ctx)[0] == a0 + 700  # still reserved, a charge may exist
    assert client.post("/api/v1/executor/claim", headers=ctx["E"]).json()["job"] is None  # no retry queued
    again, _ = mcp(ctx, "execute_purchase", {"request_id": body["request_id"]})
    assert again["status"] == "unknown"
    res = client.post(f"/api/v1/live-transactions/{job['job_id']}/resolve", json={"state": "PAYMENT_DECLINED", "note": "bank shows nothing"}, headers=ctx["H"])
    assert res.status_code == 200 and spent(ctx)[0] == a0


def test_failure_before_submit_releases(ctx):
    a0 = spent(ctx)[0]
    buy(ctx, 8)
    job = client.post("/api/v1/executor/claim", headers=ctx["E"]).json()["job"]
    event(ctx, job["job_id"], "EXECUTING")
    assert event(ctx, job["job_id"], "FAILED", note="amount on page did not match").status_code == 200
    assert spent(ctx)[0] == a0


def test_authentication_required_is_not_success(ctx):
    buy(ctx, 9)
    job = client.post("/api/v1/executor/claim", headers=ctx["E"]).json()["job"]
    event(ctx, job["job_id"], "EXECUTING")
    event(ctx, job["job_id"], "PAYMENT_SUBMITTED")
    assert event(ctx, job["job_id"], "AUTHENTICATION_REQUIRED").status_code == 200
    st, _ = mcp(ctx, "get_purchase_status", {"request_id": job["request_id"]})
    assert st["status"] == "authentication_required"
    assert event(ctx, job["job_id"], "PAYMENT_CONFIRMED").status_code == 409  # must go back through submitted
    event(ctx, job["job_id"], "PAYMENT_SUBMITTED")
    event(ctx, job["job_id"], "PAYMENT_DECLINED", note="3DS failed")


def test_policy_rejection_creates_no_job(ctx):
    db = SessionLocal()
    n0 = db.query(PaymentJob).count()
    db.close()
    body = buy(ctx, 5, merchant="Gift card")  # unknown merchant is fine; use a hard denial instead: over the per purchase limit
    client.patch(f"/api/v1/agents/{ctx['agent']['id']}", json={"per_transaction_limit": 1000}, headers=ctx["H"])
    big = buy(ctx, 30)
    assert big["status"] in ("denied", "pending_approval", "failed")
    db = SessionLocal()
    assert db.query(PaymentJob).count() <= n0 + 1  # only the first (allowed) request may have queued a job
    db.close()
    client.patch(f"/api/v1/agents/{ctx['agent']['id']}", json={"per_transaction_limit": 100_000}, headers=ctx["H"])


def test_live_ceiling_blocks(ctx):
    over = buy(ctx, 25)  # SAR 25 > ceiling SAR 20
    assert over["status"] == "failed" and "ceiling" in (over["payment_error"] or "")


def test_missing_or_bad_checkout_url(ctx):
    body, err = mcp(ctx, "request_purchase", {"amount": 5, "merchant": "Acme Shop", "category": "software", "description": "x"})
    assert err is True
    body, err = mcp(ctx, "request_purchase", {"amount": 5, "merchant": "Acme Shop", "category": "software", "description": "x", "checkout_url": "http://shop.example.com/pay"})
    assert err is True


def test_kill_switch_blocks_execution(ctx):
    buy(ctx, 4)
    client.post("/api/v1/company/kill-switch", json={"enabled": True, "reason": "test"}, headers=ctx["H"])
    claim = client.post("/api/v1/executor/claim", headers=ctx["E"]).json()
    assert claim["job"] is None and claim["kill_switch"] is True
    client.post("/api/v1/company/kill-switch", json={"enabled": False}, headers=ctx["H"])
    job = client.post("/api/v1/executor/claim", headers=ctx["E"]).json()["job"]
    assert job is not None
    event(ctx, job["job_id"], "EXECUTING")
    event(ctx, job["job_id"], "FAILED", note="cleanup")


def test_duplicate_request_never_makes_two_jobs(ctx):
    body = buy(ctx, 3)
    first = mcp(ctx, "execute_purchase", {"request_id": body["request_id"]})[0]
    second = mcp(ctx, "execute_purchase", {"request_id": body["request_id"]})[0]
    assert first["status"] == second["status"]
    db = SessionLocal()
    assert db.query(PaymentJob).filter(PaymentJob.purchase_request_id == body["request_id"]).count() == 1
    db.close()
    dup = buy(ctx, 3)  # same merchant and amount again: the duplicate guard holds it for a person
    assert dup["status"] in ("pending_approval", "denied")


def test_executor_isolation_and_auth(ctx):
    assert client.post("/api/v1/executor/claim").status_code == 401
    assert client.post("/api/v1/executor/claim", headers={"X-Executor-Key": "fxk_wrong"}).status_code == 401
    assert client.post("/api/v1/executor/claim", headers={"X-Agent-Key": ctx["key"]}).status_code == 401
    r = client.post(f"/api/v1/executors/{ctx['ex']['id']}/disable", headers=ctx["H"])
    assert r.status_code == 200
    assert client.post("/api/v1/executor/claim", headers=ctx["E"]).status_code == 401
