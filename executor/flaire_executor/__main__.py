from __future__ import annotations

import sys

from playwright.sync_api import sync_playwright

from .config import Config
from .runner import Runner
from .secrets import prompt_card


def selftest(url: str) -> None:
    """Open a checkout page and report what the executor can see. Types no card data and submits nothing."""
    from .adapters import adapter_for

    adapter = adapter_for(url)
    if adapter is None or not hasattr(adapter, "inspect"):
        raise SystemExit("no adapter with a selftest supports this url")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False)
        page = browser.new_context().new_page()
        info = adapter.inspect(page, url)
        browser.close()
    for k, v in info.items():
        print(f"{k}: {v}")


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "selftest":
        return selftest(sys.argv[2] if len(sys.argv) > 2 else "")
    if cmd != "run":
        raise SystemExit("usage: python -m flaire_executor run | selftest <checkout url>")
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
