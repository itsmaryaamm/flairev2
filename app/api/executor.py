"""V3 routes. Owner routes manage executors and see live payments. Executor routes are called only by the local executor with its own key."""
from __future__ import annotations

import hashlib

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core import audit
from app.core.crypto import encrypt
from app.core.db import get_db
from app.core.security import get_current_user, require_approver
from app.models import Company, LocalExecutor, PaymentJob, PurchaseRequest, User, utcnow
from app.v3 import V3Error, apply_event, aware, claim_next, new_executor_credentials

router = APIRouter()


class ExecutorIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    card_nickname: str | None = Field(default=None, max_length=80)
    card_network: str | None = Field(default=None, max_length=20)
    card_last4: str | None = Field(default=None, pattern=r"^\d{4}$")


class EventIn(BaseModel):
    state: str
    note: str | None = Field(default=None, max_length=300)
    merchant_amount_minor: int | None = Field(default=None, ge=0, le=100_000_000)
    merchant_currency: str | None = Field(default=None, min_length=3, max_length=3)
    merchant_ref: str | None = Field(default=None, max_length=200)


class ResolveIn(BaseModel):
    state: str
    note: str = Field(min_length=3, max_length=300)


def _ex_out(e: LocalExecutor) -> dict:
    online = bool(e.last_seen_at and (utcnow() - aware(e.last_seen_at)).total_seconds() < 90)
    return {"id": e.id, "name": e.name, "status": e.status, "online": online, "last_seen_at": e.last_seen_at, "card": {"nickname": e.card_nickname, "network": e.card_network, "last4": e.card_last4}}


def _job_out(db: Session, j: PaymentJob) -> dict:
    pr = db.get(PurchaseRequest, j.purchase_request_id)
    return {"id": j.id, "request_id": j.purchase_request_id, "state": j.state, "live": True, "merchant": pr.merchant, "agent_id": pr.agent_id, "amount": j.amount, "currency": j.currency,
            "merchant_amount_minor": j.merchant_amount_minor, "merchant_currency": j.merchant_currency, "merchant_ref": j.merchant_ref, "reserved": j.reserved, "events": j.events,
            "created_at": j.created_at, "updated_at": j.updated_at}


# ---------------- owner ----------------
@router.post("/executors", tags=["executor"])
def register_executor(body: ExecutorIn, user: User = Depends(require_approver), db: Session = Depends(get_db)):
    key, key_hash, secret = new_executor_credentials()
    ex = LocalExecutor(company_id=user.company_id, name=body.name, key_hash=key_hash, signing_secret_enc=encrypt(secret), card_nickname=body.card_nickname, card_network=body.card_network, card_last4=body.card_last4)
    db.add(ex)
    audit.record(db, user.company_id, actor_type="user", actor_id=user.id, actor_name=user.full_name, event="executor.registered", details={"name": body.name, "card_last4": body.card_last4})
    db.commit()
    return {**_ex_out(ex), "api_key": key, "signing_secret": secret, "note": "Shown once. Put both in the executor's local config, never in chat or a repository."}


@router.get("/executors", tags=["executor"])
def list_executors(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return [_ex_out(e) for e in db.query(LocalExecutor).filter(LocalExecutor.company_id == user.company_id).order_by(LocalExecutor.id).all()]


@router.post("/executors/{ex_id}/disable", tags=["executor"])
def disable_executor(ex_id: int, user: User = Depends(require_approver), db: Session = Depends(get_db)):
    ex = db.get(LocalExecutor, ex_id)
    if not ex or ex.company_id != user.company_id:
        raise HTTPException(404, "Executor not found")
    ex.status = "disabled"
    audit.record(db, user.company_id, actor_type="user", actor_id=user.id, actor_name=user.full_name, event="executor.disabled", details={"executor_id": ex.id})
    db.commit()
    return _ex_out(ex)


@router.get("/live-transactions", tags=["executor"])
def live_transactions(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    jobs = db.query(PaymentJob).filter(PaymentJob.company_id == user.company_id).order_by(PaymentJob.id.desc()).limit(100).all()
    return [_job_out(db, j) for j in jobs]


@router.post("/live-transactions/{job_id}/resolve", tags=["executor"])
def resolve_unknown(job_id: int, body: ResolveIn, user: User = Depends(require_approver), db: Session = Depends(get_db)):
    """An owner settles an UNKNOWN outcome after checking the bank statement. Flaire never retries an unknown payment by itself."""
    j = db.get(PaymentJob, job_id)
    if not j or j.company_id != user.company_id:
        raise HTTPException(404, "Not found")
    if j.state != "UNKNOWN" or body.state not in ("PAYMENT_CONFIRMED", "PAYMENT_DECLINED", "FAILED"):
        raise HTTPException(409, "Only an UNKNOWN payment can be resolved, to PAYMENT_CONFIRMED, PAYMENT_DECLINED or FAILED.")
    company = db.get(Company, user.company_id)
    try:
        apply_event(db, company, None, j, body.state, note=f"Owner checked the bank: {body.note}")
    except V3Error as e:
        raise HTTPException(409, str(e))
    audit.record(db, company.id, actor_type="user", actor_id=user.id, actor_name=user.full_name, event="payment.resolved_by_owner", details={"job_id": j.id, "state": body.state})
    db.commit()
    return _job_out(db, j)


# ---------------- executor ----------------
def get_executor(x_executor_key: str | None = Header(default=None), db: Session = Depends(get_db)) -> LocalExecutor:
    if not x_executor_key:
        raise HTTPException(401, "Executor key required")
    ex = db.query(LocalExecutor).filter(LocalExecutor.key_hash == hashlib.sha256(x_executor_key.encode()).hexdigest()).first()
    if not ex or ex.status != "active":
        raise HTTPException(401, "Executor key not valid")
    return ex


@router.post("/executor/claim", tags=["executor"])
def executor_claim(ex: LocalExecutor = Depends(get_executor), db: Session = Depends(get_db)):
    company = db.get(Company, ex.company_id)
    ex.last_seen_at = utcnow()
    job = claim_next(db, company, ex)
    db.commit()
    return {"job": job, "kill_switch": bool(company.kill_switch)}


@router.post("/executor/jobs/{job_id}/events", tags=["executor"])
def executor_event(job_id: int, body: EventIn, ex: LocalExecutor = Depends(get_executor), db: Session = Depends(get_db)):
    job = db.get(PaymentJob, job_id)
    if not job or job.company_id != ex.company_id:
        raise HTTPException(404, "Job not found")
    company = db.get(Company, ex.company_id)
    ex.last_seen_at = utcnow()
    try:
        apply_event(db, company, ex, job, body.state, note=body.note, merchant_amount_minor=body.merchant_amount_minor, merchant_currency=body.merchant_currency, merchant_ref=body.merchant_ref)
    except V3Error as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return {"state": job.state, "kill_switch": bool(company.kill_switch)}
