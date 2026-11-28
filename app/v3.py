"""V3 real money. Flaire decides; a local executor on the owner's computer pays with the owner's own card.

The cloud never sees card data. After the policy engine approves a purchase, a signed, single-use, expiring PaymentJob is queued.
The executor verifies that signature itself, checks the checkout page against the approved amount, pays, and reports what actually
happened. Nothing is marked paid until the executor reports a payment confirmed by the merchant or bank.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from datetime import timedelta
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from app.core import audit
from app.core.config import get_settings
from app.core.crypto import decrypt, encrypt
from app.models import Agent, Card, Company, LocalExecutor, PaymentJob, PurchaseRequest, Transaction, utcnow

STATES = ["REQUESTED", "POLICY_REJECTED", "AWAITING_APPROVAL", "AUTHORIZED", "EXECUTING", "AUTHENTICATION_REQUIRED", "PAYMENT_SUBMITTED",
          "PAYMENT_DECLINED", "PAYMENT_CONFIRMED", "FULFILLMENT_CONFIRMED", "FAILED", "CANCELLED", "UNKNOWN"]
TRANSITIONS = {
    "AUTHORIZED": {"EXECUTING", "CANCELLED", "FAILED"},
    "EXECUTING": {"AUTHENTICATION_REQUIRED", "PAYMENT_SUBMITTED", "FAILED", "UNKNOWN", "CANCELLED"},
    "AUTHENTICATION_REQUIRED": {"EXECUTING", "PAYMENT_SUBMITTED", "FAILED", "CANCELLED", "UNKNOWN"},
    "PAYMENT_SUBMITTED": {"PAYMENT_DECLINED", "PAYMENT_CONFIRMED", "AUTHENTICATION_REQUIRED", "UNKNOWN"},
    "PAYMENT_CONFIRMED": {"FULFILLMENT_CONFIRMED"},
    "UNKNOWN": {"PAYMENT_CONFIRMED", "PAYMENT_DECLINED", "FAILED"},  # an owner or a later executor report settles it; never an automatic retry
}
TERMINAL = {"PAYMENT_DECLINED", "FULFILLMENT_CONFIRMED", "FAILED", "CANCELLED", "POLICY_REJECTED"}
RELEASES = {"PAYMENT_DECLINED", "CANCELLED"}  # money returns to the budget only when no charge can exist
FX_TOLERANCE = 0.03


class V3Error(ValueError):
    pass


def aware(dt):
    """SQLite hands datetimes back without a timezone; Postgres keeps it. Treat both as UTC."""
    from datetime import timezone
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def new_executor_credentials() -> tuple[str, str, str]:
    """(api_key, key_hash, signing_secret). Both secrets are shown to the owner once."""
    key = "fxk_" + secrets.token_urlsafe(24)
    return key, hashlib.sha256(key.encode()).hexdigest(), "fxs_" + secrets.token_urlsafe(32)


def sign_job(secret: str, payload: dict) -> str:
    return hmac.new(secret.encode(), json.dumps(payload, sort_keys=True, separators=(",", ":")).encode(), hashlib.sha256).hexdigest()


def validate_checkout_url(url: str) -> str:
    u = urlparse((url or "").strip())
    if u.scheme != "https" or not u.hostname or "." not in u.hostname or re.fullmatch(r"[\d.]+", u.hostname) or u.username or u.password:
        raise V3Error("checkout_url must be a normal https link to the merchant's checkout page.")
    return url.strip()[:1000]


def job_payload(job: PaymentJob, ex: LocalExecutor, pr: PurchaseRequest) -> dict:
    s = get_settings()
    return {"job_id": job.id, "request_id": pr.id, "executor_id": ex.id, "nonce": job.nonce, "merchant": pr.merchant, "checkout_url": job.checkout_url,
            "max_amount_minor": job.amount, "currency": job.currency, "fx_sar_per_usd": s.fx_sar_usd, "fx_tolerance": FX_TOLERANCE,
            "issued_at": int(aware(job.created_at).timestamp()), "expires_at": int(aware(job.expires_at).timestamp())}


def _reserve(db: Session, pr: PurchaseRequest, sign: int) -> None:
    from app.models import Department
    agent = db.get(Agent, pr.agent_id)
    dept = db.get(Department, pr.department_id)
    if dept:
        dept.spent_this_period = max(0, (dept.spent_this_period or 0) + sign * pr.amount)
    if agent:
        agent.spent_this_period = max(0, (agent.spent_this_period or 0) + sign * pr.amount)


def create_job(db: Session, company: Company, pr: PurchaseRequest) -> PaymentJob | None:
    """Called once the engine has approved. Reserves the amount so parallel agents cannot overspend, then queues the job."""
    s = get_settings()
    existing = db.query(PaymentJob).filter(PaymentJob.purchase_request_id == pr.id).first()
    if existing:
        return existing  # idempotent: the same request never produces two jobs
    url = ((pr.decision or {}).get("v3") or {}).get("checkout_url")
    if not url:
        pr.status = "failed"
        pr.decision = {**pr.decision, "payment_error": "Real payments need a checkout_url. None was given."}
        return None
    if pr.amount > s.v3_hard_cap_per_purchase:
        pr.status = "failed"
        pr.decision = {**pr.decision, "payment_error": f"Over the live payment ceiling of SAR {s.v3_hard_cap_per_purchase / 100:,.2f} per purchase."}
        audit.record(db, company.id, actor_type="system", actor_id=None, actor_name="payment-service", event="payment.rejected", details={"request_id": pr.id, "reasons": ["live ceiling"]})
        return None
    job = PaymentJob(company_id=company.id, purchase_request_id=pr.id, state="AUTHORIZED", checkout_url=url, amount=pr.amount, currency=company.currency or "SAR",
                     nonce=secrets.token_hex(16), events=[{"state": "AUTHORIZED", "at": utcnow().isoformat()}], expires_at=utcnow() + timedelta(minutes=s.v3_job_ttl_minutes))
    db.add(job)
    _reserve(db, pr, +1)
    pr.status = "authorized"
    audit.record(db, company.id, actor_type="system", actor_id=None, actor_name="payment-service", event="payment.job_queued", details={"request_id": pr.id, "amount": pr.amount, "host": urlparse(url).hostname})
    db.flush()
    return job


def claim_next(db: Session, company: Company, ex: LocalExecutor) -> dict | None:
    if company.kill_switch or ex.status != "active":
        return None
    now = utcnow()
    for job in db.query(PaymentJob).filter(PaymentJob.company_id == company.id, PaymentJob.state == "AUTHORIZED").order_by(PaymentJob.id).all():
        pr = db.get(PurchaseRequest, job.purchase_request_id)
        if aware(job.expires_at) < now:
            _move(db, company, job, pr, "FAILED", note="expired before an executor picked it up")
            continue
        job.executor_id = ex.id
        payload = job_payload(job, ex, pr)
        return {**payload, "signature": sign_job(decrypt(ex.signing_secret_enc) or "", payload)}
    return None


def _move(db: Session, company: Company, job: PaymentJob, pr: PurchaseRequest, to: str, *, note: str | None = None, **info) -> None:
    if to != job.state and to not in TRANSITIONS.get(job.state, set()):
        raise V3Error(f"Cannot go from {job.state} to {to}.")
    frm = job.state
    job.state = to
    job.updated_at = utcnow()
    job.events = [*(job.events or []), {"state": to, "at": utcnow().isoformat(), "note": (note or "")[:300], **{k: v for k, v in info.items() if v is not None}}]
    if to in RELEASES and job.reserved:
        _reserve(db, pr, -1)
        job.reserved = False
    if to == "FAILED" and frm in ("AUTHORIZED", "EXECUTING") and job.reserved:  # nothing was ever submitted, so no charge can exist
        _reserve(db, pr, -1)
        job.reserved = False
    pr.status = {"PAYMENT_CONFIRMED": "completed", "FULFILLMENT_CONFIRMED": "completed", "PAYMENT_DECLINED": "failed", "FAILED": "failed", "CANCELLED": "failed",
                 "UNKNOWN": "unknown", "AUTHENTICATION_REQUIRED": "authentication_required"}.get(to, "executing" if to in ("EXECUTING", "PAYMENT_SUBMITTED") else pr.status)
    if note and to in ("FAILED", "PAYMENT_DECLINED", "CANCELLED"):
        pr.decision = {**pr.decision, "payment_error": note[:300]}
    audit.record(db, company.id, actor_type="executor", actor_id=job.executor_id, actor_name="local-executor", event=f"payment.{to.lower()}", details={"request_id": pr.id, "job_id": job.id, "note": (note or "")[:300]})


def _real_card(db: Session, company: Company, ex: LocalExecutor | None) -> Card:
    card = db.query(Card).filter(Card.company_id == company.id, Card.provider == "real_card").first()
    if not card:
        card = Card(company_id=company.id, label=(ex.card_nickname if ex and ex.card_nickname else "Dedicated bank card"), provider="real_card", last4=(ex.card_last4 if ex and ex.card_last4 else "0000"),
                    currency=company.currency or "SAR", credit_limit=0, available_balance=0, status="active")
        db.add(card)
        db.flush()
    return card


def apply_event(db: Session, company: Company, ex: LocalExecutor | None, job: PaymentJob, state: str, *, note: str | None = None, merchant_amount_minor: int | None = None,
                merchant_currency: str | None = None, merchant_ref: str | None = None) -> PaymentJob:
    if state not in STATES or state in ("REQUESTED", "POLICY_REJECTED", "AWAITING_APPROVAL", "AUTHORIZED"):
        raise V3Error("That state cannot be reported by an executor.")
    if ex is not None and job.executor_id not in (None, ex.id):
        raise V3Error("This job belongs to another executor.")
    pr = db.get(PurchaseRequest, job.purchase_request_id)
    if state == "EXECUTING" and job.state == "AUTHORIZED":
        if company.kill_switch:
            raise V3Error("Kill switch is on.")
        if aware(job.expires_at) < utcnow():
            _move(db, company, job, pr, "FAILED", note="expired")
            return job
    if merchant_amount_minor is not None:
        job.merchant_amount_minor, job.merchant_currency = merchant_amount_minor, (merchant_currency or "").upper() or None
    if merchant_ref:
        job.merchant_ref = merchant_ref[:200]
    _move(db, company, job, pr, state, note=note, merchant_amount_minor=merchant_amount_minor, merchant_currency=merchant_currency, merchant_ref=merchant_ref)
    if state == "PAYMENT_CONFIRMED":
        card = _real_card(db, company, ex)
        tx = Transaction(company_id=company.id, purchase_request_id=pr.id, card_id=card.id, provider="real_card", provider_ref=(job.merchant_ref or f"job_{job.id}")[:200], amount=pr.amount,
                         currency=pr.currency, merchant=pr.merchant, status="settled")
        db.add(tx)
        db.flush()
        pr.transaction_id = tx.id
        over = merchant_amount_minor is not None and not within_authorization(job, merchant_amount_minor, merchant_currency)
        if over:
            audit.record(db, company.id, actor_type="system", actor_id=None, actor_name="payment-service", event="payment.amount_mismatch", details={"request_id": pr.id, "job_id": job.id, "merchant_amount_minor": merchant_amount_minor, "merchant_currency": merchant_currency})
    elif state == "PAYMENT_DECLINED":
        card = _real_card(db, company, ex)
        tx = Transaction(company_id=company.id, purchase_request_id=pr.id, card_id=card.id, provider="real_card", provider_ref=f"job_{job.id}", amount=pr.amount, currency=pr.currency,
                         merchant=pr.merchant, status="declined", decline_reason=(note or "Declined by the card issuer")[:300])
        db.add(tx)
        db.flush()
        pr.transaction_id = tx.id
    return job


def within_authorization(job: PaymentJob, amount_minor: int, currency: str | None) -> bool:
    s = get_settings()
    cur = (currency or job.currency).upper()
    sar = amount_minor if cur == "SAR" else int(round(amount_minor * s.fx_sar_usd)) if cur == "USD" else None
    return sar is not None and sar <= int(job.amount * (1 + FX_TOLERANCE))


def cancel_job(db: Session, company: Company, pr: PurchaseRequest) -> bool:
    job = db.query(PaymentJob).filter(PaymentJob.purchase_request_id == pr.id).first()
    if job and job.state == "AUTHORIZED":
        _move(db, company, job, pr, "CANCELLED", note="Cancelled before execution")
        return True
    if not job and pr.status in ("pending_approval",):
        pr.status = "rejected"
        return True
    return False


def view(job: PaymentJob | None, pr: PurchaseRequest) -> dict:
    return {"state": job.state if job else {"pending_approval": "AWAITING_APPROVAL", "denied": "POLICY_REJECTED"}.get(pr.status, "REQUESTED"), "live": True, "reserved": bool(job and job.reserved),
            "merchant_amount_minor": job.merchant_amount_minor if job else None, "merchant_currency": job.merchant_currency if job else None, "merchant_ref": job.merchant_ref if job else None}
