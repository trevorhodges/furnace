"""The Fetch step: download URLs through a fetcher into bronze and the catalog."""

from __future__ import annotations

import logging
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Iterable, Optional

from furnace.bronze import BronzeStore
from furnace.catalog import Catalog
from furnace.fetchers.base import Fetcher
from furnace.keys import canonical_url
from furnace.records import FetchRecord, Kind, Outcome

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
    pacer: Optional["Pacer"] = None,
) -> list[FetchRecord]:
    """Fetch each URL once, store it and record it. Returns the records in the
    order the URLs were given, minus any skipped because the pacer stopped the
    run. delay_s (or the pacer) sets the pause after each fetch, per worker, to
    stay polite to the vendor."""
    unique = list(dict.fromkeys(canonical_url(u) for u in urls))
    workers = max(1, min(concurrency, fetcher.max_concurrency, len(unique) or 1))
    pacer = pacer or Pacer(delay_s)

    def one(url: str) -> Optional[FetchRecord]:
        if pacer.stopped:
            return None
        result = fetcher.fetch(url)
        record = store.save(result, vendor, kind)
        catalog.add_fetch(record)
        logger.info(
            "%s %s %s %s", record.outcome.value, record.http_status, record.fetcher, url
        )
        if on_record:
            on_record(record)
        pause = pacer.after(record.outcome)
        if pacer.stopped:
            logger.warning(
                "stopping: %d failures in a row; the rest stay due", pacer.failures
            )
        elif pause:
            sleep(pause)
        return record

    if workers == 1:
        records = [one(u) for u in unique]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            records = list(pool.map(one, unique))
    return [r for r in records if r is not None]


class Pacer:
    """Pauses between fetches: jittered, doubling on consecutive failures, and
    stopping the run after too many. not_found is the vendor answering, so it
    counts as success here."""

    def __init__(
        self,
        delay_s: float = 0.0,
        jitter: float = 0.0,
        max_delay_s: float = 300.0,
        stop_after_failures: Optional[int] = None,
        rng: Optional[random.Random] = None,
    ):
        self.delay_s, self.jitter, self.max_delay_s = delay_s, jitter, max_delay_s
        self.stop_after_failures = stop_after_failures
        self.rng = rng or random.Random()
        self.failures = 0
        self.stopped = False
        self._lock = threading.Lock()

    @classmethod
    def of(cls, plan, delay_s: Optional[float] = None) -> "Pacer":
        return cls(
            plan.delay_s if delay_s is None else delay_s,
            plan.jitter,
            plan.max_delay_s,
            plan.stop_after_failures,
        )

    def after(self, outcome: Outcome) -> float:
        """Record an outcome; return the pause before this worker's next fetch."""
        with self._lock:
            if outcome in (Outcome.ok, Outcome.not_found):
                self.failures = 0
            else:
                self.failures += 1
                if (
                    self.stop_after_failures
                    and self.failures >= self.stop_after_failures
                ):
                    self.stopped = True
            base = min(
                self.delay_s * 2**self.failures, max(self.max_delay_s, self.delay_s)
            )
            return base * self.rng.uniform(1 - self.jitter, 1 + self.jitter)
