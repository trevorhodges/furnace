"""Pottery Barn (www.potterybarn.com).

Checked 2026-12-12:
- Same platform as West Elm (both Williams-Sonoma). A plain request from this
  machine gets a 403 "Restricted Access" page for robots.txt and the site's
  pages; files under /netstorage/, the sitemaps included, come through plain
  HTTP.
- robots.txt (read through Jina) allows /products/ for every user agent. Its
  rules for all agents cover account, checkout, quicklook and similar paths;
  no product URL in the sitemap matches them. It names seven sitemap indexes;
  only product-sitemap-index.xml lists products.
- netstorage/sitemaps/product-sitemap-index.xml has one child,
  product-sitemap-1.xml.gz, listing 17,128 products as
  https://www.potterybarn.com/products/<slug>/, all on www, all with a
  trailing slash, no duplicates.
- Slugs carry no product id (thea-upholstered-dining-chair-mp, tyler-roll-arm-
  upholstered-recliner), so the whole slug is the vendor key. A renamed product
  will look like a new one. 2,708 slugs end in -mp (meaning unconfirmed;
  only one also exists without it). It is dropped from the hint, kept in the
  key and URL.
- 3,860 URLs are single outlet units of a product listed elsewhere:
  open-box-<slug>-<unit>. They stay in the catalog, out of scope.
- The canonical URL keeps the trailing slash, as the sitemap lists it, and the
  slug's hyphens as listed: 16 slugs have doubled or trailing ones
  (radley--flatweave-rug), and collapsing them may not name a page.
- 5,252 of 17,128 products in scope, bath vanities and kitchen islands
  (~180) included.
- Fetcher probe, 10 furniture pages: http 2 of 2 blocked (403 "Restricted
  Access"); jina not tried (it got a 403 at West Elm, same CDN); chrome 10 of
  10 ok (0.7-1.3 MB, real titles). 9 carry JSON-LD Product with a price; the
  tenth (lakewood-rope-swivel-outdoor-dining-chair) is a real page with its
  name and breadcrumbs but no Product JSON-LD and no add-to-cart, apparently
  unavailable. Images come from assets.pbimgs.com.
- Pace: at 90s apart (~40 an hour) the first full fetch ran clean for ~4
  hours (182 pages), then got 403s mixed with real pages until it stopped
  (2026-12-13 10:06-11:40 UTC). West Elm, same CDN and machine, ran clean
  meanwhile, so the limit is per site. After an hour's pause, 20 of 20 came
  through at 150s apart. At 150s it ran clean ~1.5 hours (13:37-15:01), then
  403s mixed with ok again, and West Elm was blocked from 15:18 too: the limit
  may count all Williams-Sonoma traffic from this machine. At 180s, after a
  5.5-hour pause, it ran clean ~1.5 hours (31 pages, 21:15-22:40) and was
  blocked again, while West Elm ran clean throughout. Since the first block,
  each run lasts ~1.5-2 hours whatever the pace: more like a distrusted
  browser session than a rate limit. Unresolved (ING-035).
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Optional
from urllib.parse import unquote, urlsplit

from furnace.discovery.model import FetchPlan, ProductRef, RetryPolicy, SitemapSource
from furnace.discovery.scope import FURNITURE
from furnace.vendors.base import Vendor, has_product_json_ld

_HOSTS = {"www.potterybarn.com", "potterybarn.com"}
_PRODUCT = re.compile(r"^/products/(?P<slug>[^/]+)/?$")
# the multi-SKU marker, and an outlet unit's number
_SUFFIX = re.compile(r"-(mp|\d{5,})$")


class PotteryBarn(Vendor):
    name = "potterybarn"
    display_name = "Pottery Barn"
    sources = [
        SitemapSource(
            start="https://www.potterybarn.com/netstorage/sitemaps/product-sitemap-index.xml",
            follow=r"/product-sitemap-\d+\.xml(\.gz)?$",
        )
    ]
    discovery_fetch = FetchPlan(fetcher="http", delay_s=5.0, jitter=0.3)
    # Zyte's browser mode, from 2026-12-14. In a probe 29 of 30 pages were
    # complete, with the same JSON-LD variants, images and swatches as Chrome;
    # the 30th was a half-rendered 200, which page_complete rejects, so it is
    # retried. Zyte's plain mode gets a page without the product: the JSON-LD is
    # added by JavaScript. Zyte rotates IPs and bills only for success, so: 8 at
    # a time, 3 tries per page, and give up on Zyte if more than a quarter of 20
    # pages fail all three.
    page_fetch = FetchPlan(
        fetcher="zyte",
        options={"mode": "browser", "retries": 2},
        concurrency=8,
        delay_s=1.0,
        jitter=0.5,
        max_delay_s=60.0,
        attempts=3,
        give_up_above=0.25,
        give_up_window=20,
    )
    # Then real Chrome on this machine, slowly.
    # Plain HTTP gets a 403 (2026-12-12); real Chrome got 10 of 10. Its own
    # profile, so it can run beside Costco's and West Elm's. ~20 pages an hour:
    # at 90s and 150s apart the site began to block after 1.5-4 hours.
    page_fallbacks = (
        FetchPlan(
            fetcher="chrome",
            options={"profile": "potterybarn"},
            concurrency=1,
            delay_s=180.0,
            jitter=0.5,
            max_delay_s=300.0,
            stop_after_failures=5,
            give_up_above=0.5,
            give_up_window=8,
        ),
    )
    retry = RetryPolicy(retry_after=timedelta(hours=6), max_failures=5)

    scope_rules = FURNITURE.extend(
        exclude=[
            # single outlet units of products listed in their own right
            "open box",
            "gift card",
            "egift card",
            "swatch",
        ],
    )

    def page_complete(self, body: bytes) -> bool:
        return has_product_json_ld(body)

    def product_ref(self, url: str) -> Optional[ProductRef]:
        parts = urlsplit(url.strip())
        if parts.scheme not in ("http", "https") or parts.netloc.lower() not in _HOSTS:
            return None
        match = _PRODUCT.match(parts.path)
        if not match:
            return None
        # Hyphens stay as listed: some slugs have doubled or trailing ones
        # (radley--flatweave-rug, baffle-box-featherbed-), and the sitemap's
        # form is the page's address.
        slug = re.sub(r"[^a-z0-9-]+", "", unquote(match["slug"]).lower())
        words = re.sub(r"-+", "-", slug).strip("-")
        if not words:
            return None
        return ProductRef(
            url=f"https://www.potterybarn.com/products/{slug}/",
            vendor_key=slug,
            hint=_SUFFIX.sub("", words),
        )
