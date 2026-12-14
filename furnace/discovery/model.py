"""Vendor-neutral data for the Discover step.

A vendor adapter (furnace.vendors) turns a URL found in a sitemap into a
ProductRef and decides whether it is in scope; Discover records the result as a
UrlEntry in the catalog and the run as a DiscoveryRun.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator

from furnace.records import Outcome, utc_now


class ProductRef(BaseModel):
    """A product URL as the vendor adapter understands it."""

    url: str  # canonical: the form we store and fetch
    vendor_key: str  # the vendor's id for the product, stable across URL changes
    hint: str = ""  # words that describe the product (e.g. the URL slug), for scope


class ScopeDecision(BaseModel):
    in_scope: bool
    reason: str  # e.g. "include:sofa", "exclude:outdoor", "no furniture word"


class SitemapSource(BaseModel):
    """Where Discover starts, and which nested sitemaps it follows.

    start is a robots.txt, a sitemap index or a sitemap. Sitemaps listed in a
    robots.txt are always read; inside a sitemap index only children whose URL
    matches `follow` (a regex) are read, so a vendor can skip sitemaps of
    category, store or search pages.
    """

    start: str
    follow: Optional[str] = None

    @field_validator("follow")
    @classmethod
    def _valid_regex(cls, value: Optional[str]) -> Optional[str]:
        if value is not None:
            re.compile(value)
        return value


class FetchPlan(BaseModel):
    """How to fetch a kind of URL for a vendor."""

    fetcher: str
    options: dict[str, Any] = Field(default_factory=dict)
    concurrency: int = 1
    delay_s: float = 1.0
    # pause is delay_s scaled by a random factor in [1 - jitter, 1 + jitter]
    jitter: float = 0.0
    # each consecutive failure doubles the pause, up to max_delay_s
    max_delay_s: float = 300.0
    # this many consecutive failures ends the run; the rest stay due
    stop_after_failures: Optional[int] = None
    # tries per URL while it fails, a backoff apart (cheap when the fetcher
    # rotates IPs and bills only for success, as Zyte does)
    attempts: int = 1
    # give up on the site when more than this share of the last give_up_window
    # URLs failed every attempt; the vendor's next plan, if any, carries on
    give_up_above: Optional[float] = None
    give_up_window: int = 20


class RetryPolicy(BaseModel):
    """When a product page is due for (another) fetch."""

    retry_after: timedelta = timedelta(hours=6)  # doubles with each failure
    max_failures: int = 5  # consecutive; then the URL waits for a person
    refresh_after: Optional[timedelta] = None  # re-fetch good pages this old


class UrlStatus(str, Enum):
    active = "active"  # in the vendor's latest complete discovery
    missing = "missing"  # was listed, isn't any more: probably delisted


class UrlEntry(BaseModel):
    """One product URL in the catalog: what Discover knows and how fetching went."""

    id: str  # "<vendor>:<vendor_key>", or "<vendor>:url:<url_key>" if undiscovered
    vendor: str
    url: str
    url_key: str
    vendor_key: Optional[str] = None

    # Discover
    first_seen_at: Optional[datetime] = None
    last_seen_at: Optional[datetime] = None
    last_seen_run: Optional[str] = None
    status: UrlStatus = UrlStatus.active
    missing_since: Optional[datetime] = None
    sources: list[str] = Field(default_factory=list)  # sitemaps that listed it
    lastmod: Optional[datetime] = None  # as the sitemap says
    in_scope: Optional[bool] = None  # None: never classified (added by a fetch)
    scope_reason: Optional[str] = None

    # Fetch
    last_fetch_id: Optional[str] = None
    last_outcome: Optional[Outcome] = None
    last_fetched_at: Optional[datetime] = None
    last_ok_at: Optional[datetime] = None
    failures: int = 0  # consecutive non-ok fetches

    @staticmethod
    def make_id(vendor: str, vendor_key: Optional[str], url_key: str) -> str:
        return f"{vendor}:{vendor_key}" if vendor_key else f"{vendor}:url:{url_key}"


class SourceResult(BaseModel):
    """One robots.txt or sitemap Discover read."""

    url: str
    kind: str  # "robots", "index", "urlset", or "failed"
    fetch_id: Optional[str] = None
    outcome: Optional[Outcome] = None
    entries: int = 0
    error: Optional[str] = None


class DiscoveryCounts(BaseModel):
    listed: int = 0  # URLs in the sitemaps read
    products: int = 0  # recognised as product URLs (after de-duplication)
    not_products: int = 0
    duplicates: int = 0  # the same product listed more than once
    in_scope: int = 0
    out_of_scope: int = 0
    new: int = 0  # never seen before
    returned: int = 0  # were missing, listed again
    missing: int = 0  # active before, not listed now


class DiscoveryRun(BaseModel):
    run_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    vendor: str
    started_at: datetime = Field(default_factory=utc_now)
    finished_at: Optional[datetime] = None
    complete: bool = False  # every sitemap read and parsed
    sources: list[SourceResult] = Field(default_factory=list)
    counts: DiscoveryCounts = Field(default_factory=DiscoveryCounts)
    warnings: list[str] = Field(default_factory=list)
