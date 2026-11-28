"""Stripe hosted Checkout (checkout.stripe.com and merchants' branded Stripe Checkout pages).

The selectors below follow Stripe's public hosted Checkout page but have NOT been verified against the live page from this build environment.
Run `python -m flaire_executor selftest-stripe <url>` on a real checkout link and without submitting to check them first.
"""
from .form import FormCheckoutAdapter


class StripeCheckoutAdapter(FormCheckoutAdapter):
    name = "stripe_checkout"
    hosts = ("checkout.stripe.com",)
    sel = {
        "merchant": "[data-testid='business-link'], [data-testid='business-name'], .App-Overview .Text",
        "total": "[data-testid='product-summary-total-amount'], #ProductSummary-totalAmount, [data-testid='total-amount']",
        "email": "#email",
        "number": "#cardNumber",
        "expiry": "#cardExpiry",
        "cvc": "#cardCvc",
        "name": "#billingName",
        "submit": "[data-testid='hosted-payment-submit-button'], button.SubmitButton",
        "error": ".FieldError, [role='alert']",
    }
