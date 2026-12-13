import pytest

from furnace.vendors import get_vendor

WESTELM = get_vendor("westelm")


@pytest.mark.parametrize(
    "url,canonical,key",
    [
        (
            "https://www.westelm.com/products/hyde-dining-chair-h12159/",
            "https://www.westelm.com/products/hyde-dining-chair-h12159/",
            "hyde-dining-chair-h12159",
        ),
        # no trailing slash, http, bare host, query string, upper case
        (
            "http://westelm.com/products/Marin-Sofa-h6955?pkey=sofas",
            "https://www.westelm.com/products/marin-sofa-h6955/",
            "marin-sofa-h6955",
        ),
        # encoded characters
        (
            "https://www.westelm.com/products/caf%C3%A9-table-d100/",
            "https://www.westelm.com/products/caf-table-d100/",
            "caf-table-d100",
        ),
        # an outlet unit is its own URL and its own key
        (
            "https://www.westelm.com/products/chip-dent-hyde-dining-chair-h12159-13677190/",
            "https://www.westelm.com/products/chip-dent-hyde-dining-chair-h12159-13677190/",
            "chip-dent-hyde-dining-chair-h12159-13677190",
        ),
        # products with no code
        (
            "https://www.westelm.com/products/gift-card/",
            "https://www.westelm.com/products/gift-card/",
            "gift-card",
        ),
    ],
)
def test_product_urls(url, canonical, key):
    ref = WESTELM.product_ref(url)
    assert (ref.url, ref.vendor_key) == (canonical, key)


def test_shared_code_is_not_the_key():
    """Unrelated products end in the same code, so the slug is the key."""
    a = WESTELM.product_ref(
        "https://www.westelm.com/products/hyde-dining-chair-h12159/"
    )
    b = WESTELM.product_ref(
        "https://www.westelm.com/products/build-your-own-dennett-modular-shelving-h12159/"
    )
    assert a.vendor_key != b.vendor_key


@pytest.mark.parametrize(
    "url",
    [
        "https://www.westelm.com/shop/furniture/all-living-room/",
        "https://www.westelm.com/products/",
        "https://www.westelm.com/products/a/b/",
        "https://www.westelm.com/stores/us/ny/brooklyn/",
        "https://www.westelm.com/search/results.html?words=sofa",
        "https://www.westelm.ca/products/marin-sofa-h6955/",
        "https://www.potterybarn.com/products/marin-sofa-h6955/",
        "ftp://www.westelm.com/products/marin-sofa-h6955/",
    ],
)
def test_not_product_urls(url):
    assert WESTELM.product_ref(url) is None


@pytest.mark.parametrize(
    "slug,in_scope",
    [
        ("hyde-dining-chair-h12159", True),
        ("parquet-3-drawer-dresser-2126", True),
        ("mp-orelien-teak-outdoor-side-table-20-mp150", True),
        ("keira-nightstand-h8798", True),
        ("cap-table-lamp-63-w4856", False),
        ("striated-fairisle-pillow-cover-0366", False),
        ("chip-dent-hyde-dining-chair-h12159-13677190", False),
        ("open-box-build-your-own-andes-sectional-blackened-brass-h13383-27124", False),
        ("anton-collection-wood-swatches", False),
        ("egift-card", False),
    ],
)
def test_scope(slug, in_scope):
    ref = WESTELM.product_ref(f"https://www.westelm.com/products/{slug}/")
    assert WESTELM.scope(ref).in_scope is in_scope
