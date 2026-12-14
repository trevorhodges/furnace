"""The Fetch step: download URLs through a fetcher into bronze and the catalog."""

from __future__ import annotations

import logging
import random
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Iterable, Optional, Sequence

from furnace.bronze import BronzeStore
from furnace.catalog import Catalog
from furnace.discovery.model import FetchPlan
from furnace.fetchers.base import Fetcher, FetcherUnavailable, backoff_delay
from furnace.keys import canonical_url
from furnace.records import FetchRecord, Kind, Outcome

logger = logging.getLogger(__name__)


SETTLED = (Outcome.ok, Outcome.not_found)  # the vendor answered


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
    attempts: int = 1,
    complete: Optional[Callable[[bytes], bool]] = None,
    retry_wait: Callable[[int], float] = backoff_delay,
) -> list[FetchRecord]:
    """Fetch each URL, store it and record it. Returns every attempt's record,
    in the order the URLs were given, minus URLs skipped because the pacer
    stopped the run. delay_s (or the pacer) sets the pause after each fetch,
    per worker, to stay polite to the vendor.

    attempts: tries per URL while it fails (blocked, error, incomplete), with
    retry_wait(n) seconds before try n+1. complete(body): whether a page that
    came back ok really holds the product; one that doesn't is recorded as
    blocked (bot checks often answer 200)."""
    unique = list(dict.fromkeys(canonical_url(u) for u in urls))
    workers = max(1, min(concurrency, fetcher.max_concurrency, len(unique) or 1))
    pacer = pacer or Pacer(delay_s)

    def one(url: str) -> list[FetchRecord]:
        records: list[FetchRecord] = []
        pause = 0.0
        for attempt in range(1, max(1, attempts) + 1):
            if pacer.stopped:
                break
            if attempt > 1:
                sleep(retry_wait(attempt - 1))
            try:
                result = fetcher.fetch(url)
            except FetcherUnavailable as e:
                if pacer.halt(f"{fetcher.name} is unavailable: {e}"):
                    logger.error("halting: %s; the rest stay due", pacer.reason)
                break
            if (
                complete
                and result.outcome == Outcome.ok
                and not complete(result.body or b"")
            ):
                result.outcome = Outcome.blocked
                result.error = "incomplete page: no product data in it"
            record = store.save(result, vendor, kind)
            catalog.add_fetch(record)
            records.append(record)
            logger.info(
                "%s %s %s %s%s",
                record.outcome.value,
                record.http_status,
                record.fetcher,
                url,
                f" (try {attempt})" if attempt > 1 else "",
            )
            if on_record:
                on_record(record)
            pause = pacer.after(record.outcome)
            if record.outcome in SETTLED:
                break
        if records:
            pacer.settle(records[-1].outcome)
            if pacer.stopped:
                logger.warning("stopping: %s; the rest stay due", pacer.reason)
            elif pause:
                sleep(pause)
        return records

    if workers == 1:
        per_url = [one(u) for u in unique]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            per_url = list(pool.map(one, unique))
    return [r for records in per_url for r in records]


def run_plans(
    urls: Iterable[str],
    plans: Sequence[FetchPlan],
    *,
    open_fetcher: Callable[[FetchPlan], Fetcher],
    vendor: str,
    store: BronzeStore,
    catalog: Catalog,
    complete: Optional[Callable[[bytes], bool]] = None,
    concurrency: Optional[int] = None,
    delay_s: Optional[float] = None,
    sleep: Callable[[float], None] = time.sleep,
    retry_wait: Callable[[int], float] = backoff_delay,
    on_halt: Optional[Callable[[str], None]] = None,
) -> tuple[list[FetchRecord], list[str]]:
    """Fetch product pages with the first plan; if it gives up on the site,
    carry on with the next plan, and so on. The URLs a plan didn't settle
    (never tried, or failed every attempt) go to the next one. Returns every
    record, and the URLs no plan settled because the last one gave up too.
    A fetcher that is unavailable (FetcherUnavailable: out of credit) halts the
    run instead: on_halt gets the reason, and no fallback is tried."""
    remaining = list(dict.fromkeys(canonical_url(u) for u in urls))
    records: list[FetchRecord] = []
    for i, plan in enumerate(plans):
        pacer = Pacer.of(plan, delay_s)
        with open_fetcher(plan) as fetcher:
            got = run_fetch(
                remaining,
                vendor=vendor,
                fetcher=fetcher,
                store=store,
                catalog=catalog,
                kind=Kind.page,
                concurrency=concurrency or plan.concurrency,
                sleep=sleep,
                pacer=pacer,
                attempts=plan.attempts,
                complete=complete,
                retry_wait=retry_wait,
            )
        records += got
        if not pacer.stopped:
            return records, []
        if pacer.halted:  # the fetcher, not the site: don't fall back
            if on_halt:
                on_halt(pacer.reason)
            done = {r.url for r in got if r.outcome in SETTLED}
            return records, [u for u in remaining if u not in done]
        last = {r.url: r.outcome for r in got}  # attempts come in order
        remaining = [u for u in remaining if last.get(u) not in SETTLED]
        if i + 1 < len(plans) and remaining:
            logger.warning(
                "switching from %s to %s for the %d pages left",
                plan.fetcher,
                plans[i + 1].fetcher,
                len(remaining),
            )
    return records, remaining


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
        give_up_above: Optional[float] = None,
        give_up_window: int = 20,
    ):
        self.delay_s, self.jitter, self.max_delay_s = delay_s, jitter, max_delay_s
        self.stop_after_failures = stop_after_failures
        self.give_up_above = give_up_above
        self.recent: deque[bool] = deque(maxlen=max(1, give_up_window))
        self.rng = rng or random.Random()
        self.failures = 0
        self.stopped = False
        self.halted = False
        self.reason = ""
        self._lock = threading.Lock()

    @classmethod
    def of(cls, plan, delay_s: Optional[float] = None) -> "Pacer":
        return cls(
            plan.delay_s if delay_s is None else delay_s,
            plan.jitter,
            plan.max_delay_s,
            plan.stop_after_failures,
            give_up_above=plan.give_up_above,
            give_up_window=plan.give_up_window,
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
                    self.reason = self.reason or f"{self.failures} failures in a row"
            base = min(
                self.delay_s * 2**self.failures, max(self.max_delay_s, self.delay_s)
            )
            return base * self.rng.uniform(1 - self.jitter, 1 + self.jitter)

    def settle(self, outcome: Outcome) -> None:
        """Record a URL's final outcome, after its retries. Stops the run when
        more than give_up_above of the last give_up_window URLs failed: a site
        that blocks every other page never makes failures in a row."""
        with self._lock:
            self.recent.append(outcome not in SETTLED)
            window = self.recent.maxlen or 1
            failed = sum(self.recent)
            if (
                self.give_up_above is not None
                and len(self.recent) == window
                and failed / window > self.give_up_above
            ):
                self.stopped = True
                self.reason = self.reason or (
                    f"{failed} of the last {window} pages failed"
                )

    def halt(self, reason: str) -> bool:
        """Stop the run for a reason that isn't the site's (the fetcher is
        unavailable). True for the first caller only, so it is logged once."""
        with self._lock:
            first = not self.halted
            self.stopped = self.halted = True
            if first:
                self.reason = reason
            return first
