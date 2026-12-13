import gzip
from datetime import datetime, timezone

import pytest

from furnace.discovery.sitemaps import (
    SitemapError,
    parse_lastmod,
    parse_sitemap,
    robots_sitemaps,
)

NS = 'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'


def test_robots_sitemaps_in_order_without_duplicates_or_comments():
    text = """User-agent: *
Disallow: /checkout
# Sitemap: https://example.com/commented.xml
Sitemap: https://example.com/a.xml
sitemap:/relative.xml   # trailing comment
SITEMAP: https://example.com/a.xml
"""
    assert robots_sitemaps(text, "https://example.com/robots.txt") == [
        "https://example.com/a.xml",
        "https://example.com/relative.xml",
    ]


def test_urlset_with_lastmod_and_escaped_urls():
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset {NS}>
  <url><loc> https://example.com/p/a?x=1&amp;y=2 </loc><lastmod>2026-12-01</lastmod></url>
  <url><loc>https://example.com/p/b</loc></url>
  <url><lastmod>2026-12-01</lastmod></url>
</urlset>""".encode()
    sm = parse_sitemap(xml)
    assert sm.kind == "urlset"
    assert [e.loc for e in sm.entries] == [
        "https://example.com/p/a?x=1&y=2",
        "https://example.com/p/b",
    ]
    assert sm.entries[0].lastmod == datetime(2026, 12, 1, tzinfo=timezone.utc)


def test_index_gzipped_and_without_namespace():
    xml = b"<sitemapindex><sitemap><loc>https://e.com/s1.xml.gz</loc></sitemap></sitemapindex>"
    sm = parse_sitemap(gzip.compress(xml))
    assert sm.kind == "index"
    assert sm.entries[0].loc == "https://e.com/s1.xml.gz"


@pytest.mark.parametrize(
    "text,expected",
    [
        ("2026-12-01T10:30Z", datetime(2026, 12, 1, 10, 30, tzinfo=timezone.utc)),
        (
            "2026-12-01T10:30:00+02:00",
            datetime(2026, 12, 1, 8, 30, tzinfo=timezone.utc),
        ),
        ("not a date", None),
        (None, None),
    ],
)
def test_parse_lastmod(text, expected):
    assert parse_lastmod(text) == expected


def test_entity_expansion_is_refused():
    bomb = b"""<?xml version="1.0"?>
<!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;">]>
<urlset><url><loc>&lol2;</loc></url></urlset>"""
    with pytest.raises(SitemapError):
        parse_sitemap(bomb)


def test_external_entities_are_refused():
    xxe = b"""<?xml version="1.0"?>
<!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]>
<urlset><url><loc>&e;</loc></url></urlset>"""
    with pytest.raises(SitemapError):
        parse_sitemap(xxe)


@pytest.mark.parametrize(
    "data",
    [
        b"<html><body>Access denied</body></html>",
        b"not xml at all",
        b"\x1f\x8bnot really gzip",
    ],
)
def test_non_sitemaps_are_errors(data):
    with pytest.raises(SitemapError):
        parse_sitemap(data)


def test_oversized_gzip_is_refused(monkeypatch):
    import furnace.discovery.sitemaps as sitemaps

    monkeypatch.setattr(sitemaps, "MAX_BYTES", 1000)
    big = f"<urlset {NS}>" + "<url><loc>https://e.com/x</loc></url>" * 100 + "</urlset>"
    with pytest.raises(SitemapError):
        parse_sitemap(gzip.compress(big.encode()))
