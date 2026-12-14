"""The image fetch (ING-019): image URLs from vendor records -> bronze images.

Furnace doesn't parse pages, so the URLs come from Foundry, whose vendor records
list each page's images in order (``foundry image-urls``). Images are stored by
content hash (``images/sha256/<ab>/<sha256>.<ext>``), so one shared by several
pages or variants is stored once; which page shows it, and where, stays in the
vendor record.

Each attempt is recorded in an image index beside the catalog,
``_catalog/<vendor>/images.jsonl``, with its own lock (``.images.lock``). The
page catalog isn't opened, so an image fetch runs alongside a page fetch for
the same vendor. Readers (Foundry) map an image URL to its stored object from
the index's latest ``ok`` record and never lock it.
"""

from __future__ import annotations

import fcntl
import os
import threading
from collections.abc import Iterable, Iterator
from pathlib import Path

import httpx

from furnace.fetch import Pacer, run_fetch
from furnace.fetchers.base import Fetcher
from furnace.fetchers.http import USER_AGENT, HttpFetcher
from furnace.keys import canonical_url, check_vendor
from furnace.records import FetchRecord, FetchResult, Kind, Outcome

# Outcomes that settle an image: stored, or the vendor says it's gone
SETTLED = (Outcome.ok, Outcome.not_found)

# Formats the apps and the vision models Enrich uses all take. Image CDNs pick
# the format from the Accept header whatever the URL's extension, and Costco's
# ignores q-values: AVIF if the header names it (the vision APIs refuse AVIF),
# else WebP if it names WebP, else JPEG (2026-12-13). This header gets WebP at
# full resolution and about JPEG's size. A stored image in any other format is
# fetched again.
USABLE = ("image/jpeg", "image/png", "image/webp", "image/gif")
ACCEPT = "image/jpeg,image/png;q=0.9,image/webp;q=0.8,image/*;q=0.5"


class ImageIndexBusy(RuntimeError):
    pass


class ImageIndex:
    """Append-only record of image fetches for one vendor. Duck-types the
    catalog's ``add_fetch`` for ``run_fetch``."""

    def __init__(self, root: Path, vendor: str):
        self.vendor = check_vendor(vendor)
        self.dir = Path(root) / "_catalog" / vendor
        self.path = self.dir / "images.jsonl"
        self._lock_file = None
        self._write = threading.Lock()

    def records(self) -> Iterator[FetchRecord]:
        """Every recorded attempt, oldest first. A line that doesn't parse is
        one being written (or cut short by a crash): skipped."""
        if not self.path.exists():
            return
        with open(self.path) as f:
            for line in f:
                try:
                    yield FetchRecord.model_validate_json(line)
                except ValueError:
                    continue

    def latest(self) -> dict[str, FetchRecord]:
        """The latest attempt per canonical image URL."""
        return {canonical_url(r.url): r for r in self.records()}

    def reserve(self) -> None:
        """Take the writer's lock; a second writer gets ImageIndexBusy."""
        if self._lock_file is not None:
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        handle = open(self.dir / ".images.lock", "a+")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            raise ImageIndexBusy(
                f"{self.vendor}'s images are being fetched by another process"
            ) from None
        handle.seek(0)
        handle.truncate()
        handle.write(f"pid {os.getpid()}\n")
        handle.flush()
        self._lock_file = handle

    def add_fetch(self, record: FetchRecord) -> None:
        if self._lock_file is None:
            raise RuntimeError("reserve() the image index before writing")
        line = record.model_dump_json() + "\n"
        with self._write, open(self.path, "a") as f:
            f.write(line)
            f.flush()
            os.fsync(f.fileno())

    def close(self) -> None:
        if self._lock_file is not None:
            self._lock_file.close()  # releases the lock
            self._lock_file = None


class ImageCheck(Fetcher):
    """Wraps a fetcher: a 2xx answer that isn't an image (an error or bot-check
    page served with 200) is an error, and its body isn't stored."""

    def __init__(self, inner: Fetcher):
        super().__init__(inner.options)
        self.inner = inner
        self.name = inner.name
        self.max_concurrency = inner.max_concurrency

    def fetch(self, url: str) -> FetchResult:
        result = self.inner.fetch(url)
        mime = (result.content_type or "").split(";")[0].strip().lower()
        if result.outcome == Outcome.ok and not mime.startswith("image/"):
            return result.model_copy(
                update={
                    "outcome": Outcome.error,
                    "error": f"not an image: {mime or 'no content type'}",
                    "body": None,
                }
            )
        return result

    def close(self) -> None:
        self.inner.close()


def image_fetcher(options: dict | None = None) -> Fetcher:
    """Plain HTTP asking for images. Image CDNs (Costco's gdx-assets) have no
    bot check."""
    options = dict(options or {})
    client = httpx.Client(
        timeout=60.0,
        follow_redirects=True,
        headers={
            "User-Agent": options.get("user_agent", USER_AGENT),
            "Accept": ACCEPT,
        },
    )
    return ImageCheck(HttpFetcher(options, client=client))


def due(urls: Iterable[str], index: ImageIndex, retry_failed: bool = True) -> list:
    """The URLs still to fetch, in order, each once: not yet settled (stored in
    a usable format, or gone). Failed attempts are tried again unless
    retry_failed is False."""
    latest = index.latest()
    out = []
    for url in dict.fromkeys(canonical_url(u) for u in urls):
        last = latest.get(url)
        if (
            last is None
            or (retry_failed and last.outcome not in SETTLED)
            or (last.outcome == Outcome.ok and not usable(last))
        ):
            out.append(url)
    return out


def usable(record: FetchRecord) -> bool:
    mime = (record.content_type or "").split(";")[0].strip().lower()
    return mime in USABLE


def run_images(
    urls: Iterable[str],
    *,
    vendor: str,
    fetcher: Fetcher,
    store,
    index: ImageIndex,
    pacer: Pacer,
    concurrency: int = 2,
    sleep=None,
) -> list[FetchRecord]:
    """Fetch the given image URLs into bronze, recording each attempt."""
    index.reserve()
    kwargs = {"sleep": sleep} if sleep else {}
    return run_fetch(
        urls,
        vendor=vendor,
        fetcher=fetcher,
        store=store,
        catalog=index,
        kind=Kind.image,
        concurrency=concurrency,
        pacer=pacer,
        **kwargs,
    )


def summary(index: ImageIndex) -> dict:
    """Counts over the latest attempt per URL, for status output."""
    latest = index.latest().values()
    counts: dict = {}
    for r in latest:
        counts[r.outcome.value] = counts.get(r.outcome.value, 0) + 1
    counts["unusable format"] = sum(
        1 for r in latest if r.outcome == Outcome.ok and not usable(r)
    )
    stored = {r.content_sha256: r.bytes or 0 for r in latest if r.outcome == Outcome.ok}
    counts["distinct images"] = len(stored)
    counts["bytes"] = sum(stored.values())
    return counts
