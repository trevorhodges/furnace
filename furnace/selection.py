"""Which product URLs are due for a fetch."""

from __future__ import annotations

from datetime import datetime
from typing import Iterable, Optional

from furnace.discovery.model import RetryPolicy, UrlEntry, UrlStatus
from furnace.records import Outcome

NEVER, RETRY, REFRESH = 0, 1, 2  # priority: lower first


def due_reason(
    entry: UrlEntry, policy: RetryPolicy, now: datetime, include_unscoped: bool = False
) -> Optional[int]:
    """NEVER, RETRY or REFRESH if the entry should be fetched now, else None."""
    if entry.status != UrlStatus.active:
        return None
    if entry.in_scope is False or (entry.in_scope is None and not include_unscoped):
        return None
    if entry.last_fetched_at is None:
        return NEVER
    if entry.last_ok_at is not None:
        # We hold a good page, whatever later attempts did: only refresh it
        if policy.refresh_after and entry.last_ok_at <= now - policy.refresh_after:
            return REFRESH
        return None
    if entry.last_outcome == Outcome.not_found:
        return None  # the vendor says it's gone; the next discovery will agree
    if entry.failures >= policy.max_failures:
        return None
    wait = policy.retry_after * 2 ** max(entry.failures - 1, 0)
    return RETRY if entry.last_fetched_at <= now - wait else None


def select_due(
    entries: Iterable[UrlEntry],
    policy: RetryPolicy,
    now: datetime,
    limit: Optional[int] = None,
    include_unscoped: bool = False,
) -> list[UrlEntry]:
    """Never-fetched first (oldest-discovered first), then retries (longest
    waiting first), then refreshes."""
    ranked = []
    for e in entries:
        reason = due_reason(e, policy, now, include_unscoped)
        if reason is not None:
            since = e.last_fetched_at or e.first_seen_at or now
            ranked.append((reason, since, e.id, e))
    ranked.sort(key=lambda r: r[:3])
    chosen = [r[3] for r in ranked]
    return chosen[:limit] if limit is not None else chosen
