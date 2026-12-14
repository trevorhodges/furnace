"""The fetcher interface and the rules every fetcher shares."""

from __future__ import annotations

import random
import time
from abc import ABC, abstractmethod
from typing import Any, Callable, Optional

from furnace.records import FetchResult, Outcome

# Statuses a vendor (or its bot protection) uses to turn us away
BLOCK_STATUSES = {401, 403, 429, 503}
NOT_FOUND_STATUSES = {404, 410}


def outcome_for_status(status: Optional[int], body: Optional[bytes]) -> Outcome:
    if status is None:
        return Outcome.error
    if status in NOT_FOUND_STATUSES:
        return Outcome.not_found
    if status in BLOCK_STATUSES:
        return Outcome.blocked
    if 200 <= status < 300:
        return Outcome.ok if body else Outcome.error
    return Outcome.error


def backoff_delay(
    attempt: int, rng: Callable[[float, float], float] = random.uniform
) -> float:
    """Wait before retry number `attempt` (1-based): a random 3-9s, then 3-15s,
    3-27s, ... up to 3-63s, as Zyte recommends for ban responses."""
    return rng(3.0, 3.0 + min(6.0 * 2 ** (attempt - 1), 60.0))


class FetcherUnavailable(Exception):
    """The fetcher can't serve anyone right now (out of credit, a suspended
    account, a bad key): not the vendor's doing. The run halts and does not
    fall back to another fetcher; the pages stay due."""


class Fetcher(ABC):
    """Downloads one URL. Never parses what it gets."""

    name: str = ""
    # How many fetches may run at once through one instance
    max_concurrency: int = 4

    def __init__(
        self,
        options: Optional[dict[str, Any]] = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.options = dict(options or {})
        self._sleep = sleep

    @abstractmethod
    def fetch(self, url: str) -> FetchResult:
        """Fetch url. Never raises for vendor or network failures: returns a
        FetchResult whose outcome says what happened."""

    def close(self) -> None:  # noqa: B027 - optional hook
        """Release any connection or browser the fetcher holds."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
