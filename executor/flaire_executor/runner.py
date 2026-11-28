from __future__ import annotations

import json
import time

import httpx

from .adapters import adapter_for
from .adapters.base import Outcome
from .config import Config
from .protocol import JobRejected, NonceStore, verify_job
from .secrets import Card


class Runner:
    def __init__(self, cfg: Config, card: Card, adapter_lookup=adapter_for):
        self.cfg, self.card, self.lookup = cfg, card, adapter_lookup
        self.nonces = NonceStore(cfg.state_dir / "used_nonces.json")
        self.pending_file = cfg.state_dir / "pending_reports.json"
        self.http = httpx.Client(base_url=cfg.api_url + "/api/v1", headers={"X-Executor-Key": cfg.executor_key}, timeout=30)

    # ---- talking to the cloud
    def _post(self, path: str, body: dict | None = None) -> dict:
        r = self.http.post(path, json=body or {})
        r.raise_for_status()
        return r.json()

    def report(self, job_id: int, state: str, note: str = "", **extra) -> None:
        body = {"state": state, "note": self.card.redact(note)[:300], **{k: v for k, v in extra.items() if v is not None}}
        for attempt in range(5):
            try:
                r = self.http.post(f"/executor/jobs/{job_id}/events", json=body)
                if r.status_code == 409:
                    print(f"  cloud refused {state}: {r.json().get('detail')}")
                    return
                r.raise_for_status()
                return
            except httpx.HTTPError:
                time.sleep(2 * (attempt + 1))
        self._remember(job_id, body)  # never lose a final result: keep it on this computer and resend later

    def _remember(self, job_id: int, body: dict) -> None:
        self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        items = json.loads(self.pending_file.read_text()) if self.pending_file.exists() else []
        self.pending_file.write_text(json.dumps([*items, {"job_id": job_id, "body": body}]))

    def flush_pending(self) -> None:
        if not self.pending_file.exists():
            return
        items, keep = json.loads(self.pending_file.read_text()), []
        for it in items:
            try:
                self.http.post(f"/executor/jobs/{it['job_id']}/events", json=it["body"]).raise_for_status()
            except httpx.HTTPError:
                keep.append(it)
        self.pending_file.write_text(json.dumps(keep))

    # ---- one job
    def handle(self, job: dict, browser) -> Outcome | None:
        try:
            verified = verify_job(job, secret=self.cfg.signing_secret, executor_id=self.cfg.executor_id, allowed_hosts=self.cfg.allowed_hosts, nonces=self.nonces,
                                  hard_cap_minor=self.cfg.hard_cap_minor, allow_http_localhost=self.cfg.allow_http_localhost)
        except JobRejected as e:
            print(f"job {job.get('job_id')} refused: {e}")
            if job.get("job_id"):
                self.report(job["job_id"], "EXECUTING", "validating")
                self.report(job["job_id"], "FAILED", f"executor refused the job: {e}")
            return None
        adapter = self.lookup(verified["checkout_url"])
        self.nonces.use(verified["nonce"])  # burned before any card is touched: a job can never run twice
        if adapter is None:
            self.report(verified["job_id"], "EXECUTING", "validating")
            self.report(verified["job_id"], "FAILED", "no merchant adapter supports this checkout")
            return None
        jid = verified["job_id"]
        self.report(jid, "EXECUTING", f"executor started ({adapter.name})")
        ctx = browser.new_context(record_video_dir=None, record_har_path=None)  # no video, no traces, no HAR: they could capture card fields
        page = ctx.new_page()
        try:
            out = adapter.run(page, verified, self.card, lambda state, note: self.report(jid, state, note))
        except Exception as e:  # anything unexpected after the card may have been used is UNKNOWN unless nothing was submitted
            out = Outcome("UNKNOWN", f"executor error: {type(e).__name__}")
        finally:
            ctx.close()
        self.report(jid, out.state, out.note, merchant_amount_minor=out.amount_minor, merchant_currency=out.currency, merchant_ref=out.ref)
        print(f"job {jid}: {out.state} {self.card.redact(out.note)}")
        return out

    def loop(self, browser) -> None:
        print(f"Flaire executor ready. Card ****{self.card.last4}. Waiting for approved purchases. Ctrl+C to stop.")
        while True:
            try:
                self.flush_pending()
                res = self._post("/executor/claim")
                if res.get("job"):
                    self.handle(res["job"], browser)
                    continue
            except httpx.HTTPError as e:
                print("cloud not reachable:", type(e).__name__)
            time.sleep(self.cfg.poll_seconds)
