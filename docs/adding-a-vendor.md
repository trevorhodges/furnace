# Adding a vendor to Furnace

An agent's guide to taking a new furniture site from a URL to a running fetch.
Give an agent this file and a site, and it should be able to work through the
whole job: probe the site, write the vendor adapter, run Discover, and start
the slow fetch into bronze.

Read first: [../CLAUDE.md](../CLAUDE.md) (Furnace's commands, layout and rules)
and the Discover and Fetch sections of
[docs/design/ingestion-pipeline.md](../../docs/design/ingestion-pipeline.md) in
the root repo. Costco is the worked example throughout:
`furnace/vendors/costco.py`, `tests/test_costco.py`.

## What you are building

Furnace does two steps of the ingestion pipeline:

- **Discover** reads the vendor's sitemaps and records every product URL in
  the **catalog**: first and last seen, in or out of scope, and why.
- **Fetch** downloads the product pages the catalog says are due, and stores
  them unchanged in **bronze** with a record of every attempt, failures
  included.

Furnace never parses a product page. Prices, names, images and whether a
product is really furniture are worked out later, in Foundry's Extract step.
Non-furniture getting into bronze is fine. Don't review fetched pages for scope
or tune scope words from them unless the user asks.

All the vendor-specific code is **one module**, `furnace/vendors/<vendor>.py`,
a subclass of `Vendor`. Generic code (`furnace/discovery/`, `catalog.py`,
`fetch.py`, `fetchers/`) knows nothing about any vendor. If the vendor seems to
need a change in generic code, make it generic (useful to every vendor), test
it, and say so in your report. Never special-case a vendor outside its module.

## Ground rules

- **Be gentle.** One request at a time to a vendor, with pauses, always. Never
  raise concurrency above 1 for a vendor's pages without the user's say-so.
  Being blocked costs far more time than going slowly.
- **Respect robots.txt.** If it disallows product pages for all user agents
  (`User-agent: *` with `Disallow:` covering them), stop and ask the user.
- **No private APIs.** Don't call a site's internal search or catalog APIs.
  Use sitemaps or the HTML a visitor gets.
- **No accounts, logins or CAPTCHA-solving services.** Don't use the user's
  credentials or sign in on a site. Real Chrome passing a bot check the way a
  visitor's browser does is fine. Paying a service to solve CAPTCHAs is not.
- **Usage-billed services only, no monthly fees.** Don't sign up for anything
  new: ask the user. Zyte bills per request, so keep probes small (under 100
  requests) and ask before running a vendor's main fetch through it.
- **Keys** live in `furnace/.env` (gitignored): `ZYTE_API_KEY`,
  `JINA_API_KEY` (optional). Never print, log or commit them.
- **Shared checkout.** Other sessions may commit in this repo. Stage explicit
  paths only, and only when you commit.

## The fetchers

All fetchers return the same `FetchResult`, so a vendor switches between them
by changing one line in its `FetchPlan`. Try them roughly in this order,
cheapest and simplest first:

| Fetcher | What it is | Cost | Options (`-o key=value`) | Good for |
|---------|-----------|------|--------------------------|----------|
| `http` | plain HTTP GET (httpx), browser User-Agent, follows redirects | free | `user_agent` | robots.txt and sitemaps; sites without bot protection |
| `jina` | [Jina Reader](https://jina.ai/reader): a remote browser returns the rendered HTML | free without a key (about 20 requests a minute); `JINA_API_KEY` raises the limit | `engine`, `timeout`, `wait_for_selector`, `proxy` (country code), `retries` | client-rendered pages; sites that block home connections but not Jina |
| `zyte` | [Zyte API](https://www.zyte.com/zyte-api/): a ban-avoiding proxy over rotating IPs, optional browser rendering in Zyte's cloud | billed per successful request, by a difficulty tier Zyte sets per site (browser ~$1-16 per 1,000) | `mode` (`http` or `browser`), `geolocation` (country code), `actions`, `retries` | **the default for blocked sites**: headless, runs many at once, fast (West Elm, Pottery Barn). Weak on Costco's Kasada |
| `playwright` | headless Chromium on this machine | free | `headless`, `wait_for_selector`, `timeout_ms`, `settle_ms` | debugging; easy client-rendered sites |
| `chrome` | real Chrome, visible window, Furnace's own persistent profile (`~/.furnace/chrome-profile`), automation not announced, one tab | free | as `playwright`, plus `challenge_wait_ms`, `ready_selector`, `profile` | sites with strong bot checks (Costco's Kasada, West Elm) |

Notes:

- **Prefer `zyte` over `chrome` when it passes the probe.** The user wants
  fetching that runs headless (on a server, not only this laptop) and at
  volume. Zyte in browser mode does both: West Elm and Pottery Barn at 8 at a
  time, about 700 pages an hour, against ~20 an hour for `chrome`. Use
  `mode=browser` when the product data is added by JavaScript: Zyte's `http`
  mode returned West Elm pages with breadcrumbs but no Product JSON-LD.
- `chrome` needs a desktop session. It opens a window on the user's screen and
  runs only while the Mac is awake. It is the most reliable fetcher, and the
  slowest to run unattended. When the first response is a 403 or 429, it waits
  up to `challenge_wait_ms` for the page to pass the check and load the real
  page, which it recognises by `ready_selector` (default: a JSON-LD
  `<script>`).
- Chrome runs one process per profile, so give each `chrome` vendor after the
  first its own: `options={"profile": "<vendor>"}` in `page_fetch` uses
  `~/.furnace/chrome-profile-<vendor>`. Probe with the same `-o profile=<vendor>`
  so the profile's cookies carry over to the main fetch. Costco uses the
  default profile.
- Tavily (the user has an account) is a search API, not a fetcher. It isn't
  used for scraping.
- Results can differ by fetcher. Price and stock can depend on the location a
  request appears to come from (Zyte saw different Costco prices from Jina).
  Note it if you see it; don't try to correct it.

## How Furnace decides a fetch was blocked

`outcome_for_status` in `furnace/fetchers/base.py` maps the HTTP status:

| Status | Outcome |
|--------|---------|
| 2xx with a body | `ok` |
| 401, 403, 429, 503 | `blocked` |
| 404, 410 | `not_found` |
| no response, other statuses, an empty body | `error` |

**A 200 is not proof you got the page.** Bot checks often answer 200 with a
challenge page, and a browser can return a half-rendered page. Give the vendor a
`page_complete(body)` check (below); a 200 that fails it is recorded as
`blocked` ("incomplete page"), stores no object, and is retried. Still open the
stored pages while probing. Signs of a challenge or block page:

| Protection | What its block looks like |
|------------|---------------------------|
| Kasada (Costco) | 429; the HTML is a tiny page with `KPSDK` script |
| Akamai | 403 "Access Denied" with a reference number |
| Cloudflare | 403 or 503 "Just a moment...", `cf-chl` in the HTML |
| DataDome | 403; `captcha-delivery.com` in the HTML |
| PerimeterX / HUMAN | 403 "Press & Hold"; `px-captcha` |
| Any | a much smaller page than a real product page; no product name or price |

## The job, step by step

### 1. Look at the site (no code yet)

Fetch a handful of documents by hand, gently (a few seconds apart):

```bash
curl -s https://<site>/robots.txt | head -50
```

Work out and write down:

- **Sitemaps.** Which ones robots.txt names, and which of their children list
  product pages, as opposed to categories, stores, articles or other locales.
  Note the URL pattern of the product sitemaps. That becomes `follow`.
- **Product URLs.** Their form, and the vendor's product id inside them
  (item number, SKU). Check whether old forms redirect to new ones, and which
  hosts and locales appear.
- **A product page.** Does the HTML a plain request gets contain the product
  (JSON-LD `Product`, `BreadcrumbList`, the price), or is it built in the
  browser?
- **Furniture coverage.** Roughly how many products the sitemaps list, and how
  many look like furniture.

If the site has **no sitemap listing products**, stop and tell the user.
Discover only reads sitemaps today; listing-page discovery is designed (see
the design doc) but not built. File a backlog item for it rather than
improvising.

### 2. Write the adapter

Create `furnace/vendors/<vendor>.py`. `name` is lowercase letters and digits;
it becomes the catalog and bronze prefix. Model it on Costco:

```python
"""<Vendor> (<host>).

Checked <date>: what you found in step 1. Which sitemaps list products, the
product URL forms and the vendor key, how pages render, which fetcher works
and what blocked the others.
"""


class Acme(Vendor):
    name = "acme"
    display_name = "Acme Furniture"
    sources = [
        SitemapSource(
            start="https://www.acme.com/robots.txt",
            follow=r"/sitemap-products-\d+\.xml(\.gz)?$",
        )
    ]
    discovery_fetch = FetchPlan(fetcher="http", delay_s=5.0, jitter=0.3)
    page_fetch = FetchPlan(  # set from step 4's probe results
        fetcher="http",
        concurrency=1,
        delay_s=60.0,
        jitter=0.5,
        max_delay_s=300.0,
        stop_after_failures=5,
    )
    page_fallbacks = ()  # plans to carry on with if page_fetch gives up
    retry = RetryPolicy(retry_after=timedelta(hours=6), max_failures=5)
    scope_rules = FURNITURE.extend(exclude=[...])  # only if needed

    def page_complete(self, body: bytes) -> bool:
        # a marker every real product page has and a block page lacks
        return has_product_json_ld(body)

    def product_ref(self, url: str) -> Optional[ProductRef]:
        """The product a URL points to, or None if it isn't a product page."""
```

`page_complete` names a marker, never parses: `has_product_json_ld` (a JSON-LD
block of `@type` Product or ProductGroup) fits most retailers. Check it holds
for the stored good pages before relying on it (Costco: 1,194 of 1,194; West
Elm and Pottery Barn: all but 3 of 676, which are unavailable products, and
get retried and left failing).

`product_ref` is the heart of the adapter:

- Return `None` for anything that isn't a product page on the vendor's own
  host(s): categories, stores, other countries' sites, other schemes.
- `url` is the **canonical** form, the one URL you'd want to fetch. Rebuild it
  from its parts: one host, one scheme, a normalised slug, no tracking
  parameters, no trailing slash.
- `vendor_key` is the vendor's own product id, stable when the URL changes. It
  makes the catalog id `<vendor>:<vendor_key>`, and it is how a fetch under an
  old URL merges into the right product. It is required. If the URL truly has
  no id, use its most stable part (usually the slug) and say so in your
  report: a renamed product will then look like a new one.
- `hint` is the words that describe the product, usually the URL slug, with
  hyphens. The scope rules read it.

Register the class in `furnace/vendors/__init__.py` (`VENDORS`).

**Scope:** the default `FURNITURE` rules (`furnace/discovery/scope.py`) match
whole words in the hint against the vocabulary's furniture types, indoor and
outdoor. Exclusions win, unless a longer inclusion covers them ("sink vanity"
is in, "sink" out). Add vendor-specific words with
`FURNITURE.extend(include=[...], exclude=[...])` only for things particular to
the vendor (a brand that shares a name with furniture, gift cards). Words that
help every vendor go in `FURNITURE` itself, with a test. If the slugs carry no
product words at all (numeric ids only), override `scope()` to return in-scope
for everything and say so: Extract will filter.

### 3. Test the adapter

Write `tests/test_<vendor>.py`, modelled on `tests/test_costco.py`. Tests use
no network:

- `product_ref` on each real URL form you saw (new, old, encoded characters,
  trailing slash, http, the bare host): the canonical URL and key you expect.
- `product_ref` returning `None` for category, store, search and other-country
  URLs and for other hosts.
- A few slugs through `scope()`: furniture in, the vendor's lookalikes out.

```bash
make test && make lint
```

### 4. Probe the fetchers

Pick about 10 product URLs from the sitemap: furniture, recently added and
older, from different categories. Put them in a file and fetch them through
each fetcher in turn, starting with the cheapest:

```bash
.venv/bin/python -m furnace fetch --vendor acme --fetcher http  --urls-file /tmp/acme-10.txt --delay 20
.venv/bin/python -m furnace fetch --vendor acme --fetcher jina  --urls-file /tmp/acme-10.txt --delay 20
.venv/bin/python -m furnace fetch --vendor acme --fetcher zyte  --urls-file /tmp/acme-10.txt -o mode=browser --delay 2
# chrome only if zyte fails: it needs this Mac's screen and runs ~20 an hour
.venv/bin/python -m furnace fetch --vendor acme --fetcher chrome --urls-file /tmp/acme-10.txt --delay 45
```

Each command prints one line per URL (`ok 200 jina <url>`) and a total. Then
check that the `ok` pages are real product pages, with a throwaway script in
your scratch directory (not committed: Furnace doesn't parse pages):

```python
import gzip, json

rows = [json.loads(l) for l in open("bronze/_catalog/acme/fetches.jsonl")]
for r in rows[-40:]:
    if r["kind"] != "page" or not r["object_key"]:
        continue
    html = gzip.decompress(open("bronze/" + r["object_key"], "rb").read())
    print(
        r["fetcher"],
        r["outcome"],
        r["http_status"],
        f"{len(html) // 1000} KB",
        "jsonld" if b"application/ld+json" in html else "-",
        "crumbs" if b"BreadcrumbList" in html else "-",
        r["url"][-50:],
    )
```

A good page is large (real product pages run to hundreds of KB), has JSON-LD
or the price in its HTML, and is the same size class as its neighbours.

Choose the **cheapest headless fetcher that gets complete pages for at least
9 of 10** (http, jina, then zyte; `chrome` goes in `page_fallbacks`),
and set it in `page_fetch`. Then tune its options:

- Client-rendered pages through jina or playwright need `wait_for_selector`.
- `chrome` needs `ready_selector` if the vendor's product pages have no
  JSON-LD.
- Use `zyte` `geolocation` for a country-specific site.

### 5. When the site blocks you

Work down this list, in order. Stop at the first thing that works:

1. **Slow down.** Wait an hour, then retry at a longer delay. Many blocks are
   rate limits on a burst of probes, and they lift on their own. Costco blocked
   48 of 100 pages fetched 3.5 seconds apart.
2. **Another fetcher.** Each comes from a different place and looks different:
   http from this machine, jina and zyte from their own networks, chrome as a
   real browser. Something that blocks one often passes another.
3. **Fetcher options.** `jina` `proxy=us`, `zyte` `mode=browser` and
   `geolocation`, `chrome` with a longer `challenge_wait_ms`.
4. **Real Chrome with an established profile.** The `chrome` fetcher's profile
   keeps cookies between runs, and an established profile is trusted more than
   a fresh one. The user can copy their own Chrome profile into
   `~/.furnace/chrome-profile/Default` (with Chrome closed) if a site demands
   history. You can't read their profile, so ask them.
5. **Stop and report.** If nothing gets 9 of 10, don't escalate further. Write
   up what each fetcher got (status, size, what the block page said) in the
   vendor module's docstring and a backlog item, and ask the user.

Don't keep hammering a site that is blocking you. Each probe that gets blocked
can deepen a rate limit.

### 6. Set the pace

Pace product pages by the site's size and how touchy it was during probing:

| Site | `delay_s` (jitter 0.5) | About |
|------|------------------------|-------|
| big retailer with bot protection (Costco) | 90 | 40 pages an hour |
| big retailer, no trouble in probing | 45-60 | 60-80 an hour |
| small independent shop | 120 or more | 30 or fewer an hour |

For `chrome` and `http` from this machine: always `concurrency=1`,
`stop_after_failures=5`, `max_delay_s=300`, and `give_up_above=0.5`,
`give_up_window=8` (a site that blocks every other page never makes five
failures in a row). Each failure in a row doubles the pause, and five in a row
stop the run. The pages it didn't reach stay due.

For `zyte`, which spreads requests over its own IPs, copy West Elm's plan:
`concurrency=8`, `delay_s=1`, `attempts=3` (a failed page is retried after a
3-15 s backoff; bans aren't billed), `give_up_above=0.25`,
`give_up_window=20`. Put the `chrome` plan in `page_fallbacks`: when more than
a quarter of 20 pages fail all three tries, the run moves the pages left (and
the ones Zyte failed) to Chrome, at Chrome's pace.

Pages that failed every attempt wait `retry_after` (6 hours),
doubling, and are given up after `max_failures`.

### 7. Discover

```bash
make discover VENDOR=acme
make status VENDOR=acme
```

Discover prints the documents it read, how many products it found, and how
many are in scope. Check:

- **It says `complete`.** If it doesn't, a sitemap failed or wasn't parseable:
  fix the `follow` pattern or the discovery fetcher. An incomplete run never
  marks products missing.
- **`not products` and `duplicates` make sense.** A large `not products` count
  means `product_ref` is rejecting real products, or `follow` reads the wrong
  sitemaps.
- **The in-scope count is plausible.** Look at a sample of in-scope and
  out-of-scope hints:
  `.venv/bin/python -m furnace urls --vendor acme --in-scope | sort -R | head -30`.
  Fix glaring misses: a furniture word the slugs use that the rules lack.
  Otherwise leave precision to Extract.

Run Discover twice. The second run should report 0 new and 0 missing.

### 8. Run the fetch

Run it in the background, logging to `bronze/_logs/`, with the Mac kept awake
for as long as it runs:

```bash
.venv/bin/python -m furnace fetch --vendor acme --due --limit 50 \
  > bronze/_logs/fetch-acme-$(date +%Y%m%d).log 2>&1 &
caffeinate -i -w $!
```

Start with `--limit 50` and check the results (step 4's script, over the new
pages) before running without a limit. Then watch quietly. Don't post progress
every few minutes. Check for:

- `blocked` or `error` lines in the log, and the line `stopping: N failures in
  a row`;
- the process ending (`pgrep -f "[p]ython -m furnace fetch"`);
- recent `ok` pages losing their product content, a sign a challenge page is
  being saved as `ok`.

`make status VENDOR=acme` shows progress at any time. To resume after a stop,
a reboot or a block, run `make fetch-due VENDOR=acme` (optionally `LIMIT=n`).
The catalog knows what is done.

### 9. Wrap up

- Update the vendor module's docstring with what you learned: sitemaps, URL
  forms, which fetcher works and what blocked the others, the pace.
- If you changed generic code, update [../CLAUDE.md](../CLAUDE.md) and the
  design doc where they describe it.
- Backlog ([docs/backlog.toml](../../docs/backlog.toml) in the root repo, see
  the root CLAUDE.md): one `ingestion` item per vendor (next free `ING-` id,
  phase `bronze`), set to `doing` when you start and `done` when the first
  full fetch is under way. Anything you found and didn't fix becomes its own
  item. Run `make backlog-check`.
- Commit in the furnace repo (explicit paths), then update the `furnace` pin
  in the root repo. Push only when the user asks.
- Report to the user: product and in-scope counts, the fetcher and why, the
  probe results per fetcher, the pace and expected duration, and anything
  odd.

## Where things go

`FURNACE_STORE=local` (the default) writes everything under `furnace/bronze/`
(gitignored):

```
furnace/bronze/
  pages/<vendor>/<url_key>/<stamp>.<fetcher>.html.gz   product page, as received
  pages/<vendor>/<url_key>/<stamp>.<fetcher>.json      its fetch record
  sitemaps/<vendor>/<url_key>/<stamp>.<fetcher>.xml.gz robots.txt and sitemaps
  _catalog/<vendor>/urls.json          one entry per product URL (scope, first/last seen, last fetch)
  _catalog/<vendor>/fetches.jsonl      every fetch attempt, one JSON line each
  _catalog/<vendor>/discoveries.jsonl  every Discover run and its counts
  _catalog/<vendor>/.lock              held by the command writing this vendor
  _logs/                      fetch logs (by convention)
```

Bronze is write-once: a re-fetch adds a new snapshot beside the old one.
Pages run to about 400 KB each compressed for big retailers, so 2,000 pages is
under 1 GB. `FURNACE_STORE=s3` writes the same layout to the `bronze` bucket on
Concierge's MinIO, with the catalog in MongoDB's `ingest` database. Use it only
if the user asks.

## Known gaps

- Discover reads sitemaps only. A site without product sitemaps needs
  listing-page discovery, which isn't built.
- One writing command at a time **per vendor**. Commands for different
  vendors run side by side (each vendor has its own catalog files). A second
  `fetch` or `discover` for a vendor that is already being written stops at
  once with "<vendor>'s catalog is being written by pid N", before any
  request. `status` and `urls` are always safe.
