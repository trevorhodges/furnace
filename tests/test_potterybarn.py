import pytest

from furnace.vendors import get_vendor

POTTERYBARN = get_vendor("potterybarn")


@pytest.mark.parametrize(
    "url,canonical,key",
    [
        (
            "https://www.potterybarn.com/products/thea-upholstered-dining-chair-mp/",
            "https://www.potterybarn.com/products/thea-upholstered-dining-chair-mp/",
            "thea-upholstered-dining-chair-mp",
        ),
        # no trailing slash, http, bare host, query string, upper case
        (
            "http://potterybarn.com/products/Channing-Bookcase?cm_src=hp",
            "https://www.potterybarn.com/products/channing-bookcase/",
            "channing-bookcase",
        ),
        # encoded characters
        (
            "https://www.potterybarn.com/products/caf%C3%A9-table/",
            "https://www.potterybarn.com/products/caf-table/",
            "caf-table",
        ),
        # doubled and trailing hyphens stay as the sitemap lists them
        (
            "https://www.potterybarn.com/products/radley--flatweave-rug/",
            "https://www.potterybarn.com/products/radley--flatweave-rug/",
            "radley--flatweave-rug",
        ),
        (
            "https://www.potterybarn.com/products/baffle-box-featherbed-/",
            "https://www.potterybarn.com/products/baffle-box-featherbed-/",
            "baffle-box-featherbed-",
        ),
        # an outlet unit is its own URL and its own key
        (
            "https://www.potterybarn.com/products/open-box-segura-leather-dining-chair-2516874/",
            "https://www.potterybarn.com/products/open-box-segura-leather-dining-chair-2516874/",
            "open-box-segura-leather-dining-chair-2516874",
        ),
    ],
)
def test_product_urls(url, canonical, key):
    ref = POTTERYBARN.product_ref(url)
    assert (ref.url, ref.vendor_key) == (canonical, key)


@pytest.mark.parametrize(
    "url,hint",
    [
        (
            "https://www.potterybarn.com/products/thea-upholstered-dining-chair-mp/",
            "thea-upholstered-dining-chair",
        ),
        (
            "https://www.potterybarn.com/products/radley--flatweave-rug/",
            "radley-flatweave-rug",
        ),
        (
            "https://www.potterybarn.com/products/open-box-segura-leather-dining-chair-2516874/",
            "open-box-segura-leather-dining-chair",
        ),
        # a model year or size is part of the name
        (
            "https://www.potterybarn.com/products/moro-single-sink-vanity-42/",
            "moro-single-sink-vanity-42",
        ),
    ],
)
def test_hint(url, hint):
    assert POTTERYBARN.product_ref(url).hint == hint


@pytest.mark.parametrize(
    "url",
    [
        "https://www.potterybarn.com/shop/furniture/living-room-furniture/",
        "https://www.potterybarn.com/products/",
        "https://www.potterybarn.com/products/---/",
        "https://www.potterybarn.com/products/a/b/",
        "https://www.potterybarn.com/stores/us/ca/corte-madera/",
        "https://www.potterybarn.com/search/results.html?words=sofa",
        "https://www.potterybarn.ca/products/channing-bookcase/",
        "https://www.potterybarnkids.com/products/channing-bookcase/",
        "https://www.westelm.com/products/channing-bookcase/",
        "ftp://www.potterybarn.com/products/channing-bookcase/",
    ],
)
def test_not_product_urls(url):
    assert POTTERYBARN.product_ref(url) is None


@pytest.mark.parametrize(
    "slug,in_scope",
    [
        ("thea-upholstered-dining-chair-mp", True),
        ("tyler-roll-arm-upholstered-recliner", True),
        ("channing-keyhole-desk", True),
        ("malibu-fsc-teak-6-piece-sectional-set-20", True),
        ("aubrey-entryway-storage-bench", True),
        ("moro-single-sink-vanity-24-mp", True),
        ("cayman-kitchen-island", True),
        ("brooks-metal-triple-head-floor-lamp", False),
        ("ophelia-printed-lumbar-pillow", False),
        ("open-box-payson-upholstered-dining-chair-14839872", False),
        ("huntington-outdoor-collection-swatch", False),
        ("woven-outdoor-furniture-cantilever-umbrella-cover", False),
    ],
)
def test_scope(slug, in_scope):
    ref = POTTERYBARN.product_ref(f"https://www.potterybarn.com/products/{slug}/")
    assert POTTERYBARN.scope(ref).in_scope is in_scope
