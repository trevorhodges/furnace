"""Costco (www.costco.com).

Checked 2026-12-12 (docs/design/ingestion-pipeline.md):
- robots.txt names sitemap_lw_index.xml; its sitemap_lw_p_mod_*.xml children
  list every current product as https://www.costco.com/p/-/<slug>/<item>.
  The other children list category refinements, stores, pharmacy pages, and
  the same products again under old URLs.
- Old product URLs (/<Slug>.product.<item>.html) redirect to the new form.
  The item number is the same in both, so it is the vendor key.
- Category pages build their product grid in the browser, so they can't be
  used to discover products from plain HTML.
- Product pages come through Jina without a key far more often than through
  Zyte or local Chrome (fetcher pilot, ING-017). Later the same day Costco's
  bot check (Kasada) refused Jina too; real Chrome gets through.
- Images: the HTML has no gallery <img> tags (the old .slick-slider carousel
  is gone), but the page data names every gallery image with a full URL, e.g.
  https://gdx-assets.costco.com/adobe/assets/urn:aaid:aem:<uuid>/as/
  <item>-847_<set>_<n>.jpg (also .avif and ?width= sizes), including other
  variants' sets. They download with plain HTTP, 2048x2048 JPEG, no bot check.
  So saved pages are enough: Extract lists the URLs, Fetch downloads them.
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Optional
from urllib.parse import unquote, urlsplit

from furnace.discovery.model import FetchPlan, ProductRef, RetryPolicy, SitemapSource
from furnace.discovery.scope import FURNITURE
from furnace.vendors.base import Vendor, has_product_json_ld

_HOSTS = {"www.costco.com", "costco.com"}
_NEW = re.compile(r"^/p/-/(?P<slug>[^/]+)/(?P<item>\d+)/?$")
_OLD = re.compile(r"^/(?P<slug>[^/]+)\.product\.(?P<item>\d+)\.html$", re.I)


class Costco(Vendor):
    name = "costco"
    display_name = "Costco"
    sources = [
        SitemapSource(
            start="https://www.costco.com/robots.txt",
            follow=r"/sitemap_lw_p_mod_\d+\.xml(\.gz)?$",
        )
    ]
    discovery_fetch = FetchPlan(fetcher="http", delay_s=5.0, jitter=0.3)
    # Costco's bot check (Kasada) turned Jina and plain requests away
    # (2026-12-12); real Chrome with a persistent profile gets through. Slow:
    # ~40 pages an hour, slowing down on blocks, stopping on a run of them.
    page_fetch = FetchPlan(
        fetcher="chrome",
        concurrency=1,
        delay_s=90.0,
        jitter=0.5,
        max_delay_s=300.0,
        stop_after_failures=5,
    )
    retry = RetryPolicy(retry_after=timedelta(hours=6), max_failures=5)

    scope_rules = FURNITURE.extend(
        exclude=[
            # gift and membership products listed among everything else
            "shop card",
            "gift card",
        ],
    )

    def page_complete(self, body: bytes) -> bool:
        # all 1,194 pages fetched by 2026-12-14 carry it; a Kasada challenge doesn't
        return has_product_json_ld(body)

    def product_ref(self, url: str) -> Optional[ProductRef]:
        parts = urlsplit(url.strip())
        if parts.scheme not in ("http", "https") or parts.netloc.lower() not in _HOSTS:
            return None
        match = _NEW.match(parts.path) or _OLD.match(parts.path)
        if not match:
            return None
        slug = unquote(match["slug"]).lower()
        slug = re.sub(r"[^a-z0-9]+", "-", slug).strip("-")
        item = match["item"]
        return ProductRef(
            url=f"https://www.costco.com/p/-/{slug}/{item}",
            vendor_key=item,
            hint=slug,
        )
