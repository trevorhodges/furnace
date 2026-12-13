"""The catalog: every product URL we know, every fetch attempt, every discovery run.

Catalog holds the logic once; FileCatalog (JSON files beside a local bronze
store) and MongoCatalog (the `ingest` database) only store and load:

- urls: one UrlEntry per product (furnace.discovery.model)
- fetches: one FetchRecord per attempt, failed ones included
- discoveries: one DiscoveryRun per Discover run
"""

from __future__ import annotations

import fcntl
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
from furnace.keys import check_vendor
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
    def _by_url_key(self, vendor: str, url_key: str) -> Optional[UrlEntry]: ...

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

    def reserve(self, vendor: str) -> None:  # noqa: B027 - optional hook
        """Claim the right to write this vendor's entries before doing any work;
        raises CatalogBusy if another process has it."""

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
            entry = self._by_url_key(record.vendor, record.url_key) or UrlEntry(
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


class CatalogBusy(RuntimeError):
    """Another process is writing this vendor's catalog."""


class _VendorFiles:
    """One vendor's catalog files, loaded on first use."""

    def __init__(self, dir: Path):
        self.dir = dir
        self.entries: dict[str, UrlEntry] = {}
        self.fetch_lines = 0
        self.unsaved = 0
        self.lock_file = None  # held from the first write until close


class FileCatalog(Catalog):
    """JSON files, one directory per vendor: <root>/_catalog/<vendor>/ holds
    urls.json (entries, rewritten now and then) and the append-only
    fetches.jsonl and discoveries.jsonl. urls.json records how many fetch lines
    it includes; on open, later lines are replayed, so a crash between saves
    loses nothing.

    Commands for different vendors can run at once. Writing to a vendor takes
    its lock (`.lock`, held until close), so a second writer for the same
    vendor fails with CatalogBusy instead of overwriting the first one's work.
    Reading never locks or writes: status and urls run alongside anything."""

    SAVE_EVERY = 100

    def __init__(self, root: Path):
        super().__init__()
        self.dir = Path(root) / "_catalog"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._vendors: dict[str, _VendorFiles] = {}
        _migrate_shared_files(self.dir)

    # -- per-vendor state

    def _files(self, vendor: str) -> _VendorFiles:
        files = self._vendors.get(vendor)
        if files is None:
            files = _VendorFiles(self.dir / check_vendor(vendor))
            self._open(files)
            self._vendors[vendor] = files
        return files

    def _writable(self, vendor: str) -> _VendorFiles:
        files = self._files(vendor)
        if files.lock_file is None:
            files.dir.mkdir(parents=True, exist_ok=True)
            handle = open(files.dir / ".lock", "a+")
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                handle.seek(0)
                holder = handle.read().strip() or "another process"
                handle.close()
                raise CatalogBusy(
                    f"{vendor}'s catalog is being written by {holder}; "
                    "wait for it to finish (other vendors are free)"
                ) from None
            handle.seek(0)
            handle.truncate()
            handle.write(f"pid {os.getpid()}\n")
            handle.flush()
            files.lock_file = handle
            # Another process may have written since we loaded: load again
            # now that nobody else can
            self._open(files)
        return files

    def _open(self, files: _VendorFiles) -> None:
        files.entries, applied = {}, 0
        urls = files.dir / "urls.json"
        if urls.exists():
            data = json.loads(urls.read_text())
            if isinstance(data, dict) and "entries" in data:
                files.entries = {
                    e["id"]: UrlEntry.model_validate(e) for e in data["entries"]
                }
                applied = int(data.get("fetch_lines", 0))
        lines = _read_lines(files.dir / "fetches.jsonl")
        files.fetch_lines = len(lines)
        index = {e.url_key: e for e in files.entries.values()}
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
                files.entries[entry.id] = entry
                index[entry.url_key] = entry
            _apply_fetch(entry, record)
        files.unsaved = 0
        # Replayed state is saved with the next real change, never just by opening

    def _save(self, files: _VendorFiles) -> None:
        data = {
            "fetch_lines": files.fetch_lines,
            "entries": [
                e.model_dump(mode="json")
                for e in sorted(files.entries.values(), key=lambda e: e.id)
            ],
        }
        urls = files.dir / "urls.json"
        tmp = urls.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=0, sort_keys=True))
        tmp.replace(urls)
        files.unsaved = 0

    def reserve(self, vendor: str) -> None:
        with self._lock:
            self._writable(vendor)

    # -- Catalog primitives

    def _load(self, vendor: str) -> dict[str, UrlEntry]:
        return {
            k: e.model_copy(deep=True) for k, e in self._files(vendor).entries.items()
        }

    def _by_url_key(self, vendor: str, url_key: str) -> Optional[UrlEntry]:
        for e in self._files(vendor).entries.values():
            if e.url_key == url_key:
                return e.model_copy(deep=True)
        return None

    def _put(self, entries: Iterable[UrlEntry]) -> None:
        for e in entries:
            files = self._writable(e.vendor)
            files.entries[e.id] = e.model_copy(deep=True)
            files.unsaved += 1
            if files.unsaved >= self.SAVE_EVERY:
                self._save(files)

    def _delete(self, ids: list[str]) -> None:
        for vendor in {i.split(":", 1)[0] for i in ids}:
            files = self._writable(vendor)
            for i in ids:
                files.entries.pop(i, None)
            self._save(files)

    def _append_fetch(self, record: FetchRecord) -> None:
        files = self._writable(record.vendor)
        with open(files.dir / "fetches.jsonl", "a") as f:
            f.write(record.model_dump_json() + "\n")
        files.fetch_lines += 1

    def _append_run(self, run: DiscoveryRun) -> None:
        files = self._writable(run.vendor)
        with open(files.dir / "discoveries.jsonl", "a") as f:
            f.write(run.model_dump_json() + "\n")
        self._save(files)

    def _vendor_dirs(self, vendor: Optional[str]) -> list[Path]:
        if vendor is not None:
            return [self.dir / check_vendor(vendor)]
        return sorted(p for p in self.dir.iterdir() if p.is_dir())

    def fetches(self, vendor: Optional[str] = None) -> Iterator[FetchRecord]:
        for d in self._vendor_dirs(vendor):
            for line in _read_lines(d / "fetches.jsonl"):
                yield FetchRecord.model_validate_json(line)

    def runs(self, vendor: Optional[str] = None) -> Iterator[DiscoveryRun]:
        for d in self._vendor_dirs(vendor):
            for line in _read_lines(d / "discoveries.jsonl"):
                yield DiscoveryRun.model_validate_json(line)

    def close(self) -> None:
        with self._lock:
            for files in self._vendors.values():
                if files.lock_file is not None:
                    if files.unsaved:
                        self._save(files)
                    files.lock_file.close()  # releases the lock
                    files.lock_file = None


def _read_lines(path: Path) -> list[str]:
    if not path.exists():
        return []
    return [line for line in path.read_text().splitlines() if line.strip()]


def _vendor_of(line: str) -> str:
    return json.loads(line)["vendor"]


def _migrate_shared_files(catalog_dir: Path) -> None:
    """Split the old shared catalog (_catalog/urls.json, fetches.jsonl,
    discoveries.jsonl) into per-vendor directories, once. The old files are
    kept as *.premigration. Stop every running furnace command first: one
    still using the old files would write them again."""
    shared = [
        catalog_dir / n for n in ("urls.json", "fetches.jsonl", "discoveries.jsonl")
    ]
    if not any(p.exists() for p in shared):
        return
    with open(catalog_dir / ".migrate.lock", "a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        if not any(p.exists() for p in shared):
            return  # another process just did it
        urls_path, fetches_path, runs_path = shared
        entries: list[dict] = []
        applied = 0
        if urls_path.exists():
            data = json.loads(urls_path.read_text())
            if isinstance(data, dict) and "entries" in data:
                entries, applied = data["entries"], int(data.get("fetch_lines", 0))
        lines = _read_lines(fetches_path)
        by_vendor: dict[str, dict] = {}

        def slot(vendor: str) -> dict:
            return by_vendor.setdefault(
                vendor, {"entries": [], "fetches": [], "applied": 0, "runs": []}
            )

        for e in entries:
            slot(e["vendor"])["entries"].append(e)
        for i, line in enumerate(lines):
            s = slot(_vendor_of(line))
            s["fetches"].append(line)
            if i < applied:
                s["applied"] += 1
        for line in _read_lines(runs_path):
            slot(_vendor_of(line))["runs"].append(line)

        for vendor, s in by_vendor.items():
            d = catalog_dir / check_vendor(vendor)
            if (d / "urls.json").exists() or (d / "fetches.jsonl").exists():
                raise RuntimeError(
                    f"can't migrate the shared catalog: {d} already has files"
                )
            d.mkdir(parents=True, exist_ok=True)
            for name, rows in (
                ("fetches.jsonl", s["fetches"]),
                ("discoveries.jsonl", s["runs"]),
            ):
                if rows:
                    (d / name).write_text("\n".join(rows) + "\n")
            if s["entries"]:
                doc = {"fetch_lines": s["applied"], "entries": s["entries"]}
                (d / "urls.json").write_text(json.dumps(doc, indent=0, sort_keys=True))
        for p in shared:
            if p.exists():
                p.rename(p.with_name(p.name + ".premigration"))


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

    def _by_url_key(self, vendor: str, url_key: str) -> Optional[UrlEntry]:
        doc = self.urls.find_one({"vendor": vendor, "url_key": url_key}, {"_id": 0})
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
