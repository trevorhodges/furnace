"""Fetcher pilot (ING-017): which fetcher gets complete Costco pages?

Fetches the test-data products' URLs through each fetcher into the local bronze
store (so the pages can seed the golden set), then checks what each page holds
and writes a report to pilot/.

    .venv/bin/python -m scripts.pilot --fetchers jina zyte playwright --limit 50

The page checks here are for evaluation only: parsing belongs to Foundry.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from collections import Counter

from furnace.bronze import BronzeStore, FilesystemBackend
from furnace.catalog import FileCatalog
from furnace.config import FURNACE_DIR, Settings
from furnace.fetch import run_fetch
from furnace.fetchers import make_fetcher
from furnace.records import FetchRecord, Outcome, utc_now

TESTDATA = FURNACE_DIR.parent / "testdata" / "products"

# Per-fetcher pilot settings: options, workers, polite pause per worker
PLANS = {
    "jina": ({}, 1, 3.5),  # keyless: about 20 requests a minute
    "zyte": ({"mode": "browser", "retries": 1}, 4, 0.0),
    "playwright": ({"headless": True}, 1, 3.0),
    "http": ({}, 1, 3.0),
}
GIVE_UP_AFTER = 5  # stop a fetcher whose first N fetches all fail


def testdata_urls(limit: int) -> list[str]:
    urls = []
    for path in sorted(TESTDATA.glob("*.json")):
        url = json.loads(path.read_text()).get("url")
        if url and "costco.com" in url:
            urls.append(url)
    return urls[:limit]


def page_checks(html: str) -> dict:
    """What a parser would need, and whether it is in the page."""
    product, crumbs = None, None
    for block in re.findall(
        r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", html, re.S
    ):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict) and item.get("@type") == "Product":
                product = item
            if isinstance(item, dict) and item.get("@type") == "BreadcrumbList":
                crumbs = item
    offers = (product or {}).get("offers") or {}
    if isinstance(offers, list):
        offers = offers[0] if offers else {}
    images = set(re.findall(r"https://gdx-assets\.costco\.com/[^\"'\s?]+", html))
    gallery = {i for i in images if re.search(r"__\d+\.\w+$", i)}
    return {
        "title": (re.findall(r"<title>([^<]*)", html) or [""])[0].strip(),
        "jsonld_product": product is not None,
        "jsonld_price": offers.get("price"),
        "jsonld_brand": ((product or {}).get("brand") or {}).get("name"),
        "jsonld_breadcrumbs": bool(crumbs),
        "next_data": "self.__next_f" in html,
        "gallery_images": len(gallery),
        "swatch_mentions": len(re.findall(r"swatch", html, re.I)),
        "spec_mentions": len(re.findall(r"Specifications", html)),
        "bot_page": bool(
            re.search(
                r"Access Denied|captcha|px-captcha|Pardon Our Interruption", html, re.I
            )
        ),
    }


def run_one(name, urls, settings, store, catalog) -> list[tuple[FetchRecord, dict]]:
    options, workers, delay = PLANS[name]
    out: list[tuple[FetchRecord, dict]] = []
    with make_fetcher(name, settings, options) as fetcher:
        for i in range(0, len(urls), max(workers, GIVE_UP_AFTER)):
            batch = urls[i : i + max(workers, GIVE_UP_AFTER)]
            for r in run_fetch(
                batch,
                vendor="costco",
                fetcher=fetcher,
                store=store,
                catalog=catalog,
                concurrency=workers,
                delay_s=delay,
            ):
                checks = (
                    page_checks(store.read_body(r).decode("utf-8", "replace"))
                    if r.object_key
                    else {}
                )
                out.append((r, checks))
                print(
                    f"  {name:10} {r.outcome.value:9} {r.http_status} "
                    f"{r.elapsed_ms / 1000:6.1f}s {checks.get('title', r.error or '')[:70]}",
                    flush=True,
                )
            if i == 0 and not any(_usable(r, c) for r, c in out):
                print(f"  {name}: first {len(out)} all failed, giving up", flush=True)
                break
    return out


def _usable(record: FetchRecord, checks: dict) -> bool:
    return record.outcome == Outcome.ok and checks.get("jsonld_product", False)


def report(results: dict[str, list[tuple[FetchRecord, dict]]]) -> str:
    lines = [f"# Fetcher pilot, Costco, {utc_now():%Y-%m-%d %H:%M} UTC", ""]
    lines += [
        "| Fetcher | Tried | OK | Usable page | Outcomes | Median time | "
        "Median size | Gallery imgs (median) | Price in JSON-LD | Bot pages |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name, rows in results.items():
        ok = [(r, c) for r, c in rows if r.outcome == Outcome.ok]
        usable = [(r, c) for r, c in rows if _usable(r, c)]
        outcomes = Counter(r.outcome.value for r, _ in rows)
        med = lambda xs: statistics.median(xs) if xs else 0  # noqa: E731
        lines.append(
            f"| {name} | {len(rows)} | {len(ok)} | {len(usable)} | "
            f"{', '.join(f'{k} {v}' for k, v in outcomes.items())} | "
            f"{med([r.elapsed_ms for r, _ in rows]) / 1000:.1f}s | "
            f"{med([r.bytes or 0 for r, _ in ok]) / 1e6:.2f} MB | "
            f"{med([c['gallery_images'] for _, c in usable])} | "
            f"{sum(c.get('jsonld_price') is not None for _, c in usable)}/{len(usable)} | "
            f"{sum(c.get('bot_page', False) for _, c in ok)} |"
        )
    # Do fetchers agree on the same page?
    by_url: dict[str, dict[str, dict]] = {}
    for name, rows in results.items():
        for r, c in rows:
            if _usable(r, c):
                by_url.setdefault(r.url, {})[name] = c
    shared = {u: v for u, v in by_url.items() if len(v) > 1}
    if shared:
        agree = sum(
            len({(c["jsonld_price"], c["jsonld_brand"]) for c in v.values()}) == 1
            for v in shared.values()
        )
        lines += [
            "",
            f"Pages more than one fetcher got: {len(shared)}; "
            f"same price and brand in all: {agree}.",
        ]
    errors = Counter(
        (name, (r.error or "")[:90])
        for name, rows in results.items()
        for r, _ in rows
        if r.outcome != Outcome.ok
    )
    if errors:
        lines += ["", "## Failures", ""]
        lines += [f"- {n}: {e or '(no message)'} x{k}" for (n, e), k in errors.items()]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--fetchers",
        nargs="+",
        default=["jina", "zyte", "playwright"],
        choices=list(PLANS),
    )
    parser.add_argument("--limit", type=int, default=50)
    args = parser.parse_args()

    settings = Settings.load()
    store = BronzeStore(FilesystemBackend(settings.local_dir))
    catalog = FileCatalog(settings.local_dir)
    urls = testdata_urls(args.limit)
    print(f"{len(urls)} URLs; bronze in {settings.local_dir}", flush=True)

    results = {}
    for name in args.fetchers:
        print(f"\n{name}", flush=True)
        results[name] = run_one(name, urls, settings, store, catalog)

    text = report(results)
    out_dir = FURNACE_DIR / "pilot"
    out_dir.mkdir(exist_ok=True)
    path = out_dir / f"report-{utc_now():%Y%m%dT%H%M}.md"
    path.write_text(text)
    print("\n" + text + f"\nReport: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
