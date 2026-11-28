from __future__ import annotations

import sys

from playwright.sync_api import sync_playwright

from .config import Config
from .runner import Runner
from .secrets import prompt_card


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd != "run":
        raise SystemExit("usage: python -m flaire_executor run")
    cfg = Config.from_env()
    card = prompt_card()
    runner = Runner(cfg, card)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=not cfg.headed)
        try:
            runner.loop(browser)
        except KeyboardInterrupt:
            pass
        finally:
            card.wipe()
            browser.close()


if __name__ == "__main__":
    main()
