"""What a fetch produces, whichever fetcher made it.

A fetcher returns a FetchResult (body included). The bronze store keeps the body
as an object and the rest as a FetchRecord, which also goes to the catalog.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field


class Outcome(str, Enum):
    ok = "ok"  # the vendor served the page
    blocked = "blocked"  # bot protection, rate limiting or a ban we couldn't get past
    not_found = "not_found"  # the vendor says the page doesn't exist (404, 410)
    error = "error"  # anything else: timeouts, fetcher faults, unexpected statuses


class Kind(str, Enum):
    page = "page"  # a product page
    listing = "listing"  # a category or search listing page
    sitemap = "sitemap"  # a robots.txt or sitemap, read by Discover
    image = "image"  # a product image


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class FetchResult(BaseModel):
    """One fetch attempt as the fetcher saw it."""

    url: str  # as requested
    final_url: Optional[str] = None  # after redirects, when the fetcher reports it
    fetcher: str
    options: dict[str, Any] = Field(default_factory=dict)  # what we asked the fetcher
    outcome: Outcome
    http_status: Optional[int] = None  # the vendor's status, not the fetcher API's
    headers: dict[str, str] = Field(default_factory=dict)
    content_type: Optional[str] = None
    body: Optional[bytes] = Field(default=None, exclude=True)
    error: Optional[str] = None
    attempts: int = 1
    started_at: datetime = Field(default_factory=utc_now)
    elapsed_ms: int = 0
    billed: Optional[bool] = None  # True if the fetcher charged for it, when known

    @property
    def content_sha256(self) -> Optional[str]:
        return hashlib.sha256(self.body).hexdigest() if self.body is not None else None


class FetchRecord(BaseModel):
    """A stored fetch: everything but the body, plus where the body went."""

    fetch_id: str
    vendor: str
    kind: Kind
    url: str
    url_key: str
    final_url: Optional[str] = None
    fetcher: str
    options: dict[str, Any] = Field(default_factory=dict)
    outcome: Outcome
    http_status: Optional[int] = None
    headers: dict[str, str] = Field(default_factory=dict)
    content_type: Optional[str] = None
    content_sha256: Optional[str] = None
    bytes: Optional[int] = None
    object_key: Optional[str] = None  # None when nothing was stored (failed fetch)
    error: Optional[str] = None
    attempts: int = 1
    started_at: datetime
    elapsed_ms: int = 0
    billed: Optional[bool] = None
