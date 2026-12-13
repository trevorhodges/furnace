"""Vendor-neutral keys for URLs and bronze objects."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from urllib.parse import urlsplit, urlunsplit

_VENDOR_RE = re.compile(r"[a-z0-9]+")


def canonical_url(url: str) -> str:
    """The form of a URL we key on: scheme and host lowercased, no fragment.

    The query string is kept because some vendors put the product in it.
    """
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError(f"not an http(s) URL: {url!r}")
    path = parts.path or "/"
    return urlunsplit(
        (parts.scheme.lower(), parts.netloc.lower(), path, parts.query, "")
    )


def url_key(url: str) -> str:
    """16 hex characters of the canonical URL's SHA-256."""
    return hashlib.sha256(canonical_url(url).encode()).hexdigest()[:16]


def check_vendor(vendor: str) -> str:
    if not _VENDOR_RE.fullmatch(vendor or ""):
        raise ValueError(f"vendor must be lowercase letters and digits: {vendor!r}")
    return vendor


def stamp(moment: datetime) -> str:
    """A timestamp that sorts and is safe in object keys: 20261212T153000123Z."""
    return moment.strftime("%Y%m%dT%H%M%S") + f"{moment.microsecond // 1000:03d}Z"
