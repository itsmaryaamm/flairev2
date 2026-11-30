from .payhip import PayhipAdapter
from .stripe_checkout import StripeCheckoutAdapter

ADAPTERS = [StripeCheckoutAdapter(), PayhipAdapter()]


def adapter_for(url: str):
    return next((a for a in ADAPTERS if a.matches(url)), None)
