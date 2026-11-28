"""Independent validation of a job from the Flaire cloud. The executor trusts nothing it has not verified itself."""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from pathlib import Path
from urllib.parse import urlparse


class JobRejected(Exception):
    pass


def sign(secret: str, payload: dict) -> str:
    return hmac.new(secret.encode(), json.dumps(payload, sort_keys=True, separators=(",", ":")).encode(), hashlib.sha256).hexdigest()


class NonceStore:
    """Remembers every job nonce ever run, so a replayed job is refused even if the cloud is tricked into resending it."""

    def __init__(self, path: Path):
        self.path = path
        try:
            self.seen: dict[str, float] = json.loads(path.read_text()) if path.exists() else {}
        except (OSError, ValueError):
            self.seen = {}

    def use(self, nonce: str) -> None:
        self.seen[nonce] = time.time()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.seen))


def verify_job(job: dict, *, secret: str, executor_id: int, allowed_hosts: set[str], nonces: NonceStore, hard_cap_minor: int, now: float | None = None,
               allow_http_localhost: bool = False) -> dict:
    """Returns the signed payload (without the signature) or raises JobRejected with the reason."""
    now = now if now is not None else time.time()
    job = dict(job)
    sig = job.pop("signature", None)
    if not sig or not hmac.compare_digest(sig, sign(secret, job)):
        raise JobRejected("signature does not match")
    if job.get("executor_id") != executor_id:
        raise JobRejected("job is for another executor")
    if not (job["issued_at"] - 60 <= now <= job["expires_at"]):
        raise JobRejected("job is expired or not yet valid")
    if job["nonce"] in nonces.seen:
        raise JobRejected("job was already run")
    u = urlparse(job["checkout_url"])
    local = allow_http_localhost and u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost")
    if u.scheme != "https" and not local:
        raise JobRejected("checkout is not https")
    host = (u.hostname or "").lower()
    if host not in allowed_hosts and not any(host.endswith("." + h) for h in allowed_hosts):
        raise JobRejected(f"merchant host {host} is not in this executor's allowed hosts")
    if not isinstance(job.get("max_amount_minor"), int) or job["max_amount_minor"] <= 0 or job["max_amount_minor"] > hard_cap_minor:
        raise JobRejected("amount is missing or above this executor's own ceiling")
    if job.get("currency") != "SAR":
        raise JobRejected("unsupported currency")
    return job
