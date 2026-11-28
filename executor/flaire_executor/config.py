from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Config:
    api_url: str
    executor_key: str = field(repr=False)
    signing_secret: str = field(repr=False)
    executor_id: int
    allowed_hosts: set[str]
    hard_cap_minor: int = 2000
    headed: bool = True
    state_dir: Path = Path.home() / ".flaire-executor"
    poll_seconds: int = 5
    allow_http_localhost: bool = False

    @classmethod
    def from_env(cls) -> "Config":
        need = ("FLAIRE_API_URL", "FLAIRE_EXECUTOR_KEY", "FLAIRE_SIGNING_SECRET", "FLAIRE_EXECUTOR_ID", "FLAIRE_ALLOWED_HOSTS")
        missing = [k for k in need if not os.environ.get(k)]
        if missing:
            raise SystemExit("Missing environment variables: " + ", ".join(missing))
        return cls(api_url=os.environ["FLAIRE_API_URL"].rstrip("/"), executor_key=os.environ["FLAIRE_EXECUTOR_KEY"], signing_secret=os.environ["FLAIRE_SIGNING_SECRET"],
                   executor_id=int(os.environ["FLAIRE_EXECUTOR_ID"]), allowed_hosts={h.strip().lower() for h in os.environ["FLAIRE_ALLOWED_HOSTS"].split(",") if h.strip()},
                   hard_cap_minor=int(os.environ.get("FLAIRE_HARD_CAP_MINOR", "2000")), headed=os.environ.get("FLAIRE_HEADLESS") != "1",
                   state_dir=Path(os.environ.get("FLAIRE_STATE_DIR", str(Path.home() / ".flaire-executor"))))
