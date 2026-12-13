import json
from datetime import datetime, timezone

import pytest

from furnace.bronze import AlreadyExists, BronzeStore, FilesystemBackend
from furnace.catalog import FileCatalog
from furnace.fetch import run_fetch
from furnace.fetchers.base import Fetcher
from furnace.keys import canonical_url, stamp, url_key
from furnace.records import FetchResult, Kind, Outcome

URL = "https://www.costco.com/p/-/chair/4000262413"
WHEN = datetime(2026, 12, 12, 15, 30, 0, 123000, tzinfo=timezone.utc)


def result(**kw):
    base = dict(
        url=URL,
        fetcher="fake",
        outcome=Outcome.ok,
        http_status=200,
        body=b"<html>chair</html>",
        content_type="text/html",
        started_at=WHEN,
    )
    return FetchResult(**{**base, **kw})


def test_canonical_url_and_key():
    assert canonical_url("HTTPS://WWW.Costco.com/a?b=1#frag") == (
        "https://www.costco.com/a?b=1"
    )
    assert url_key("https://www.costco.com/a#x") == url_key("https://WWW.COSTCO.COM/a")
    assert len(url_key(URL)) == 16
    with pytest.raises(ValueError):
        canonical_url("ftp://example.com/x")


def test_stamp_sorts_and_is_key_safe():
    assert stamp(WHEN) == "20261212T153000123Z"


def test_page_is_stored_gzipped_with_its_record(tmp_path):
    store = BronzeStore(FilesystemBackend(tmp_path))
    record = store.save(result(), "costco", Kind.page)
    prefix = f"pages/costco/{url_key(URL)}/20261212T153000123Z.fake"
    assert record.object_key == prefix + ".html.gz"
    assert store.read_body(record) == b"<html>chair</html>"
    sidecar = json.loads((tmp_path / (prefix + ".json")).read_text())
    assert sidecar["content_sha256"] == record.content_sha256
    assert sidecar["fetch_id"] == record.fetch_id


def test_bronze_never_overwrites(tmp_path):
    store = BronzeStore(FilesystemBackend(tmp_path))
    store.save(result(), "costco", Kind.page)
    with pytest.raises(AlreadyExists):
        store.save(result(body=b"different"), "costco", Kind.page)


def test_failed_fetch_stores_no_object(tmp_path):
    store = BronzeStore(FilesystemBackend(tmp_path))
    record = store.save(
        result(outcome=Outcome.blocked, http_status=520, body=None, error="ban"),
        "costco",
        Kind.page,
    )
    assert record.object_key is None and record.content_sha256 is None
    assert not any(p.is_file() for p in tmp_path.rglob("*"))


def test_images_are_content_addressed_and_deduplicated(tmp_path):
    store = BronzeStore(FilesystemBackend(tmp_path))
    img = dict(body=b"\x89PNG", content_type="image/png")
    a = store.save(result(url=URL + "/a.png", **img), "costco", Kind.image)
    b = store.save(result(url=URL + "/b.png", **img), "costco", Kind.image)
    assert a.object_key == b.object_key
    assert a.object_key.startswith("images/sha256/") and a.object_key.endswith(".png")


def test_keys_cannot_escape_the_store(tmp_path):
    with pytest.raises(ValueError):
        FilesystemBackend(tmp_path).write("../outside", b"x", "")


def test_vendor_must_be_a_plain_name(tmp_path):
    with pytest.raises(ValueError):
        BronzeStore(FilesystemBackend(tmp_path)).save(result(), "../x", Kind.page)


class FakeFetcher(Fetcher):
    name = "fake"

    def __init__(self, outcomes):
        super().__init__()
        self.outcomes = outcomes
        self.seen = []

    def fetch(self, url):
        self.seen.append(url)
        outcome = self.outcomes.get(url, Outcome.ok)
        ok = outcome == Outcome.ok
        return FetchResult(
            url=url,
            fetcher=self.name,
            outcome=outcome,
            http_status=200 if ok else 403,
            body=f"<html>{url}</html>".encode() if ok else None,
        )


def test_run_fetch_records_every_attempt(tmp_path):
    urls = [URL, URL + "#dup", "https://www.costco.com/p/-/sofa/1"]
    fetcher = FakeFetcher({"https://www.costco.com/p/-/sofa/1": Outcome.blocked})
    catalog = FileCatalog(tmp_path)
    records = run_fetch(
        urls,
        vendor="costco",
        fetcher=fetcher,
        store=BronzeStore(FilesystemBackend(tmp_path)),
        catalog=catalog,
        concurrency=2,
    )
    assert len(fetcher.seen) == 2  # the fragment duplicate is fetched once
    assert [r.outcome for r in records] == [Outcome.ok, Outcome.blocked]
    assert {r.fetch_id for r in catalog.fetches()} == {r.fetch_id for r in records}
    entries = catalog.entries("costco")
    assert {e.last_outcome for e in entries} == {Outcome.ok, Outcome.blocked}
    assert {e.failures for e in entries} == {0, 1}


def test_pacer_backs_off_on_failures_and_stops():
    import random

    from furnace.fetch import Pacer

    p = Pacer(
        10, jitter=0.5, max_delay_s=60, stop_after_failures=3, rng=random.Random(1)
    )
    assert 5 <= p.after(Outcome.ok) <= 15
    assert 10 <= p.after(Outcome.blocked) <= 30  # 20s +-50%
    assert 20 <= p.after(Outcome.error) <= 60  # 40s
    assert not p.stopped
    p.after(Outcome.not_found)  # the vendor answered: not a failure
    assert p.failures == 0
    for _ in range(3):
        p.after(Outcome.blocked)
    assert p.stopped and p.failures == 3


def test_run_fetch_stops_on_a_run_of_failures(tmp_path):
    from furnace.fetch import Pacer

    class Blocked(Fetcher):
        name = "blocked"

        def fetch(self, url):
            return FetchResult(
                url=url, fetcher=self.name, outcome=Outcome.blocked, http_status=403
            )

    catalog = FileCatalog(tmp_path)
    urls = [f"https://www.costco.com/p/-/x/{i}" for i in range(10)]
    records = run_fetch(
        urls,
        vendor="costco",
        fetcher=Blocked(),
        store=BronzeStore(FilesystemBackend(tmp_path)),
        catalog=catalog,
        concurrency=1,
        sleep=lambda s: None,
        pacer=Pacer(1, stop_after_failures=3),
    )
    assert len(records) == 3
    assert len(catalog.entries("costco")) == 3  # the other 7 were never tried
