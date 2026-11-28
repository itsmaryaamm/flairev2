"""The local executor: job validation, amount checks, secrecy of card data, and real browser runs against a local mock merchant. No real money."""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

os.environ["DATABASE_URL"] = "sqlite:///./test_flaire_ex.db"
os.environ["ANTHROPIC_API_KEY"] = ""
os.environ["AUTH_ENGINE"] = "native"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "executor"))

import pytest
from fastapi.testclient import TestClient

from app.core import guard
from app.core.config import get_settings
from app.core.db import Base, SessionLocal, engine
from app.main import app
from app.models import PaymentJob
from flaire_executor.adapters.form import FormCheckoutAdapter
from flaire_executor.amounts import parse_total, within
from flaire_executor.config import Config
from flaire_executor.protocol import JobRejected, NonceStore, sign, verify_job
from flaire_executor.runner import Runner
from flaire_executor.secrets import Card

PAGE = """<html><body><h1 id=m>%(merchant)s</h1><div id=t>%(total)s</div>
<input id=email><input id=number><input id=expiry><input id=cvc><input id=name>
<button id=pay onclick="go()">Pay</button><div id=err role=alert></div><div id=ok></div>
<script>
function go(){var n=document.getElementById('number').value;
 if(n=='4242424242424242'){document.body.innerHTML='<p>Payment successful. Order ORD12345</p>';}
 else if(n=='4000000000009995'){document.getElementById('err').innerText='Your card was declined: insufficient funds.';}
 else if(n=='4000002500003155'){document.body.innerHTML='<p>3D Secure: verify your identity</p>';setTimeout(function(){document.body.innerHTML='<p>Payment successful. Order ORD777</p>'},2500);}
 else{document.getElementById('err').innerText='Your card number is invalid.';}}
</script></body></html>"""
MERCHANT = {"merchant": "Acme Shop", "total": "SAR 5.00"}
HITS = []


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        HITS.append(self.path)
        m = dict(MERCHANT)
        if "name=other" in self.path:
            m["merchant"] = "Totally Different Store"
        if "total=big" in self.path:
            m["total"] = "SAR 500.00"
        body = (PAGE % m).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class MockAdapter(FormCheckoutAdapter):
    name = "mock"
    hosts = ("127.0.0.1",)
    sel = {"merchant": "#m", "total": "#t", "email": "#email", "number": "#number", "expiry": "#expiry", "cvc": "#cvc", "name": "#name", "submit": "#pay", "error": "#err"}
    submit_wait_seconds = 6
    auth_wait_seconds = 10


@pytest.fixture(scope="module")
def server():
    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture(autouse=True, scope="module")
def _fresh_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)
    engine.dispose()
    if os.path.exists("test_flaire_ex.db"):
        os.remove("test_flaire_ex.db")


@pytest.fixture(autouse=True)
def live(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "v3_real_money", True)
    monkeypatch.setattr("app.api.mcp.validate_checkout_url", lambda u: u, raising=False)
    monkeypatch.setattr("app.v3.validate_checkout_url", lambda u: u)
    guard.reset()


# ---------- pure logic ----------
def test_parse_total_and_within():
    assert parse_total("Pay $5.00") == (500, "USD") and parse_total("SAR 12.50") == (1250, "SAR") and parse_total("1,200.00 SAR") == (120000, "SAR")
    assert parse_total("no money here") is None
    job = {"max_amount_minor": 500, "fx_sar_per_usd": 3.75, "fx_tolerance": 0.03}
    assert within(job, 500, "SAR") and not within(job, 501, "SAR")
    assert within(job, 133, "USD") and not within(job, 200, "USD") and not within(job, 100, "EUR")


def test_card_never_shows_up_in_repr_or_errors():
    c = Card(number="4242424242424242", exp_month="12", exp_year="30", cvv="123", name="A B", email="a@b.c")
    assert "4242424242424242" not in repr(c) and "123" not in repr(c) and c.last4 == "4242"
    assert "4242424242424242" not in c.redact("failed typing 4242424242424242 and 123 into field") and "123" not in c.redact("cvv 123")
    c.wipe()
    assert c.number == "" and c.cvv == ""


def _signed(secret="s3cret", **over):
    now = int(time.time())
    j = {"job_id": 1, "request_id": 1, "executor_id": 7, "nonce": "n1", "merchant": "Acme Shop", "checkout_url": "https://shop.example.com/c", "max_amount_minor": 500, "currency": "SAR",
         "fx_sar_per_usd": 3.75, "fx_tolerance": 0.03, "issued_at": now, "expires_at": now + 600, **over}
    return {**j, "signature": sign(secret, j)}


def test_verify_job_rules(tmp_path):
    n = NonceStore(tmp_path / "n.json")
    kw = dict(secret="s3cret", executor_id=7, allowed_hosts={"example.com"}, nonces=n, hard_cap_minor=2000)
    assert verify_job(_signed(), **kw)["job_id"] == 1
    for bad, why in [(_signed("wrong"), "signature"), (_signed(executor_id=8), "another executor"), (_signed(expires_at=int(time.time()) - 5), "expired"), (_signed(checkout_url="http://shop.example.com/c"), "https"),
                     (_signed(checkout_url="https://evil.com/c"), "allowed"), (_signed(max_amount_minor=5000), "ceiling"), (_signed(currency="USD"), "currency")]:
        with pytest.raises(JobRejected) as e:
            verify_job(bad, **kw)
        assert why in str(e.value)
    tampered = _signed()
    tampered["max_amount_minor"] = 1999
    with pytest.raises(JobRejected):
        verify_job(tampered, **kw)  # raising the amount invalidates the signature
    n.use("n1")
    with pytest.raises(JobRejected, match="already run"):
        verify_job(_signed(), **kw)


# ---------- end to end against the real backend and a local mock merchant ----------
@pytest.fixture(scope="module")
def stack(server):
    c = TestClient(app, base_url="http://testserver")
    r = c.post("/api/v1/auth/register", json={"company_name": "ExCo", "email": "owner@ex.sa", "password": "password123", "full_name": "Owner"})
    H = {"Authorization": f"Bearer {r.json()['access_token']}"}
    c.patch("/api/v1/company", json={"trusted_merchants": ["Acme Shop"]}, headers=H)
    dept = c.post("/api/v1/departments", json={"name": "Marketing", "monthly_budget": 500_000}, headers=H).json()
    ag = c.post("/api/v1/agents", json={"name": "Marketing AI", "role": "marketing", "department_id": dept["id"], "per_transaction_limit": 100_000, "monthly_limit": 400_000,
                                       "approval_threshold": 100_000, "allowed_categories": ["software"], "max_requests_per_hour": 50}, headers=H).json()
    ex = c.post("/api/v1/executors", json={"name": "t", "card_last4": "4242"}, headers=H).json()
    return {"c": c, "H": H, "key": ag["api_key"], "ex": ex}


def run_one(stack, server, tmp_path, number, query="", amount=5, merchant="Acme Shop"):
    from playwright.sync_api import sync_playwright
    c = stack["c"]
    body = c.post(f"/api/v1/mcp/{stack['key']}", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "request_purchase",
                  "arguments": {"amount": amount, "merchant": merchant, "category": "software", "description": f"t{number}{query}", "checkout_url": f"{server}/checkout?{query}"}}}).json()
    pr = json.loads(body["result"]["content"][0]["text"])
    assert pr["status"] == "authorized", pr
    cfg = Config(api_url="http://testserver", executor_key=stack["ex"]["api_key"], signing_secret=stack["ex"]["signing_secret"], executor_id=stack["ex"]["id"], allowed_hosts={"127.0.0.1"},
                 hard_cap_minor=2000, headed=False, state_dir=tmp_path, allow_http_localhost=True)
    card = Card(number=number, exp_month="12", exp_year="30", cvv="123", name="Test", email="t@t.sa")
    r = Runner(cfg, card, adapter_lookup=lambda url: MockAdapter())
    r.http = TestClient(app, base_url="http://testserver/api/v1", headers={"X-Executor-Key": stack["ex"]["api_key"]})
    claim = r.http.post("/executor/claim").json()["job"]
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True)
        out = r.handle(claim, b)
        b.close()
    st = json.loads(c.post(f"/api/v1/mcp/{stack['key']}", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "get_purchase_status", "arguments": {"request_id": pr["request_id"]}}}).json()["result"]["content"][0]["text"])
    return out, st


def test_real_browser_confirmed(stack, server, tmp_path):
    out, st = run_one(stack, server, tmp_path, "4242424242424242", "a=1", amount=5)
    assert out.state == "PAYMENT_CONFIRMED" and st["status"] == "payment_confirmed" and st["payment"]["merchant_ref"] == "ORD12345"


def test_real_browser_declined(stack, server, tmp_path):
    out, st = run_one(stack, server, tmp_path, "4000000000009995", "a=2", amount=6)
    assert out.state == "PAYMENT_DECLINED" and st["status"] == "failed" and "insufficient" in st["payment_error"] and st["payment"]["reserved"] is False


def test_real_browser_wrong_merchant_stops_before_card(stack, server, tmp_path):
    out, st = run_one(stack, server, tmp_path, "4242424242424242", "name=other", amount=7)
    assert out.state == "FAILED" and "does not match" in out.note and st["status"] == "failed"


def test_real_browser_total_too_high_stops_before_card(stack, server, tmp_path):
    out, st = run_one(stack, server, tmp_path, "4242424242424242", "total=big", amount=8)
    assert out.state == "FAILED" and "above what Flaire approved" in out.note


def test_real_browser_bank_authentication_then_confirmed(stack, server, tmp_path):
    out, st = run_one(stack, server, tmp_path, "4000002500003155", "a=5", amount=9)
    assert out.state == "PAYMENT_CONFIRMED"
    db = SessionLocal()
    job = db.query(PaymentJob).filter(PaymentJob.purchase_request_id == st["request_id"]).one()
    assert "AUTHENTICATION_REQUIRED" in [e["state"] for e in job.events]
    db.close()


def test_no_card_data_reached_cloud(stack):
    db = SessionLocal()
    dump = json.dumps([[j.events, j.checkout_url, j.merchant_ref] for j in db.query(PaymentJob).all()])
    db.close()
    for secret in ("4242424242424242", "4000000000009995", "4000002500003155"):
        assert secret not in dump
