import hashlib

import pytest

from furnace.bronze import AlreadyExists, BronzeStore, FilesystemBackend
from furnace.fetch import Pacer
from furnace.fetchers.base import Fetcher
from furnace.images import (
    ImageCheck,
    ImageIndex,
    ImageIndexBusy,
    due,
    run_images,
    summary,
)
from furnace.records import FetchResult, Outcome

CDN = "https://gdx-assets.costco.com/adobe/assets/urn:aaid:aem:x/as/"
JPEG = b"\xff\xd8\xff\xe0 a chair"


class FakeImages(Fetcher):
    """Serves JPEG bytes per URL; `answers` overrides (outcome, content type)."""

    name = "http"

    def __init__(self, answers=None, bodies=None):
        super().__init__()
        self.answers = answers or {}
        self.bodies = bodies or {}
        self.seen = []

    def fetch(self, url):
        self.seen.append(url)
        outcome, ctype = self.answers.get(url, (Outcome.ok, "image/jpeg"))
        ok = outcome == Outcome.ok
        return FetchResult(
            url=url,
            fetcher=self.name,
            outcome=outcome,
            http_status=200 if ok else 404 if outcome == Outcome.not_found else 403,
            content_type=ctype,
            body=self.bodies.get(url, JPEG + url.encode()) if ok else None,
        )


def run(tmp_path, urls, fetcher):
    index = ImageIndex(tmp_path, "costco")
    try:
        return index, run_images(
            urls,
            vendor="costco",
            fetcher=ImageCheck(fetcher),
            store=BronzeStore(FilesystemBackend(tmp_path)),
            index=index,
            pacer=Pacer(0),
            sleep=lambda s: None,
        )
    finally:
        index.close()


def test_images_are_stored_by_content_and_indexed(tmp_path):
    a, b = CDN + "1-847__1.jpg", CDN + "1-847__2.jpg"
    shared = b"\xff\xd8 the same photo"
    index, records = run(tmp_path, [a, b, a], FakeImages(bodies={a: shared, b: shared}))
    assert [r.outcome for r in records] == [Outcome.ok, Outcome.ok]  # a once
    sha = hashlib.sha256(shared).hexdigest()
    stored = tmp_path / "images" / "sha256" / sha[:2] / f"{sha}.jpg"
    assert stored.read_bytes() == shared  # one file for both URLs
    assert {r.object_key for r in records} == {f"images/sha256/{sha[:2]}/{sha}.jpg"}
    assert set(index.latest()) == {a, b}
    assert summary(index)["distinct images"] == 1
    assert not list(tmp_path.rglob("*.tmp"))
    assert not (tmp_path / "_catalog" / "costco" / "urls.json").exists()


def test_only_unsettled_urls_are_due(tmp_path):
    ok, gone, blocked = CDN + "ok.jpg", CDN + "gone.jpg", CDN + "blocked.jpg"
    fetcher = FakeImages(
        {gone: (Outcome.not_found, None), blocked: (Outcome.blocked, None)}
    )
    index, _ = run(tmp_path, [ok, gone, blocked], fetcher)
    assert due([ok, gone, blocked, CDN + "new.jpg"], index) == [
        blocked,
        CDN + "new.jpg",
    ]
    assert due([blocked], index, retry_failed=False) == []


def test_an_image_stored_in_a_format_the_models_refuse_is_due_again(tmp_path):
    from furnace.images import ACCEPT

    url = CDN + "1-847__1.jpg"
    index, _ = run(tmp_path, [url], FakeImages({url: (Outcome.ok, "image/avif")}))
    assert due([url], index) == [url]
    assert summary(index)["unusable format"] == 1
    assert "avif" not in ACCEPT  # CDNs serve AVIF whenever the header names it
    index, _ = run(tmp_path, [url], FakeImages())  # served as JPEG this time
    assert due([url], index) == []


def test_a_page_served_as_an_image_is_an_error_and_not_stored(tmp_path):
    url = CDN + "challenge.jpg"
    index, records = run(tmp_path, [url], FakeImages({url: (Outcome.ok, "text/html")}))
    assert records[0].outcome == Outcome.error
    assert records[0].error == "not an image: text/html"
    assert records[0].object_key is None
    assert not (tmp_path / "images").exists()
    assert due([url], index) == [url]


def test_one_writer_per_vendor_index(tmp_path):
    first = ImageIndex(tmp_path, "costco")
    first.reserve()
    with pytest.raises(ImageIndexBusy):
        ImageIndex(tmp_path, "costco").reserve()
    ImageIndex(tmp_path, "westelm").reserve()  # other vendors are free
    first.close()
    ImageIndex(tmp_path, "costco").reserve()


def test_a_cut_short_last_line_is_skipped(tmp_path):
    url = CDN + "1.jpg"
    index, _ = run(tmp_path, [url], FakeImages())
    with open(index.path, "a") as f:
        f.write('{"fetch_id": "half')
    assert list(index.latest()) == [url]


def test_bronze_writes_are_all_or_nothing(tmp_path, monkeypatch):
    backend = FilesystemBackend(tmp_path)
    backend.write("images/sha256/ab/x.jpg", b"one", "image/jpeg")
    with pytest.raises(AlreadyExists):
        backend.write("images/sha256/ab/x.jpg", b"two", "image/jpeg")
    assert (tmp_path / "images/sha256/ab/x.jpg").read_bytes() == b"one"

    # A write interrupted before it lands leaves nothing behind
    import os

    def boom(src, dst):
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "link", boom)
    with pytest.raises(KeyboardInterrupt):
        backend.write("images/sha256/cd/y.jpg", b"partial", "image/jpeg")
    assert not (tmp_path / "images/sha256/cd").exists() or not any(
        (tmp_path / "images/sha256/cd").iterdir()
    )
