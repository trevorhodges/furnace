"""Settings from the environment, with furnace/.env filling in what's unset."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from pydantic import BaseModel

FURNACE_DIR = Path(__file__).resolve().parent.parent


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip().removeprefix("export ").strip()] = value.strip().strip("\"'")
    return values


class Settings(BaseModel):
    zyte_api_key: Optional[str] = None
    jina_api_key: Optional[str] = None

    # Where bronze goes: "local" (a directory) or "s3" (MinIO locally, S3 in AWS)
    store: str = "local"
    local_dir: Path = FURNACE_DIR / "bronze"
    s3_endpoint_url: Optional[str] = "http://localhost:9002"  # Concierge's MinIO
    s3_bucket: str = "bronze"
    s3_access_key: str = "minioadmin"
    s3_secret_key: str = "minioadmin"

    # The catalog: MongoDB's `ingest` database with store="s3", JSON files beside
    # the local store otherwise
    mongodb_uri: str = "mongodb://localhost:27017"
    mongodb_database: str = "ingest"

    # The chrome fetcher's own Chrome profile (cookies kept between runs). Not
    # your everyday profile: Chrome won't automate that one, and locks it.
    chrome_profile: Path = Path.home() / ".furnace" / "chrome-profile"

    def __repr__(self) -> str:  # never print keys
        return f"Settings(store={self.store!r}, local_dir={str(self.local_dir)!r})"

    __str__ = __repr__

    @classmethod
    def load(cls, env_file: Optional[Path] = None) -> "Settings":
        merged = {
            **read_env_file(env_file or FURNACE_DIR / ".env"),
            **os.environ,
        }
        names = {
            "zyte_api_key": "ZYTE_API_KEY",
            "jina_api_key": "JINA_API_KEY",
            "store": "FURNACE_STORE",
            "local_dir": "FURNACE_LOCAL_DIR",
            "s3_endpoint_url": "FURNACE_S3_ENDPOINT_URL",
            "s3_bucket": "FURNACE_S3_BUCKET",
            "s3_access_key": "FURNACE_S3_ACCESS_KEY",
            "s3_secret_key": "FURNACE_S3_SECRET_KEY",
            "mongodb_uri": "FURNACE_MONGODB_URI",
            "mongodb_database": "FURNACE_MONGODB_DATABASE",
            "chrome_profile": "FURNACE_CHROME_PROFILE",
        }
        return cls(**{f: merged[e] for f, e in names.items() if merged.get(e)})
