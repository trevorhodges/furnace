"""West Elm (www.westelm.com).

Checked 2026-12-12:
- A plain request from this machine gets a 403 "Restricted Access" page for
  robots.txt and the site's pages, the block page of the CDN in front of the
  site. Files under /netstorage/, the sitemaps included, come through plain HTTP.
- robots.txt (read through Jina) allows product pages for every user agent.
  It names netstorage/sitemaps/product-sitemap-index.xml, whose one child,
  product-sitemap-1.xml.gz, lists ~15,700 products as
  https://www.westelm.com/products/<slug>-<code>/. The other indexes list
  categories, facets, stores and editorial pages.
- The trailing code (h12159, d1338, mp162, 2126) is not a product id: unrelated
  products share it (hyde-dining-chair-h12159, a Harris sectional and a Dennett
  shelf all end in h12159). So the whole slug segment is the vendor key. A
  renamed product will look like a new one.
- ~1,800 URLs are single outlet units of a product listed elsewhere:
  chip-dent-<slug>-<code>-<unit> and open-box-<slug>-<code>-<unit>. They stay in
  the catalog, out of scope.
- The canonical URL keeps the trailing slash, as the sitemap lists it, so a
  fetch doesn't need a redirect.
- Fetcher probe, 10 furniture pages: http 2 of 2 blocked (403), jina 4 of 4
  blocked (403, stopped there), chrome 10 of 10 ok (0.7-1.3 MB, JSON-LD, real
  titles). The first page in a fresh profile shows an email sign-up dialog over
  the page; the content is all there.
- Pages carry JSON-LD Product, or ProductGroup with hasVariant capped at 10
  SKUs (each with price, stock and two images). All option values (fabric
  swatches, sizes such as 33" / 39" depth) are in the HTML pickers, without
  their SKUs or prices. Images come from assets.weimgs.com, which plain HTTP
  downloads; -o.jpg in JSON-LD is 710 px, -z.jpg the same shot at 1000 px.
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Optional
from urllib.parse import unquote, urlsplit

from furnace.discovery.model import FetchPlan, ProductRef, RetryPolicy, SitemapSource
from furnace.discovery.scope import FURNITURE
from furnace.vendors.base import Vendor, has_product_json_ld

_HOSTS = {"www.westelm.com", "westelm.com"}
_PRODUCT = re.compile(r"^/products/(?P<slug>[^/]+)/?$")
# the trailing code, and an outlet unit's number after it
_CODE = re.compile(r"-[a-z]{0,3}\d+(-\d+)?$")


class WestElm(Vendor):
    name = "westelm"
    display_name = "West Elm"
    sources = [
        SitemapSource(
            start="https://www.westelm.com/netstorage/sitemaps/product-sitemap-index.xml",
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
    # Plain HTTP and Jina get a 403 (2026-12-12); real Chrome got 10 of 10. Its
    # own profile, so it can run beside Costco's. At 90s, 5 pages in a row got a
    # 403 after 223 good ones (2026-12-13); after an hour's wait 120s got
    # through, then stopped on 403s again while Pottery Barn ran: the two
    # Williams-Sonoma sites seem to share one limit. But at 180s, alone, it
    # blocked again after ~50 pages: each session gets 50-220 pages, then 403s
    # that lift within ~3 hours. 240s (~15 an hour), run in bursts that rest
    # 3 hours after each stop, until a better way is found.
    page_fallbacks = (
        FetchPlan(
            fetcher="chrome",
            options={"profile": "westelm"},
            concurrency=1,
            delay_s=240.0,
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
            "chip dent",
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
        slug = unquote(match["slug"]).lower()
        slug = re.sub(r"[^a-z0-9]+", "-", slug).strip("-")
        if not slug:
            return None
        return ProductRef(
            url=f"https://www.westelm.com/products/{slug}/",
            vendor_key=slug,
            hint=_CODE.sub("", slug),
        )
