"""Manual card drop: real money with a one-time card the owner makes in their own bank app.

Flow: the agent's purchase is approved by Flaire's rules, then waits in status "awaiting_card". The owner creates a one-time
virtual card in their bank with the limit set to the approved amount, and pastes it here once. The number is encrypted,
shown to the agent a single time through the MCP tool get_one_time_card, then wiped. Flaire never logs it and never returns
it from any other endpoint. The bank's own limit is the hard stop; Flaire adds its caps on top.
"""
from __future__ import annotations

import json
from datetime import timedelta

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core import audit
from app.core.config import get_settings
from app.core.crypto import decrypt, encrypt
from app.integrations.payments.base import PaymentResult
from app.models import Agent, CardDrop, Company, PurchaseRequest, Transaction, User, utcnow


class CardDropError(ValueError):
    pass


def luhn_ok(number: str) -> bool:
    digits = [int(c) for c in number][::-1]
    total = sum(d if i % 2 == 0 else (d * 2 - 9 if d * 2 > 9 else d * 2) for i, d in enumerate(digits))
    return total % 10 == 0


def spent_so_far(db: Session, company: Company) -> int:
    return int(db.query(func.coalesce(func.sum(Transaction.amount), 0)).filter(Transaction.company_id == company.id, Transaction.provider == "manual_card", Transaction.status == "authorized").scalar() or 0)


def check_caps(db: Session, company: Company, amount: int) -> str | None:
    s = get_settings()
    if amount > s.manual_card_per_purchase_cap:
        return f"Over the manual card limit per purchase (SAR {s.manual_card_per_purchase_cap / 100:,.2f})."
    if spent_so_far(db, company) + amount > s.manual_card_total_cap:
        return f"Over the manual card total limit (SAR {s.manual_card_total_cap / 100:,.2f})."
    return None


def purge_expired(db: Session) -> int:
    now = utcnow()
    rows = db.query(CardDrop).filter(CardDrop.enc_payload.isnot(None), CardDrop.expires_at < now).all()
    for r in rows:
        r.enc_payload = None
        r.wiped_at = now
    return len(rows)


def submit_card(db: Session, company: Company, user: User, pr: PurchaseRequest, number: str, exp_month: str, exp_year: str, cvv: str) -> CardDrop:
    from app.services import record_payment
    s = get_settings()
    if not s.manual_card_mode:
        raise CardDropError("Manual card mode is off.")
    if company.kill_switch:
        raise CardDropError("The kill switch is on.")
    if pr.company_id != company.id or pr.status != "awaiting_card":
        raise CardDropError("This request is not waiting for a card.")
    if db.query(CardDrop).filter(CardDrop.purchase_request_id == pr.id).first():
        raise CardDropError("A card was already added for this request.")
    why = check_caps(db, company, pr.amount)
    if why:
        raise CardDropError(why)
    number = "".join(c for c in number if c.isdigit())
    exp_month = str(exp_month).zfill(2)
    exp_year = str(exp_year)
    if len(exp_year) == 2:
        exp_year = "20" + exp_year
    cvv = "".join(c for c in cvv if c.isdigit())
    if not (13 <= len(number) <= 19) or not luhn_ok(number):
        raise CardDropError("That card number is not valid.")
    if not (exp_month.isdigit() and 1 <= int(exp_month) <= 12 and exp_year.isdigit()):
        raise CardDropError("That expiry is not valid.")
    now = utcnow()
    if (int(exp_year), int(exp_month)) < (now.year, now.month):
        raise CardDropError("That card has expired.")
    if not (3 <= len(cvv) <= 4):
        raise CardDropError("That security code is not valid.")
    drop = CardDrop(company_id=company.id, purchase_request_id=pr.id, enc_payload=encrypt(json.dumps({"number": number, "exp_month": exp_month, "exp_year": exp_year, "cvv": cvv})),
                    last4=number[-4:], exp_month=exp_month, exp_year=exp_year, created_by_id=user.id, expires_at=now + timedelta(minutes=s.manual_card_ttl_minutes))
    db.add(drop)
    del number, cvv
    agent = db.get(Agent, pr.agent_id)
    from app.models import Department
    from app.services import pick_card
    dept = db.get(Department, pr.department_id)
    card = pick_card(db, company, pr)
    result = PaymentResult(True, "authorized", f"manual_card:{drop.last4}", raw={"manual_card": True})
    tx = record_payment(db, company, pr, card, agent, dept, result)
    tx.provider = "manual_card"
    pr.decision = {**pr.decision, "one_time_card": {"last4": drop.last4, "state": "READY", "exp_month": drop.exp_month, "exp_year": drop.exp_year, "manual": True}}
    audit.record(db, company.id, actor_type="user", actor_id=user.id, actor_name=user.full_name, event="card.manual_added", details={"request_id": pr.id, "card_last4": drop.last4, "amount": pr.amount})
    return drop


def reveal_once(db: Session, agent: Agent, pr: PurchaseRequest) -> dict:
    """Return the card to the agent a single time, then wipe it."""
    purge_expired(db)
    drop = db.query(CardDrop).filter(CardDrop.purchase_request_id == pr.id).first()
    if not drop or pr.agent_id != agent.id:
        raise CardDropError("No card for this request.")
    if drop.revealed_at or not drop.enc_payload:
        raise CardDropError("This card was already used or has expired. Ask the owner for a new request.")
    payload = json.loads(decrypt(drop.enc_payload) or "{}")
    if not payload:
        raise CardDropError("The card could not be read.")
    now = utcnow()
    drop.revealed_at = now
    drop.enc_payload = None
    drop.wiped_at = now
    audit.record(db, drop.company_id, actor_type="agent", actor_id=agent.id, actor_name=agent.name, event="card.manual_revealed", details={"request_id": pr.id, "card_last4": drop.last4})
    return payload
