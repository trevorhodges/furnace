"""robots.txt and sitemap parsing (https://www.sitemaps.org/protocol.html).

Vendors' XML is untrusted: defusedxml refuses DTDs and entity expansion, and
documents over MAX_BYTES (after gunzip) are rejected.
"""

from __future__ import annotations

import gzip
import zlib
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urljoin

from defusedxml import ElementTree

MAX_BYTES = 100 * 1024 * 1024  # the protocol allows 50 MB uncompressed


class SitemapError(ValueError):
    pass


@dataclass(frozen=True)
class SitemapEntry:
    loc: str
    lastmod: Optional[datetime] = None


@dataclass(frozen=True)
class Sitemap:
    kind: str  # "index" (lists sitemaps) or "urlset" (lists pages)
    entries: list[SitemapEntry]


def robots_sitemaps(text: str, base_url: str) -> list[str]:
    """The Sitemap: lines of a robots.txt, in order, without duplicates."""
    found: list[str] = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        key, sep, value = line.partition(":")
        if sep and key.strip().lower() == "sitemap" and value.strip():
            url = urljoin(base_url, value.strip())
            if url not in found:
                found.append(url)
    return found


def _gunzip(data: bytes) -> bytes:
    if data[:2] != b"\x1f\x8b":
        return data
    try:
        d = zlib.decompressobj(16 + zlib.MAX_WBITS)
        out = d.decompress(data, MAX_BYTES + 1)
    except (zlib.error, gzip.BadGzipFile) as e:
        raise SitemapError(f"bad gzip: {e}") from e
    if len(out) > MAX_BYTES or d.unconsumed_tail:
        raise SitemapError("sitemap too large")
    return out


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def parse_lastmod(text: Optional[str]) -> Optional[datetime]:
    """W3C datetime: 2026-12-01, 2026-12-01T10:00Z, 2026-12-01T10:00:00+02:00."""
    if not text:
        return None
    text = text.strip().replace("Z", "+00:00")
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def parse_sitemap(data: bytes) -> Sitemap:
    """Parse a sitemap or sitemap index, gzipped or not."""
    data = _gunzip(data)
    if len(data) > MAX_BYTES:
        raise SitemapError("sitemap too large")
    try:
        root = ElementTree.fromstring(data)
    except Exception as e:  # ParseError and defusedxml's refusals
        raise SitemapError(f"not a sitemap: {e}") from e

    kind = {"sitemapindex": "index", "urlset": "urlset"}.get(_local(root.tag))
    if kind is None:
        raise SitemapError(f"not a sitemap: root element <{_local(root.tag)}>")
    child = "sitemap" if kind == "index" else "url"

    entries: list[SitemapEntry] = []
    for item in root:
        if _local(item.tag) != child:
            continue
        loc = lastmod = None
        for field in item:
            name = _local(field.tag)
            if name == "loc" and field.text:
                loc = field.text.strip()
            elif name == "lastmod":
                lastmod = parse_lastmod(field.text)
        if loc:
            entries.append(SitemapEntry(loc, lastmod))
    return Sitemap(kind, entries)
