"""The catalog: which URLs we know and every fetch attempt, failed ones included.

MongoCatalog uses the `ingest` database (collections `urls` and `fetches`).
FileCatalog keeps the same documents as JSON files beside a local bronze store,
for tests, pilots and the golden set.
"""

from __future__ import annotations

import json
import threading
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Iterator, Optional

from furnace.records import FetchRecord, Kind, utc_now


class Catalog(ABC):
    @abstractmethod
    def add_fetch(self, record: FetchRecord) -> None:
        """Record a fetch and point its URL's entry at it."""

    @abstractmethod
    def fetches(self, vendor: Optional[str] = None) -> Iterator[FetchRecord]: ...

    def close(self) -> None:  # noqa: B027 - optional hook
        pass


def _url_update(record: FetchRecord) -> dict:
    return {
        "vendor": record.vendor,
        "kind": record.kind.value,
        "url": record.url,
        "url_key": record.url_key,
        "last_fetch_id": record.fetch_id,
        "last_outcome": record.outcome.value,
        "last_fetched_at": record.started_at.isoformat(),
    }


class FileCatalog(Catalog):
    def __init__(self, root: Path):
        self.dir = Path(root) / "_catalog"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def add_fetch(self, record: FetchRecord) -> None:
        with self._lock:
            with open(self.dir / "fetches.jsonl", "a") as f:
                f.write(record.model_dump_json() + "\n")
            urls_path = self.dir / "urls.json"
            urls = json.loads(urls_path.read_text()) if urls_path.exists() else {}
            entry = urls.get(record.url_key) or {"discovered_at": utc_now().isoformat()}
            entry.update(_url_update(record))
            urls[record.url_key] = entry
            tmp = urls_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(urls, indent=1, sort_keys=True))
            tmp.replace(urls_path)

    def fetches(self, vendor: Optional[str] = None) -> Iterator[FetchRecord]:
        path = self.dir / "fetches.jsonl"
        if not path.exists():
            return
        for line in path.read_text().splitlines():
            if line.strip():
                record = FetchRecord.model_validate_json(line)
                if vendor is None or record.vendor == vendor:
                    yield record


class MongoCatalog(Catalog):
    def __init__(self, uri: str, database: str):
        from pymongo import ASCENDING, MongoClient

        self.client = MongoClient(uri, serverSelectionTimeoutMS=5000)
        db = self.client[database]
        self.urls = db["urls"]
        self.fetches_ = db["fetches"]
        self.urls.create_index("url_key", unique=True)
        self.urls.create_index([("vendor", ASCENDING), ("kind", ASCENDING)])
        self.fetches_.create_index("fetch_id", unique=True)
        self.fetches_.create_index([("url_key", ASCENDING), ("started_at", ASCENDING)])

    def add_fetch(self, record: FetchRecord) -> None:
        self.fetches_.insert_one(record.model_dump(mode="json"))
        self.urls.update_one(
            {"url_key": record.url_key},
            {
                "$set": _url_update(record),
                "$setOnInsert": {"discovered_at": utc_now().isoformat()},
            },
            upsert=True,
        )

    def fetches(self, vendor: Optional[str] = None) -> Iterator[FetchRecord]:
        query = {"vendor": vendor} if vendor else {}
        for doc in self.fetches_.find(query, {"_id": 0}).sort("started_at", 1):
            yield FetchRecord.model_validate(doc)

    def close(self) -> None:
        self.client.close()


__all__ = ["Catalog", "FileCatalog", "MongoCatalog", "Kind"]
