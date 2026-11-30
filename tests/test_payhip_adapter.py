from executor.flaire_executor.adapters import adapter_for
from executor.flaire_executor.adapters.payhip import PayhipAdapter

URL = "https://payhip.com/buy?s=1&pwyw%5Bm8va0%5D=2.99&cart_links%5B%5D=m8va0&qty%5Bm8va0%5D=1"


def test_matches_only_payhip_checkout_pages():
    assert isinstance(adapter_for(URL), PayhipAdapter)
    assert adapter_for("https://payhip.com/b/m8va0") is None
    assert adapter_for("https://payhip.com.evil.example/buy?x=1") is None


def test_reads_merchant_and_total():
    a = PayhipAdapter()
    assert a.merchant_from_title("Checkout - Jules Kelley Books") == "Jules Kelley Books"
    assert a.usd_total("Subtotal\n$2.99\nTaxes\n$0.00\nTotal\nUSD\n$2.99") == (299, "USD")
    assert a.usd_total("nothing here") is None
