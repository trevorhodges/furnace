"""What Furnace needs to know about a vendor. Subclass Vendor per vendor.

Everything vendor-specific lives in the subclass: where discovery starts, which
URLs are product pages and what the canonical form is, what is in scope, and how
to fetch. The Discover and Fetch steps only use this interface.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional

from furnace.discovery.model import (
    FetchPlan,
    ProductRef,
    RetryPolicy,
    ScopeDecision,
    SitemapSource,
)
from furnace.discovery.scope import FURNITURE, KeywordScope
from furnace.keys import check_vendor


class Vendor(ABC):
    name: str  # lowercase letters and digits: the catalog and bronze prefix
    display_name: str
    sources: list[SitemapSource]
    # robots.txt and sitemaps: plain HTTP is usually fine and cheapest
    discovery_fetch: FetchPlan = FetchPlan(fetcher="http", delay_s=1.0)
    # product pages
    page_fetch: FetchPlan = FetchPlan(fetcher="http", delay_s=3.0)
    retry: RetryPolicy = RetryPolicy()
    scope_rules: KeywordScope = FURNITURE
    # Discover won't mark more than this share of active URLs missing in one run:
    # a sudden drop is more likely a broken sitemap than a closing-down sale
    max_missing_fraction: float = 0.2

    def __init__(self):
        check_vendor(self.name)

    @abstractmethod
    def product_ref(self, url: str) -> Optional[ProductRef]:
        """The product a URL points to, or None if it isn't a product page."""

    def scope(self, ref: ProductRef) -> ScopeDecision:
        """Whether Furnish wants this product. Default: furniture words in the hint."""
        return self.scope_rules.decide(ref.hint)
