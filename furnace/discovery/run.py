"""The Discover step: read a vendor's sitemaps and record its product URLs.

Every robots.txt and sitemap read is stored in bronze (kind "sitemap") with a
catalog fetch record, so a run can be checked against exactly what the vendor
published that day.
"""

from __future__ import annotations

import logging
import random
import re
import time
from collections import deque
from typing import Callable, Optional

from furnace.bronze import BronzeStore
from furnace.catalog import Catalog, Listing
from furnace.discovery.model import DiscoveryRun, SourceResult
from furnace.discovery.sitemaps import SitemapError, parse_sitemap, robots_sitemaps
from furnace.fetchers.base import Fetcher
from furnace.records import Kind, Outcome, utc_now
from furnace.vendors.base import Vendor

logger = logging.getLogger(__name__)

MAX_DEPTH = 4  # robots.txt -> index -> index -> sitemap is already unusual
MAX_DOCUMENTS = 500


def run_discover(
    vendor: Vendor,
    fetcher: Fetcher,
    store: BronzeStore,
    catalog: Catalog,
    *,
    sleep: Callable[[float], None] = time.sleep,
    delay_s: Optional[float] = None,
) -> DiscoveryRun:
    run = DiscoveryRun(vendor=vendor.name)
    delay = vendor.discovery_fetch.delay_s if delay_s is None else delay_s
    listings: dict[str, Listing] = {}  # by canonical URL
    complete = True
    first = True

    for source in vendor.sources:
        follow = re.compile(source.follow) if source.follow else None
        queue = deque([(source.start, 0, True)])  # url, depth, always read
        visited: set[str] = set()
        while queue:
            url, depth, always = queue.popleft()
            if url in visited:
                continue
            visited.add(url)
            if len(visited) > MAX_DOCUMENTS:
                run.warnings.append(f"stopped after {MAX_DOCUMENTS} documents")
                complete = False
                break
            if not first and delay:
                jitter = vendor.discovery_fetch.jitter
                sleep(delay * random.uniform(1 - jitter, 1 + jitter))
            first = False

            result = fetcher.fetch(url)
            record = store.save(result, vendor.name, Kind.sitemap)
            catalog.add_fetch(record)
            got = SourceResult(
                url=url, kind="failed", fetch_id=record.fetch_id, outcome=record.outcome
            )
            run.sources.append(got)
            if record.outcome != Outcome.ok or result.body is None:
                got.error = record.error or f"HTTP {record.http_status}"
                complete = False
                logger.warning("could not read %s: %s", url, got.error)
                continue

            if _is_robots(url):
                children = robots_sitemaps(result.body.decode("utf-8", "replace"), url)
                got.kind, got.entries = "robots", len(children)
                queue.extend((c, depth + 1, True) for c in children)
                continue
            try:
                sitemap = parse_sitemap(result.body)
            except SitemapError as e:
                got.error = str(e)
                complete = False
                logger.warning("could not parse %s: %s", url, e)
                continue
            got.kind, got.entries = sitemap.kind, len(sitemap.entries)

            if sitemap.kind == "index":
                if depth + 1 > MAX_DEPTH:
                    run.warnings.append(f"{url}: nested deeper than {MAX_DEPTH}")
                    complete = False
                    continue
                for entry in sitemap.entries:
                    if follow is None or follow.search(entry.loc):
                        queue.append((entry.loc, depth + 1, False))
                continue

            for entry in sitemap.entries:
                run.counts.listed += 1
                ref = vendor.product_ref(entry.loc)
                if ref is None:
                    run.counts.not_products += 1
                    continue
                if ref.url in listings:
                    run.counts.duplicates += 1
                    listing = listings[ref.url]
                    if url not in listing.sources:
                        listing.sources.append(url)
                    if entry.lastmod and (
                        listing.lastmod is None or entry.lastmod > listing.lastmod
                    ):
                        listing.lastmod = entry.lastmod
                    continue
                listings[ref.url] = Listing(
                    ref, vendor.scope(ref), [url], entry.lastmod
                )

    counts = run.counts
    counts.products = len(listings)
    counts.in_scope = sum(1 for item in listings.values() if item.scope.in_scope)
    counts.out_of_scope = counts.products - counts.in_scope
    if counts.products == 0:
        run.warnings.append("no product URLs found: check the sources and product_ref")
        complete = False
    run.complete = complete
    run.finished_at = utc_now()
    return catalog.apply_discovery(
        run, list(listings.values()), vendor.max_missing_fraction, vendor.product_ref
    )


def _is_robots(url: str) -> bool:
    return url.split("?", 1)[0].rstrip("/").endswith("/robots.txt")
