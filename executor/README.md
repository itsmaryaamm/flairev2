# Flaire local payment executor (V3, real money)

The executor runs on your own computer. It is the only place the real card exists, in memory, typed in each time you start it.
The Flaire cloud approves purchases and queues signed jobs. It never sees a card number. The AI agent never sees one either.

## What it does for each job
1. Verifies the job itself: HMAC signature, this executor's id, not expired, never run before (nonces are remembered on disk), https checkout, host on your allowed list, amount under its own ceiling.
2. Opens the checkout in a visible browser, reads the merchant name and total, and stops before entering any card detail if either does not match what Flaire approved.
3. Enters the card, submits, then reads the real result from the page. A click is never treated as success.
4. Bank authentication (3D Secure) is never bypassed. It reports `AUTHENTICATION_REQUIRED`, leaves the window open for you to finish, then reports the result.
5. Anything unclear is `UNKNOWN`. Nothing is retried automatically, so a charge can never be duplicated by a retry.

No video, traces, HAR files or screenshots are recorded. Card values are redacted from anything sent to the cloud.

## Setup
```bash
cd executor
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt && playwright install chromium
```
In the Flaire dashboard open **Live payments**, register the executor, and copy the three values shown once. Then:
```bash
export FLAIRE_API_URL=https://<your-v3-api>.onrender.com
export FLAIRE_EXECUTOR_ID=1
export FLAIRE_EXECUTOR_KEY=fxk_...
export FLAIRE_SIGNING_SECRET=fxs_...
export FLAIRE_ALLOWED_HOSTS=checkout.stripe.com        # only the merchant hosts you trust
python -m flaire_executor run                           # asks for the card, in memory only
```
Optional: `FLAIRE_HARD_CAP_MINOR` (default 2000 = SAR 20, the executor's own ceiling), `FLAIRE_HEADLESS=1` (not recommended: you may need to finish bank authentication), `FLAIRE_STATE_DIR`.
The computer must stay on and the executor running. Use a dedicated low balance card.

## Cloud side
Environment variables on the API: `V3_REAL_MONEY=true`, `V3_HARD_CAP_PER_PURCHASE=2000` (SAR halalas), `V3_JOB_TTL_MINUTES=20`, plus the usual `JWT_SECRET`, `APP_ENCRYPTION_KEY`, `DATABASE_URL`.
See `render.v3.yaml`. The agent calls `request_purchase` with a `checkout_url`, then `execute_purchase` or `get_purchase_status`.

## Tests (no real money)
`python -m pytest tests/test_v3.py tests/test_executor.py` runs the backend and the executor against a local mock shop in a real browser: confirmed payment, bank decline, wrong merchant, total too high, bank authentication.

## Not verified
- The Stripe Checkout selectors in `adapters/stripe_checkout.py` follow Stripe's public hosted page but were not tested against a live Stripe page from the build environment. Test the first real checkout link with a decline card before trusting it.
- Merchant terms: check that the merchant allows automated checkout before using it.
- Not PCI DSS certified and makes no such claim. The cloud holds no card data; the executor holds it in memory on your computer only.
- Passkey approval, hosted execution and real one-time virtual cards are future work.
