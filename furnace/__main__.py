"""Command line: python -m furnace fetch --vendor costco --fetcher jina URL ..."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from furnace.bronze import BronzeStore, FilesystemBackend, S3Backend
from furnace.catalog import Catalog, FileCatalog, MongoCatalog
from furnace.config import Settings
from furnace.fetch import run_fetch
from furnace.fetchers import NAMES, make_fetcher
from furnace.records import Kind


def open_stores(settings: Settings) -> tuple[BronzeStore, Catalog]:
    if settings.store == "local":
        return (
            BronzeStore(FilesystemBackend(settings.local_dir)),
            FileCatalog(settings.local_dir),
        )
    if settings.store == "s3":
        backend = S3Backend.connect(
            settings.s3_endpoint_url,
            settings.s3_bucket,
            settings.s3_access_key,
            settings.s3_secret_key,
        )
        return BronzeStore(backend), MongoCatalog(
            settings.mongodb_uri, settings.mongodb_database
        )
    raise SystemExit(f"FURNACE_STORE must be local or s3, not {settings.store!r}")


def parse_option(text: str) -> tuple[str, object]:
    key, sep, value = text.partition("=")
    if not sep:
        raise argparse.ArgumentTypeError(f"options are key=value, got {text!r}")
    try:
        return key, json.loads(value)  # numbers, booleans, lists
    except ValueError:
        return key, value


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="furnace")
    sub = parser.add_subparsers(dest="command", required=True)
    fetch = sub.add_parser("fetch", help="fetch URLs into bronze")
    fetch.add_argument("urls", nargs="*")
    fetch.add_argument("--urls-file", type=Path, help="one URL per line")
    fetch.add_argument("--vendor", required=True)
    fetch.add_argument("--fetcher", choices=NAMES, required=True)
    fetch.add_argument("--kind", choices=[k.value for k in Kind], default="page")
    fetch.add_argument(
        "-o",
        "--option",
        type=parse_option,
        action="append",
        default=[],
        help="fetcher option key=value, e.g. -o mode=http",
    )
    fetch.add_argument("--concurrency", type=int, default=2)
    fetch.add_argument("--delay", type=float, default=1.0, help="seconds per worker")
    fetch.add_argument(
        "--store", choices=["local", "s3"], help="overrides FURNACE_STORE"
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request
    settings = Settings.load()
    if args.store:
        settings.store = args.store

    urls = list(args.urls)
    if args.urls_file:
        urls += [
            u.strip() for u in args.urls_file.read_text().splitlines() if u.strip()
        ]
    if not urls:
        parser.error("give URLs or --urls-file")

    store, catalog = open_stores(settings)
    try:
        with make_fetcher(args.fetcher, settings, dict(args.option)) as fetcher:
            records = run_fetch(
                urls,
                vendor=args.vendor,
                fetcher=fetcher,
                store=store,
                catalog=catalog,
                kind=Kind(args.kind),
                concurrency=args.concurrency,
                delay_s=args.delay,
            )
    finally:
        catalog.close()
    ok = sum(r.outcome.value == "ok" for r in records)
    print(f"{ok}/{len(records)} fetched ok", file=sys.stderr)
    return 0 if ok == len(records) else 1


if __name__ == "__main__":
    sys.exit(main())
