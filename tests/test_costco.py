import json
from pathlib import Path

import pytest

from furnace.vendors import get_vendor

COSTCO = get_vendor("costco")
LABELS = Path(__file__).parent / "fixtures" / "costco_scope_labels.json"


@pytest.mark.parametrize(
    "url,canonical,key",
    [
        (
            "https://www.costco.com/p/-/harley-leather-swivel-accent-chair/4000262413",
            "https://www.costco.com/p/-/harley-leather-swivel-accent-chair/4000262413",
            "4000262413",
        ),
        (
            "https://www.costco.com/p/-/harley-leather-swivel-accent-chair/4000262413/",
            "https://www.costco.com/p/-/harley-leather-swivel-accent-chair/4000262413",
            "4000262413",
        ),
        # old form redirects to the new one; the item number is the same
        (
            "https://www.costco.com/Royal-Luxe-White-Down-Comforter.product.100535468.html",
            "https://www.costco.com/p/-/royal-luxe-white-down-comforter/100535468",
            "100535468",
        ),
        (
            "https://www.costco.com/acer-27%e2%80%9d-monitor.product.4000250000.html",
            "https://www.costco.com/p/-/acer-27-monitor/4000250000",
            "4000250000",
        ),
        ("http://costco.com/p/-/x/1", "https://www.costco.com/p/-/x/1", "1"),
    ],
)
def test_product_urls(url, canonical, key):
    ref = COSTCO.product_ref(url)
    assert (ref.url, ref.vendor_key) == (canonical, key)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.costco.com/sofas-sectionals.html",
        "https://www.costco.com/c/-/bed-pillows?attributes.fill-material=latex",
        "https://www.costco.com/warehouse-locations/w-jacksonville-fl-1294.html",
        "https://www.costco.ca/p/-/sofa/123",
        "https://evil.example/p/-/sofa/123",
        "ftp://www.costco.com/p/-/sofa/123",
    ],
)
def test_not_product_urls(url):
    assert COSTCO.product_ref(url) is None


def test_costco_extends_furniture_scope():
    hint = lambda u: COSTCO.scope(COSTCO.product_ref(u))  # noqa: E731
    assert hint("https://www.costco.com/p/-/pierson-6-drawer-dresser/1").in_scope
    # outdoor furniture is in scope (2026-12-12), Costco's outdoor brands too
    assert hint("https://www.costco.com/p/-/polywood-long-beach-barstool/2").in_scope
    assert not hint("https://www.costco.com/p/-/costco-shop-card/10024438").in_scope


def test_scope_against_breadcrumb_labels():
    """Slugs labelled from real Costco pages' breadcrumbs (furniture or not).
    Known misses are listed in the fixture with why; anything else is a regression."""
    data = json.loads(LABELS.read_text())
    wrong = []
    for item in data["labels"]:
        got = COSTCO.scope_rules.decide(item["slug"]).in_scope
        if got != item["furniture"] and item["slug"] not in data["known_misses"]:
            wrong.append((item["slug"], item["furniture"], item["breadcrumbs"]))
    assert wrong == []
