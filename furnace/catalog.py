"""The catalog: every product URL we know, every fetch attempt, every discovery run.

Catalog holds the logic once; FileCatalog (JSON files beside a local bronze
store) and MongoCatalog (the `ingest` database) only store and load:

- urls: one UrlEntry per product (furnace.discovery.model)
- fetches: one FetchRecord per attempt, failed ones included
- discoveries: one DiscoveryRun per Discover run
"""

from __future__ import annotations

import json
import os
import threading
from abc import ABC, abstractmethod
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, Iterator, Optional

from furnace.discovery.model import (
    DiscoveryRun,
    ProductRef,
    ScopeDecision,
    UrlEntry,
    UrlStatus,
)
from furnace.records import FetchRecord, Kind, Outcome


class Listing:
    """A product as one discovery run saw it."""

    __slots__ = ("ref", "scope", "sources", "lastmod")

    def __init__(
        self,
        ref: ProductRef,
        scope: ScopeDecision,
        sources: list[str],
        lastmod: Optional[datetime],
    ):
        self.ref, self.scope, self.sources, self.lastmod = ref, scope, sources, lastmod


class Catalog(ABC):
    def __init__(self):
        self._lock = threading.RLock()

    # ------------------------------------------------------- storage primitives

    @abstractmethod
    def _load(self, vendor: str) -> dict[str, UrlEntry]: ...

    @abstractmethod
    def _by_url_key(self, url_key: str) -> Optional[UrlEntry]: ...

    @abstractmethod
    def _put(self, entries: Iterable[UrlEntry]) -> None: ...

    @abstractmethod
    def _append_fetch(self, record: FetchRecord) -> None: ...

    @abstractmethod
    def _append_run(self, run: DiscoveryRun) -> None: ...

    @abstractmethod
    def fetches(self, vendor: Optional[str] = None) -> Iterator[FetchRecord]: ...

    @abstractmethod
    def runs(self, vendor: Optional[str] = None) -> Iterator[DiscoveryRun]: ...

    def close(self) -> None:  # noqa: B027 - optional hook
        pass

    # ------------------------------------------------------------------ logic

    def entries(self, vendor: str) -> list[UrlEntry]:
        with self._lock:
            return list(self._load(vendor).values())

    def add_fetch(self, record: FetchRecord) -> None:
        """Log a fetch; for product pages, update the URL's entry."""
        with self._lock:
            self._append_fetch(record)
            if record.kind != Kind.page:
                return
            entry = self._by_url_key(record.url_key) or UrlEntry(
                id=UrlEntry.make_id(record.vendor, None, record.url_key),
                vendor=record.vendor,
                url=record.url,
                url_key=record.url_key,
            )
            _apply_fetch(entry, record)
            self._put([entry])

    def apply_discovery(
        self,
        run: DiscoveryRun,
        listings: list[Listing],
        max_missing_fraction: float,
        product_ref: Optional[Callable[[str], Optional[ProductRef]]] = None,
    ) -> DiscoveryRun:
        """Record what a run listed. Marks unlisted URLs missing only if the run
        was complete and the drop isn't suspiciously large.

        product_ref (the vendor's) lets entries first met through a fetch, under
        any URL form, merge into the product's entry."""
        from furnace.keys import url_key

        with self._lock:
            known = self._load(run.vendor)
            by_url_key = {e.url_key: e for e in known.values()}
            # url-keyed entries, by the id their product would have
            orphans: dict[str, UrlEntry] = {}
            if product_ref:
                for e in known.values():
                    ref = product_ref(e.url) if e.vendor_key is None else None
                    if ref:
                        orphans[UrlEntry.make_id(run.vendor, ref.vendor_key, "")] = e
            seen_at, counts = run.started_at, run.counts
            listed: dict[str, UrlEntry] = {}
            replaced: list[str] = []  # url-keyed entries now keyed by vendor key

            for item in listings:
                ref = item.ref
                key = url_key(ref.url)
                entry_id = UrlEntry.make_id(run.vendor, ref.vendor_key, key)
                # A URL first met through a fetch has no vendor key yet: adopt it
                entry = known.get(entry_id) or by_url_key.get(key)
                orphan = orphans.get(entry_id)
                if orphan is not None and entry is not None and orphan.id != entry.id:
                    _merge_fetch_history(entry, orphan)
                    replaced.append(orphan.id)
                elif entry is None and orphan is not None:
                    entry = orphan
                if entry is None:
                    entry = UrlEntry(
                        id=entry_id, vendor=run.vendor, url=ref.url, url_key=key
                    )
                    counts.new += 1
                elif entry.status == UrlStatus.missing:
                    counts.returned += 1
                if entry.id != entry_id:
                    replaced.append(entry.id)
                    entry.id = entry_id
                entry.url, entry.url_key, entry.vendor_key = (
                    ref.url,
                    key,
                    ref.vendor_key,
                )
                entry.first_seen_at = entry.first_seen_at or seen_at
                entry.last_seen_at = seen_at
                entry.last_seen_run = run.run_id
                entry.status = UrlStatus.active
                entry.missing_since = None
                entry.sources = sorted(set(entry.sources) | set(item.sources))
                entry.lastmod = item.lastmod or entry.lastmod
                entry.in_scope = item.scope.in_scope
                entry.scope_reason = item.scope.reason
                listed[entry.id] = entry

            # Discovered before, active, and not listed this time
            discovered = [
                e
                for e in known.values()
                if e.first_seen_at is not None and e.status == UrlStatus.active
            ]
            gone_ids = set(replaced)
            vanished = [
                e for e in discovered if e.id not in listed and e.id not in gone_ids
            ]
            if vanished and not run.complete:
                run.warnings.append(
                    f"run incomplete: not marking {len(vanished)} unlisted URLs missing"
                )
            elif vanished and len(vanished) > max_missing_fraction * len(discovered):
                run.warnings.append(
                    f"{len(vanished)} of {len(discovered)} active URLs unlisted "
                    f"(over {max_missing_fraction:.0%}): not marking them missing; "
                    "check the sitemaps"
                )
            else:
                for e in vanished:
                    e.status = UrlStatus.missing
                    e.missing_since = seen_at
                    listed[e.id] = e
                counts.missing = len(vanished)

            self._put(listed.values())
            if replaced:
                self._delete(replaced)
            self._append_run(run)
            return run

    @abstractmethod
    def _delete(self, ids: list[str]) -> None: ...


def _merge_fetch_history(target: UrlEntry, source: UrlEntry) -> None:
    """Give target source's fetch history where source's is newer."""
    if source.last_fetched_at and (
        target.last_fetched_at is None
        or source.last_fetched_at > target.last_fetched_at
    ):
        target.last_fetch_id = source.last_fetch_id
        target.last_outcome = source.last_outcome
        target.last_fetched_at = source.last_fetched_at
        target.failures = source.failures
    oks = [t for t in (target.last_ok_at, source.last_ok_at) if t]
    target.last_ok_at = max(oks) if oks else None


def _apply_fetch(entry: UrlEntry, record: FetchRecord) -> None:
    entry.last_fetch_id = record.fetch_id
    entry.last_outcome = record.outcome
    entry.last_fetched_at = record.started_at
    if record.outcome == Outcome.ok:
        entry.last_ok_at = record.started_at
        entry.failures = 0
    else:
        entry.failures += 1


class FileCatalog(Catalog):
    """JSON files in <root>/_catalog: urls.json (entries, rewritten now and then)
    and the append-only fetches.jsonl and discoveries.jsonl. urls.json records
    how many fetch lines it includes; on open, later lines are replayed, so a
    crash between saves loses nothing. Opening never writes, so status and urls
    can run while a fetch does; run one writing command at a time."""

    SAVE_EVERY = 100

    def __init__(self, root: Path):
        super().__init__()
        self.dir = Path(root) / "_catalog"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._entries: dict[str, UrlEntry] = {}
        self._fetch_lines = 0
        self._unsaved = 0
        self._open()

    @property
    def _urls_path(self) -> Path:
        return self.dir / "urls.json"

    def _open(self) -> None:
        applied = 0
        if self._urls_path.exists():
            data = json.loads(self._urls_path.read_text())
            if isinstance(data, dict) and "entries" in data:  # current format
                self._entries = {
                    e["id"]: UrlEntry.model_validate(e) for e in data["entries"]
                }
                applied = int(data.get("fetch_lines", 0))
        lines = self._read_lines("fetches.jsonl")
        self._fetch_lines = len(lines)
        index = {e.url_key: e for e in self._entries.values()}
        for line in lines[applied:]:  # replay what urls.json doesn't include yet
            record = FetchRecord.model_validate_json(line)
            if record.kind != Kind.page:
                continue
            entry = index.get(record.url_key)
            if entry is None:
                entry = UrlEntry(
                    id=UrlEntry.make_id(record.vendor, None, record.url_key),
                    vendor=record.vendor,
                    url=record.url,
                    url_key=record.url_key,
                )
                self._entries[entry.id] = entry
                index[entry.url_key] = entry
            _apply_fetch(entry, record)
        # Replayed state is saved with the next real change, never just by opening

    def _read_lines(self, name: str) -> list[str]:
        path = self.dir / name
        if not path.exists():
            return []
        return [line for line in path.read_text().splitlines() if line.strip()]

    def _save(self) -> None:
        data = {
            "fetch_lines": self._fetch_lines,
            "entries": [
                e.model_dump(mode="json")
                for e in sorted(self._entries.values(), key=lambda e: e.id)
            ],
        }
        tmp = self._urls_path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=0, sort_keys=True))
        tmp.replace(self._urls_path)
        self._unsaved = 0

    def _load(self, vendor: str) -> dict[str, UrlEntry]:
        return {
            k: e.model_copy(deep=True)
            for k, e in self._entries.items()
            if e.vendor == vendor
        }

    def _by_url_key(self, url_key: str) -> Optional[UrlEntry]:
        for e in self._entries.values():
            if e.url_key == url_key:
                return e.model_copy(deep=True)
        return None

    def _put(self, entries: Iterable[UrlEntry]) -> None:
        for e in entries:
            self._entries[e.id] = e.model_copy(deep=True)
            self._unsaved += 1
        if self._unsaved >= self.SAVE_EVERY:
            self._save()

    def _delete(self, ids: list[str]) -> None:
        for i in ids:
            self._entries.pop(i, None)
        self._save()

    def _append_fetch(self, record: FetchRecord) -> None:
        with open(self.dir / "fetches.jsonl", "a") as f:
            f.write(record.model_dump_json() + "\n")
        self._fetch_lines += 1

    def _append_run(self, run: DiscoveryRun) -> None:
        with open(self.dir / "discoveries.jsonl", "a") as f:
            f.write(run.model_dump_json() + "\n")
        self._save()

    def fetches(self, vendor: Optional[str] = None) -> Iterator[FetchRecord]:
        for line in self._read_lines("fetches.jsonl"):
            record = FetchRecord.model_validate_json(line)
            if vendor is None or record.vendor == vendor:
                yield record

    def runs(self, vendor: Optional[str] = None) -> Iterator[DiscoveryRun]:
        for line in self._read_lines("discoveries.jsonl"):
            run = DiscoveryRun.model_validate_json(line)
            if vendor is None or run.vendor == vendor:
                yield run

    def close(self) -> None:
        with self._lock:
            if self._unsaved:
                self._save()


class MongoCatalog(Catalog):
    def __init__(self, uri: str, database: str):
        super().__init__()
        from pymongo import ASCENDING, MongoClient

        self.client = MongoClient(uri, serverSelectionTimeoutMS=5000)
        db = self.client[database]
        self.urls = db["urls"]
        self.fetches_ = db["fetches"]
        self.discoveries = db["discoveries"]
        self.urls.create_index("id", unique=True)
        self.urls.create_index("url_key")
        self.urls.create_index([("vendor", ASCENDING), ("status", ASCENDING)])
        self.fetches_.create_index("fetch_id", unique=True)
        self.fetches_.create_index([("url_key", ASCENDING), ("started_at", ASCENDING)])
        self.discoveries.create_index(
            [("vendor", ASCENDING), ("started_at", ASCENDING)]
        )

    def _load(self, vendor: str) -> dict[str, UrlEntry]:
        return {
            d["id"]: UrlEntry.model_validate(d)
            for d in self.urls.find({"vendor": vendor}, {"_id": 0})
        }

    def _by_url_key(self, url_key: str) -> Optional[UrlEntry]:
        doc = self.urls.find_one({"url_key": url_key}, {"_id": 0})
        return UrlEntry.model_validate(doc) if doc else None

    def _put(self, entries: Iterable[UrlEntry]) -> None:
        from pymongo import ReplaceOne

        ops = [
            ReplaceOne({"id": e.id}, e.model_dump(mode="json"), upsert=True)
            for e in entries
        ]
        for i in range(0, len(ops), 1000):
            self.urls.bulk_write(ops[i : i + 1000], ordered=False)

    def _delete(self, ids: list[str]) -> None:
        self.urls.delete_many({"id": {"$in": ids}})

    def _append_fetch(self, record: FetchRecord) -> None:
        self.fetches_.insert_one(record.model_dump(mode="json"))

    def _append_run(self, run: DiscoveryRun) -> None:
        self.discoveries.insert_one(run.model_dump(mode="json"))

    def fetches(self, vendor: Optional[str] = None) -> Iterator[FetchRecord]:
        query = {"vendor": vendor} if vendor else {}
        for doc in self.fetches_.find(query, {"_id": 0}).sort("started_at", 1):
            yield FetchRecord.model_validate(doc)

    def runs(self, vendor: Optional[str] = None) -> Iterator[DiscoveryRun]:
        query = {"vendor": vendor} if vendor else {}
        for doc in self.discoveries.find(query, {"_id": 0}).sort("started_at", 1):
            yield DiscoveryRun.model_validate(doc)

    def close(self) -> None:
        self.client.close()


__all__ = ["Catalog", "FileCatalog", "Listing", "MongoCatalog"]
