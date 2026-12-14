"""Command line.

python -m furnace discover --vendor costco        sitemaps -> catalog
python -m furnace fetch --vendor costco --due     due product pages -> bronze
python -m furnace fetch --vendor costco URL ...   these URLs -> bronze
python -m furnace status --vendor costco          what the catalog holds
python -m furnace urls --vendor costco --in-scope one URL per line
python -m furnace images --vendor costco --urls-file F   image URLs -> bronze
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import Counter
from pathlib import Path

from furnace.bronze import BronzeStore, FilesystemBackend, S3Backend
from furnace.catalog import Catalog, CatalogBusy, FileCatalog, MongoCatalog
from furnace.config import Settings
from furnace.discovery.model import UrlStatus
from furnace.discovery.run import run_discover
from furnace.fetch import Pacer, run_plans
from furnace.fetchers import NAMES, make_fetcher
from furnace.keys import canonical_url
from furnace.records import utc_now
from furnace.selection import select_due
from furnace.vendors import VENDORS, get_vendor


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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="furnace")
    parser.add_argument(
        "--store", choices=["local", "s3"], help="overrides FURNACE_STORE"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def vendor_arg(p, required=True):
        p.add_argument("--vendor", required=required, choices=sorted(VENDORS))

    discover = sub.add_parser("discover", help="read sitemaps into the catalog")
    vendor_arg(discover)

    fetch = sub.add_parser("fetch", help="fetch product pages into bronze")
    vendor_arg(fetch)
    fetch.add_argument("urls", nargs="*")
    fetch.add_argument("--urls-file", type=Path, help="one URL per line")
    fetch.add_argument(
        "--due",
        action="store_true",
        help="fetch what the catalog says is due (new, retries)",
    )
    fetch.add_argument("--limit", type=int, help="with --due: at most this many")
    fetch.add_argument("--fetcher", choices=NAMES, help="default: the vendor's")
    fetch.add_argument(
        "-o",
        "--option",
        type=parse_option,
        action="append",
        default=None,
        help="fetcher option key=value",
    )
    fetch.add_argument("--concurrency", type=int)
    fetch.add_argument("--delay", type=float, help="seconds per worker")

    status = sub.add_parser("status", help="summarise the catalog")
    vendor_arg(status)

    urls = sub.add_parser("urls", help="print catalog URLs, one per line")
    vendor_arg(urls)
    urls.add_argument("--in-scope", action="store_true")
    urls.add_argument("--status", choices=[s.value for s in UrlStatus])
    urls.add_argument(
        "--fetched",
        choices=["ok", "never", "failed"],
        help="ok: we hold a good page; failed: tried, never got one",
    )
    images = sub.add_parser(
        "images",
        help="fetch image URLs (from Foundry's vendor records) into bronze",
    )
    vendor_arg(images)
    images.add_argument(
        "--urls-file", type=Path, help="one image URL per line ('-' for stdin)"
    )
    images.add_argument("--limit", type=int, help="at most this many")
    images.add_argument("--concurrency", type=int, default=2)
    images.add_argument("--delay", type=float, default=0.5, help="seconds per worker")
    images.add_argument(
        "--dry-run", action="store_true", help="say how many are due; fetch nothing"
    )
    images.add_argument(
        "--status", action="store_true", help="summarise the image index"
    )
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request
    settings = Settings.load()
    if args.store:
        settings.store = args.store
    vendor = get_vendor(args.vendor)
    if args.command == "images":  # never opens the page catalog
        return cmd_images(args, settings, vendor)
    store, catalog = open_stores(settings)
    try:
        if args.command in ("discover", "fetch"):
            catalog.reserve(vendor.name)  # before any request goes out
        return COMMANDS[args.command](args, settings, vendor, store, catalog)
    except CatalogBusy as e:
        print(f"furnace: {e}", file=sys.stderr)
        return 2
    finally:
        catalog.close()


def cmd_discover(args, settings, vendor, store, catalog) -> int:
    plan = vendor.discovery_fetch
    with make_fetcher(plan.fetcher, settings, plan.options) as fetcher:
        run = run_discover(vendor, fetcher, store, catalog)
    c = run.counts
    print(f"discover {vendor.name}: {'complete' if run.complete else 'INCOMPLETE'}")
    for s in run.sources:
        print(
            f"  {s.kind:7} {s.entries:6} {s.url}"
            + (f"  ({s.error})" if s.error else "")
        )
    print(
        f"  listed {c.listed}, products {c.products} "
        f"(in scope {c.in_scope}, out {c.out_of_scope}), not products {c.not_products}, "
        f"duplicates {c.duplicates}"
    )
    print(f"  new {c.new}, returned {c.returned}, now missing {c.missing}")
    for w in run.warnings:
        print(f"  warning: {w}")
    return 0 if run.complete else 1


def cmd_fetch(args, settings, vendor, store, catalog) -> int:
    urls = list(args.urls)
    if args.urls_file:
        urls += [
            u.strip() for u in args.urls_file.read_text().splitlines() if u.strip()
        ]
    if args.due:
        due = select_due(
            catalog.entries(vendor.name), vendor.retry, utc_now(), limit=args.limit
        )
        urls += [e.url for e in due]
        print(f"{len(due)} due", file=sys.stderr)
    if not urls:
        print("nothing to fetch", file=sys.stderr)
        return 0
    # Product URLs in their canonical form, so fetches land on the product's entry
    urls = [ref.url if (ref := vendor.product_ref(u)) else u for u in urls]
    plans = vendor.page_plans
    if args.fetcher or args.option is not None:
        # One fetcher, as asked: no fallbacks
        name = args.fetcher or plans[0].fetcher
        same = [p for p in plans if p.fetcher == name]
        base = same[0] if same else plans[0]
        plans = [
            base.model_copy(
                update={
                    "fetcher": name,
                    "options": dict(args.option)
                    if args.option is not None
                    else (base.options if same else {}),
                }
            )
        ]
    halted: list[str] = []
    records, left = run_plans(
        urls,
        plans,
        open_fetcher=lambda plan: make_fetcher(plan.fetcher, settings, plan.options),
        vendor=vendor.name,
        store=store,
        catalog=catalog,
        complete=vendor.page_complete,
        concurrency=args.concurrency,
        delay_s=args.delay,
        on_halt=halted.append,
    )
    final = {r.url: r for r in records}  # each URL's last attempt
    outcomes = Counter(r.outcome.value for r in final.values())
    unique = set(canonical_url(u) for u in urls)
    if len(final) < len(unique):
        outcomes["not tried (stopped)"] = len(unique) - len(final)
    by_fetcher = Counter(r.fetcher for r in final.values())
    print(
        f"fetched {len(final)} pages in {len(records)} attempts "
        f"({', '.join(f'{k} {v}' for k, v in by_fetcher.items())}): "
        + ", ".join(f"{k} {v}" for k, v in outcomes.items()),
        file=sys.stderr,
    )
    if left and halted:
        print(f"halted: {halted[0]}; {len(left)} pages stay due", file=sys.stderr)
        return 3
    return 0 if outcomes.get("ok", 0) == len(final) == len(unique) else 1


def cmd_status(args, settings, vendor, store, catalog) -> int:
    entries = catalog.entries(vendor.name)
    now = utc_now()
    scoped = [e for e in entries if e.in_scope]
    print(f"{vendor.display_name}: {len(entries)} product URLs")
    print("  status:   " + _counts(e.status.value for e in entries))
    print(
        "  scope:    "
        + _counts(
            {True: "in", False: "out", None: "unclassified"}[e.in_scope]
            for e in entries
        )
    )
    print(
        "  in scope: "
        + _counts(
            "have page"
            if e.last_ok_at
            else (
                "never fetched"
                if e.last_fetched_at is None
                else f"failing ({e.last_outcome.value})"
            )
            for e in scoped
        )
    )
    due = select_due(entries, vendor.retry, now)
    print(f"  due now:  {len(due)}")
    reasons = Counter(e.scope_reason for e in scoped)
    print(
        "  top scope reasons: "
        + ", ".join(f"{r} {n}" for r, n in reasons.most_common(8))
    )
    runs = list(catalog.runs(vendor.name))
    if runs:
        last = runs[-1]
        print(
            f"  last discovery: {last.started_at:%Y-%m-%d %H:%M} UTC, "
            f"{'complete' if last.complete else 'incomplete'}, "
            f"{last.counts.products} products, {last.counts.new} new, "
            f"{last.counts.missing} missing"
        )
    return 0


def cmd_urls(args, settings, vendor, store, catalog) -> int:
    for e in sorted(catalog.entries(vendor.name), key=lambda e: e.url):
        if args.in_scope and not e.in_scope:
            continue
        if args.status and e.status.value != args.status:
            continue
        state = (
            "ok" if e.last_ok_at else "never" if e.last_fetched_at is None else "failed"
        )
        wanted = {
            "ok": state == "ok",
            "never": state == "never",
            "failed": state == "failed",
            None: True,
        }
        if wanted[args.fetched]:
            print(e.url)
    return 0


def cmd_images(args, settings, vendor) -> int:
    from furnace.images import (
        ImageIndex,
        ImageIndexBusy,
        due,
        image_fetcher,
        run_images,
        summary,
    )

    if settings.store != "local":
        print("furnace: images run on the local store only for now", file=sys.stderr)
        return 2
    index = ImageIndex(settings.local_dir, vendor.name)
    if args.status:
        print(", ".join(f"{k} {v}" for k, v in summary(index).items()))
        return 0
    if not args.urls_file:
        print("furnace: images needs --urls-file (or --status)", file=sys.stderr)
        return 2
    text = (
        sys.stdin.read() if str(args.urls_file) == "-" else args.urls_file.read_text()
    )
    urls = [u.strip() for u in text.splitlines() if u.strip()]
    todo = due(urls, index)
    print(f"{len(urls)} image URLs, {len(todo)} due", file=sys.stderr)
    if args.limit is not None:
        todo = todo[: args.limit]
    if args.dry_run or not todo:
        return 0
    store = BronzeStore(FilesystemBackend(settings.local_dir))
    try:
        with image_fetcher() as fetcher:
            records = run_images(
                todo,
                vendor=vendor.name,
                fetcher=fetcher,
                store=store,
                index=index,
                pacer=Pacer(args.delay, jitter=0.3, stop_after_failures=10),
                concurrency=args.concurrency,
            )
    except ImageIndexBusy as e:
        print(f"furnace: {e}", file=sys.stderr)
        return 2
    finally:
        index.close()
    outcomes = Counter(r.outcome.value for r in records)
    if len(records) < len(todo):
        outcomes["not tried (stopped)"] = len(todo) - len(records)
    print(f"fetched {len(records)}: {_counts(outcomes.elements())}", file=sys.stderr)
    return 0 if outcomes.get("ok", 0) == len(records) else 1


def _counts(values) -> str:
    return ", ".join(f"{k} {v}" for k, v in Counter(values).most_common())


COMMANDS = {
    "discover": cmd_discover,
    "fetch": cmd_fetch,
    "status": cmd_status,
    "urls": cmd_urls,
}

if __name__ == "__main__":
    sys.exit(main())
