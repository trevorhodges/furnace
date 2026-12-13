"""The Fetch step: download URLs through a fetcher into bronze and the catalog."""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Iterable, Optional

from furnace.bronze import BronzeStore
from furnace.catalog import Catalog
from furnace.fetchers.base import Fetcher
from furnace.keys import canonical_url
from furnace.records import FetchRecord, Kind

logger = logging.getLogger(__name__)


def run_fetch(
    urls: Iterable[str],
    *,
    vendor: str,
    fetcher: Fetcher,
    store: BronzeStore,
    catalog: Catalog,
    kind: Kind = Kind.page,
    concurrency: int = 2,
    delay_s: float = 0.0,
    on_record: Optional[Callable[[FetchRecord], None]] = None,
    sleep: Callable[[float], None] = time.sleep,
) -> list[FetchRecord]:
    """Fetch each URL once, store it and record it. Returns the records in the
    order the URLs were given. delay_s is a pause after each fetch, per worker,
    to stay polite to the vendor."""
    unique = list(dict.fromkeys(canonical_url(u) for u in urls))
    workers = max(1, min(concurrency, fetcher.max_concurrency, len(unique) or 1))

    def one(url: str) -> FetchRecord:
        result = fetcher.fetch(url)
        record = store.save(result, vendor, kind)
        catalog.add_fetch(record)
        logger.info(
            "%s %s %s %s", record.outcome.value, record.http_status, record.fetcher, url
        )
        if on_record:
            on_record(record)
        if delay_s:
            sleep(delay_s)
        return record

    if workers == 1:
        return [one(u) for u in unique]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(one, unique))
