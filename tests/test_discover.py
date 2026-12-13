from datetime import datetime, timedelta, timezone

from furnace.bronze import BronzeStore, FilesystemBackend
from furnace.catalog import FileCatalog
from furnace.discovery.model import (
    DiscoveryRun,
    ProductRef,
    RetryPolicy,
    SitemapSource,
    UrlStatus,
)
from furnace.discovery.run import run_discover
from furnace.fetchers.base import Fetcher
from furnace.records import FetchResult, Kind, Outcome
from furnace.selection import NEVER, REFRESH, RETRY, due_reason, select_due
from furnace.vendors.base import Vendor

NS = 'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'


def urlset(*locs):
    body = "".join(f"<url><loc>{u}</loc></url>" for u in locs)
    return f"<urlset {NS}>{body}</urlset>"


def index(*locs):
    body = "".join(f"<sitemap><loc>{u}</loc></sitemap>" for u in locs)
    return f"<sitemapindex {NS}>{body}</sitemapindex>"


class Site(Fetcher):
    """A fake vendor site: url -> text, or an Outcome to fail with."""

    name = "fake"

    def __init__(self, pages):
        super().__init__()
        self.pages = pages
        self.seen = []

    def fetch(self, url):
        self.seen.append(url)
        page = self.pages.get(url, Outcome.not_found)
        if isinstance(page, Outcome):
            return FetchResult(
                url=url,
                fetcher=self.name,
                outcome=page,
                http_status={Outcome.not_found: 404}.get(page, 503),
            )
        return FetchResult(
            url=url,
            fetcher=self.name,
            outcome=Outcome.ok,
            http_status=200,
            body=page.encode(),
            content_type="application/xml",
        )


class Shop(Vendor):
    """A generic vendor: products at https://shop.example/item/<id>/<slug>."""

    name = "shop"
    display_name = "Shop"
    sources = [
        SitemapSource(
            start="https://shop.example/robots.txt", follow=r"/products-\d+\.xml$"
        )
    ]

    def product_ref(self, url):
        parts = url.removeprefix("https://shop.example/item/").split("/")
        if not url.startswith("https://shop.example/item/") or len(parts) != 2:
            return None
        return ProductRef(url=url, vendor_key=parts[0], hint=parts[1])


P = "https://shop.example/item"


def site(products_1, products_2=()):
    return {
        "https://shop.example/robots.txt": "Sitemap: https://shop.example/index.xml\n",
        "https://shop.example/index.xml": index(
            "https://shop.example/products-1.xml",
            "https://shop.example/products-2.xml",
            "https://shop.example/categories.xml",  # not followed
        ),
        "https://shop.example/products-1.xml": urlset(*products_1),
        "https://shop.example/products-2.xml": urlset(*products_2),
        "https://shop.example/categories.xml": urlset("https://shop.example/c/sofas"),
    }


def discover(tmp_path, pages, vendor=None):
    catalog = FileCatalog(tmp_path)
    fetcher = Site(pages)
    run = run_discover(
        vendor or Shop(),
        fetcher,
        BronzeStore(FilesystemBackend(tmp_path)),
        catalog,
        sleep=lambda s: None,
    )
    catalog.close()  # as the CLI does; entries stay readable
    return run, catalog, fetcher


def test_first_run_records_products_with_scope_and_sources(tmp_path):
    run, catalog, fetcher = discover(
        tmp_path,
        site(
            [
                f"{P}/1/oak-dining-table",
                f"{P}/2/table-lamp",
                "https://shop.example/about",
            ],
            [f"{P}/1/oak-dining-table", f"{P}/3/velvet-sofa"],
        ),
    )
    assert run.complete and run.warnings == []
    assert "https://shop.example/categories.xml" not in fetcher.seen
    c = run.counts
    assert (c.listed, c.products, c.not_products, c.duplicates) == (5, 3, 1, 1)
    assert (c.in_scope, c.out_of_scope, c.new, c.missing) == (2, 1, 3, 0)
    entries = {e.vendor_key: e for e in catalog.entries("shop")}
    assert entries["1"].sources == [
        "https://shop.example/products-1.xml",
        "https://shop.example/products-2.xml",
    ]
    assert (
        entries["2"].in_scope is False and entries["2"].scope_reason == "exclude:lamp"
    )
    assert entries["3"].scope_reason == "include:sofa"
    # every robots.txt and sitemap read is in bronze and the fetch log
    kinds = {r.kind for r in catalog.fetches("shop")}
    assert kinds == {Kind.sitemap}
    assert len(list(catalog.fetches("shop"))) == 4


def test_unlisted_products_go_missing_and_can_return(tmp_path):
    many = [f"{P}/{i}/chair-{i}" for i in range(10)]
    discover(tmp_path, site(many))
    run, catalog, _ = discover(tmp_path, site(many[1:]))  # product 0 delisted
    assert run.counts.missing == 1 and run.counts.new == 0
    entry = {e.vendor_key: e for e in catalog.entries("shop")}["0"]
    assert entry.status == UrlStatus.missing and entry.missing_since is not None

    run, catalog, _ = discover(tmp_path, site(many))
    assert run.counts.returned == 1
    assert {e.vendor_key: e for e in catalog.entries("shop")}[
        "0"
    ].status == UrlStatus.active


def test_incomplete_run_marks_nothing_missing(tmp_path):
    many = [f"{P}/{i}/chair-{i}" for i in range(10)]
    discover(tmp_path, site(many, [f"{P}/99/sofa"]))
    pages = site(many)
    pages["https://shop.example/products-2.xml"] = Outcome.blocked
    run, catalog, _ = discover(tmp_path, pages)
    assert not run.complete and run.counts.missing == 0
    assert "not marking 1 unlisted URLs missing" in run.warnings[0]
    assert all(e.status == UrlStatus.active for e in catalog.entries("shop"))


def test_a_sudden_large_drop_is_not_trusted(tmp_path):
    many = [f"{P}/{i}/chair-{i}" for i in range(10)]
    discover(tmp_path, site(many))
    run, catalog, _ = discover(tmp_path, site(many[:5]))  # half gone at once
    assert run.complete and run.counts.missing == 0
    assert "over 20%" in run.warnings[0]


def test_unparseable_sitemap_makes_the_run_incomplete(tmp_path):
    pages = site([f"{P}/1/sofa"])
    pages["https://shop.example/products-2.xml"] = "<html>Access denied</html>"
    run, _, _ = discover(tmp_path, pages)
    assert not run.complete
    failed = [s for s in run.sources if s.kind == "failed"]
    assert failed and "not a sitemap" in failed[0].error


def test_no_products_is_a_warning_not_a_success(tmp_path):
    run, _, _ = discover(tmp_path, site(["https://shop.example/about"]))
    assert not run.complete
    assert "no product URLs" in run.warnings[0]


def test_an_entry_first_met_by_a_fetch_is_adopted_by_discovery(tmp_path):
    catalog = FileCatalog(tmp_path)
    store = BronzeStore(FilesystemBackend(tmp_path))
    url = f"{P}/7/walnut-desk"
    record = store.save(
        FetchResult(
            url=url, fetcher="fake", outcome=Outcome.ok, http_status=200, body=b"<html>"
        ),
        "shop",
        Kind.page,
    )
    catalog.add_fetch(record)
    assert [e.id for e in catalog.entries("shop")][0].startswith("shop:url:")
    catalog.close()

    run, catalog, _ = discover(tmp_path, site([url]))
    entries = catalog.entries("shop")
    assert [e.id for e in entries] == ["shop:7"]  # one entry, re-keyed
    assert entries[0].last_outcome == Outcome.ok  # fetch history kept
    assert run.counts.new == 0


def test_catalog_survives_a_crash_between_saves(tmp_path):
    catalog = FileCatalog(tmp_path)
    store = BronzeStore(FilesystemBackend(tmp_path))
    url = f"{P}/8/sofa"
    for outcome in (Outcome.blocked, Outcome.ok):
        result = FetchResult(
            url=url,
            fetcher="fake",
            outcome=outcome,
            http_status=200,
            body=b"<html>" if outcome == Outcome.ok else None,
            started_at=datetime.now(timezone.utc),
        )
        catalog.add_fetch(store.save(result, "shop", Kind.page))
    # no close(): urls.json was never saved with these fetches
    reopened = FileCatalog(tmp_path)
    (entry,) = reopened.entries("shop")
    assert entry.last_outcome == Outcome.ok and entry.failures == 0


NOW = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)
POLICY = RetryPolicy(
    retry_after=timedelta(hours=6), max_failures=3, refresh_after=timedelta(days=30)
)


def entry(**kw):
    from furnace.discovery.model import UrlEntry

    base = dict(
        id="shop:1",
        vendor="shop",
        url=f"{P}/1/sofa",
        url_key="k",
        in_scope=True,
        first_seen_at=NOW - timedelta(days=1),
    )
    return UrlEntry(**{**base, **kw})


def test_due_rules():
    h = timedelta(hours=1)
    assert due_reason(entry(), POLICY, NOW) == NEVER
    assert due_reason(entry(in_scope=False), POLICY, NOW) is None
    assert due_reason(entry(in_scope=None), POLICY, NOW) is None
    assert due_reason(entry(in_scope=None), POLICY, NOW, include_unscoped=True) == NEVER
    assert due_reason(entry(status=UrlStatus.missing), POLICY, NOW) is None
    blocked = dict(last_outcome=Outcome.blocked, failures=1)
    assert (
        due_reason(entry(last_fetched_at=NOW - 7 * h, **blocked), POLICY, NOW) == RETRY
    )
    assert (
        due_reason(entry(last_fetched_at=NOW - 5 * h, **blocked), POLICY, NOW) is None
    )
    # the wait doubles: second failure waits 12h
    twice = dict(last_outcome=Outcome.blocked, failures=2)
    assert due_reason(entry(last_fetched_at=NOW - 7 * h, **twice), POLICY, NOW) is None
    assert (
        due_reason(entry(last_fetched_at=NOW - 13 * h, **twice), POLICY, NOW) == RETRY
    )
    assert (
        due_reason(
            entry(
                last_fetched_at=NOW - 99 * h, last_outcome=Outcome.blocked, failures=3
            ),
            POLICY,
            NOW,
        )
        is None
    )  # gave up
    assert (
        due_reason(
            entry(
                last_fetched_at=NOW - 99 * h, last_outcome=Outcome.not_found, failures=1
            ),
            POLICY,
            NOW,
        )
        is None
    )
    # a good page in hand: a later failed attempt doesn't make it due
    assert (
        due_reason(
            entry(
                last_fetched_at=NOW - 99 * h,
                last_outcome=Outcome.blocked,
                failures=1,
                last_ok_at=NOW - 100 * h,
            ),
            POLICY,
            NOW,
        )
        is None
    )
    ok = dict(last_outcome=Outcome.ok, last_ok_at=NOW - 31 * 24 * h)
    assert (
        due_reason(entry(last_fetched_at=NOW - 31 * 24 * h, **ok), POLICY, NOW)
        == REFRESH
    )
    assert (
        due_reason(
            entry(last_fetched_at=NOW - h, last_outcome=Outcome.ok, last_ok_at=NOW - h),
            POLICY,
            NOW,
        )
        is None
    )


def test_select_due_orders_new_before_retries_and_limits():
    h = timedelta(hours=1)
    retry = entry(
        id="shop:r",
        last_fetched_at=NOW - 20 * h,
        last_outcome=Outcome.error,
        failures=1,
    )
    new_old = entry(id="shop:a", first_seen_at=NOW - 48 * h)
    new_recent = entry(id="shop:b", first_seen_at=NOW - 2 * h)
    chosen = select_due([retry, new_recent, new_old], POLICY, NOW)
    assert [e.id for e in chosen] == ["shop:a", "shop:b", "shop:r"]
    assert len(select_due([retry, new_recent, new_old], POLICY, NOW, limit=2)) == 2


def test_discovery_run_round_trips():
    run = DiscoveryRun(vendor="shop")
    assert DiscoveryRun.model_validate_json(run.model_dump_json()) == run


class ShopWithOldUrls(Shop):
    """Also recognises the old form https://shop.example/<slug>.p<id>.html."""

    def product_ref(self, url):
        import re

        m = re.match(r"https://shop.example/([a-z-]+)\.p(\d+)\.html$", url)
        if m:
            return ProductRef(url=f"{P}/{m[2]}/{m[1]}", vendor_key=m[2], hint=m[1])
        return super().product_ref(url)


def test_fetches_under_an_old_url_merge_into_the_discovered_entry(tmp_path):
    catalog = FileCatalog(tmp_path)
    store = BronzeStore(FilesystemBackend(tmp_path))
    old = "https://shop.example/walnut-desk.p7.html"
    record = store.save(
        FetchResult(
            url=old, fetcher="fake", outcome=Outcome.ok, http_status=200, body=b"<html>"
        ),
        "shop",
        Kind.page,
    )
    catalog.add_fetch(record)
    catalog.close()

    # first discovery creates the canonical entry and absorbs the old one
    _, catalog, _ = discover(tmp_path, site([f"{P}/7/walnut-desk"]), ShopWithOldUrls())
    (entry,) = catalog.entries("shop")
    assert entry.id == "shop:7" and entry.url == f"{P}/7/walnut-desk"
    assert entry.last_fetch_id == record.fetch_id


def test_a_late_merge_keeps_the_newer_fetch_history(tmp_path):
    # discovered first (no merge possible: plain Shop has no old-URL support)...
    discover(tmp_path, site([f"{P}/7/walnut-desk"]))
    catalog = FileCatalog(tmp_path)
    store = BronzeStore(FilesystemBackend(tmp_path))
    old = "https://shop.example/walnut-desk.p7.html"
    record = store.save(
        FetchResult(
            url=old, fetcher="fake", outcome=Outcome.ok, http_status=200, body=b"<html>"
        ),
        "shop",
        Kind.page,
    )
    catalog.add_fetch(record)  # ...then fetched under the old URL: a second entry
    catalog.close()
    assert len(FileCatalog(tmp_path).entries("shop")) == 2

    _, catalog, _ = discover(tmp_path, site([f"{P}/7/walnut-desk"]), ShopWithOldUrls())
    (entry,) = catalog.entries("shop")
    assert entry.id == "shop:7" and entry.last_outcome == Outcome.ok
