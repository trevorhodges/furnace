"""The bronze store: fetched bytes, exactly as received, never overwritten.

Layout (docs/design/ingestion-pipeline.md#bronze-layout):

    pages/<vendor>/<url_key>/<stamp>.<fetcher>.html.gz      the page
    pages/<vendor>/<url_key>/<stamp>.<fetcher>.json         its FetchRecord
    listings/<vendor>/<url_key>/...                         the same, for listings
    sitemaps/<vendor>/<url_key>/<stamp>.<fetcher>.xml.gz    robots.txt (.txt), sitemaps
    images/sha256/<ab>/<sha256>.<ext>                       images, by content

The .json beside each object makes bronze readable without the catalog, and lets
the catalog be rebuilt from it.
"""

from __future__ import annotations

import gzip
import os
import threading
import uuid
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Optional

from furnace.keys import check_vendor, stamp, url_key
from furnace.records import FetchRecord, FetchResult, Kind, Outcome

TEXT_EXTENSIONS = {
    "text/html": "html",
    "application/xhtml+xml": "html",
    "application/xml": "xml",
    "text/xml": "xml",
    "text/plain": "txt",
    "application/json": "json",
}
IMAGE_EXTENSIONS = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/avif": "avif",
    "image/gif": "gif",
}


class AlreadyExists(Exception):
    pass


class Backend(ABC):
    @abstractmethod
    def exists(self, key: str) -> bool: ...

    @abstractmethod
    def write(self, key: str, data: bytes, content_type: str) -> None:
        """Write a new object. Raises AlreadyExists rather than overwrite."""

    @abstractmethod
    def read(self, key: str) -> bytes: ...


class FilesystemBackend(Backend):
    def __init__(self, root: Path):
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if self.root.resolve() not in path.parents:
            raise ValueError(f"key escapes the store: {key!r}")
        return path

    def exists(self, key: str) -> bool:
        return self._path(key).exists()

    def write(self, key: str, data: bytes, content_type: str) -> None:
        """Write once, all or nothing: the bytes go to a temporary file that is
        then linked into place, so an interrupted write never leaves a partial
        object for a later write to mistake as stored."""
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            raise AlreadyExists(key)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            with open(tmp, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.link(tmp, path)  # fails if it exists: never overwrites
        except FileExistsError as e:
            raise AlreadyExists(key) from e
        finally:
            tmp.unlink(missing_ok=True)

    def read(self, key: str) -> bytes:
        return self._path(key).read_bytes()


class S3Backend(Backend):
    def __init__(self, client, bucket: str):
        self.client = client
        self.bucket = bucket

    @classmethod
    def connect(cls, endpoint_url, bucket, access_key, secret_key) -> "S3Backend":
        import boto3

        client = boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
        )
        existing = {b["Name"] for b in client.list_buckets().get("Buckets", [])}
        if bucket not in existing:
            client.create_bucket(Bucket=bucket)
        return cls(client, bucket)

    def exists(self, key: str) -> bool:
        from botocore.exceptions import ClientError

        try:
            self.client.head_object(Bucket=self.bucket, Key=key)
            return True
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey"):
                return False
            raise

    def write(self, key: str, data: bytes, content_type: str) -> None:
        from botocore.exceptions import ClientError

        try:
            # IfNoneMatch="*": S3 and MinIO refuse to replace an existing object
            self.client.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=data,
                ContentType=content_type,
                IfNoneMatch="*",
            )
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") == "PreconditionFailed":
                raise AlreadyExists(key) from e
            raise

    def read(self, key: str) -> bytes:
        return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()


class BronzeStore:
    def __init__(self, backend: Backend):
        self.backend = backend

    def save(self, result: FetchResult, vendor: str, kind: Kind) -> FetchRecord:
        """Store a fetch. Failed fetches store no object, only their record."""
        check_vendor(vendor)
        key = url_key(result.url)
        fetch_id = uuid.uuid4().hex
        object_key: Optional[str] = None
        stored_ok = result.outcome == Outcome.ok and result.body is not None

        if kind == Kind.image:
            if stored_ok:
                object_key = self._image_key(result)
                try:
                    self.backend.write(
                        object_key, result.body, result.content_type or ""
                    )
                except AlreadyExists:
                    pass  # same bytes already stored: images are content-addressed
            prefix = None
        else:
            prefix = f"{kind.value}s/{vendor}/{key}/{stamp(result.started_at)}"
            prefix += f".{result.fetcher}"
            if stored_ok:
                object_key = f"{prefix}.{_text_extension(result)}.gz"
                self.backend.write(
                    object_key, gzip.compress(result.body, mtime=0), "application/gzip"
                )

        record = FetchRecord(
            fetch_id=fetch_id,
            vendor=vendor,
            kind=kind,
            url=result.url,
            url_key=key,
            final_url=result.final_url,
            fetcher=result.fetcher,
            options=result.options,
            outcome=result.outcome,
            http_status=result.http_status,
            headers=result.headers,
            content_type=result.content_type,
            content_sha256=result.content_sha256 if stored_ok else None,
            bytes=len(result.body) if stored_ok else None,
            object_key=object_key,
            error=result.error,
            attempts=result.attempts,
            started_at=result.started_at,
            elapsed_ms=result.elapsed_ms,
            billed=result.billed,
        )
        if prefix and object_key:
            self.backend.write(
                f"{prefix}.json",
                record.model_dump_json(indent=2).encode(),
                "application/json",
            )
        return record

    def read_body(self, record: FetchRecord) -> bytes:
        if not record.object_key:
            raise ValueError(f"fetch {record.fetch_id} stored no object")
        data = self.backend.read(record.object_key)
        return gzip.decompress(data) if record.object_key.endswith(".gz") else data

    @staticmethod
    def _image_key(result: FetchResult) -> str:
        digest = result.content_sha256
        mime = (result.content_type or "").split(";")[0].strip().lower()
        ext = IMAGE_EXTENSIONS.get(mime, "bin")
        return f"images/sha256/{digest[:2]}/{digest}.{ext}"


def _text_extension(result: FetchResult) -> str:
    mime = (result.content_type or "").split(";")[0].strip().lower()
    if mime in TEXT_EXTENSIONS:
        return TEXT_EXTENSIONS[mime]
    body = (result.body or b"")[:200].lstrip()
    if body.startswith(b"\x1f\x8b"):
        return "bin"  # already compressed (a .xml.gz sitemap): kept as received
    if (
        body.startswith(b"<?xml")
        or body.startswith(b"<urlset")
        or body.startswith(b"<sitemapindex")
    ):
        return "xml"
    return "html" if body[:1] == b"<" else "bin"
