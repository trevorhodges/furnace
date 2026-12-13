# CLAUDE.md

Furnace is the scraper: the **Discover** and **Fetch** steps of the ingestion
pipeline. It finds product URLs on vendor sites and stores what it downloads,
unchanged and with full provenance, as **bronze**. It never parses a product
page: that is Foundry's Extract step.

Design, storage layout and catalog:
[docs/design/ingestion-pipeline.md](../docs/design/ingestion-pipeline.md) in the
root repo. Open work: the `ingestion` initiative in
[docs/backlog.toml](../docs/backlog.toml) (bronze phase).

Status: Discover and Fetch work for Costco. The old all-in-one tool is `../furnace-legacy`. Port from
it deliberately (see the design's "Where legacy Furnace's code goes"); don't
copy its structure.

## Commands

```bash
make build                     # .venv (python3.11) + requirements; then .venv/bin/playwright install chromium
make test | lint | format      # tests need no network or services
make discover VENDOR=costco    # sitemaps -> catalog (python -m furnace discover)
make fetch-due VENDOR=costco LIMIT=50   # due product pages -> bronze
make status VENDOR=costco      # what the catalog holds
.venv/bin/python -m furnace urls --vendor costco --in-scope --fetched ok   # URL list
.venv/bin/python -m furnace fetch --vendor costco URL ...   # specific pages
make pilot ARGS="--fetchers jina zyte --limit 10"   # fetcher comparison (ING-017)
```

Costco pages come through `--fetcher chrome` (its default): real Chrome in a
visible window, with Furnace's own profile in `~/.furnace/chrome-profile`
(`FURNACE_CHROME_PROFILE`), which keeps its cookies between runs. Costco's
bot check (Kasada) answers Jina and plain requests with a 429 challenge page.
West Elm pages come through `chrome` too, with its own profile
(`-o profile=westelm`, `~/.furnace/chrome-profile-westelm`), so the two can run
at once: Chrome allows one process per profile. Plain requests and Jina get a 403.
Pottery Barn likewise: `chrome` with `-o profile=potterybarn`; plain requests get a 403.

`--store local` (the default, `FURNACE_STORE`) writes bronze to `furnace/bronze/`
with the catalog in `bronze/_catalog/<vendor>/` (commands for different vendors
can run at once; a second writer for the same vendor is refused); `--store s3` writes to the `bronze`
bucket on Concierge's MinIO and the catalog to MongoDB's `ingest` database.
Settings: `furnace/config.py`.

## Layout

Generic code knows nothing about any vendor; each vendor is one module.

| Path | Purpose |
|------|---------|
| `furnace/discovery/model.py` | `ProductRef`, `ScopeDecision`, `SitemapSource`, `FetchPlan`, `RetryPolicy`, `UrlEntry` (a catalog URL), `DiscoveryRun` |
| `furnace/discovery/sitemaps.py` | robots.txt and sitemap parsing (gzip, indexes; hostile XML refused) |
| `furnace/discovery/scope.py` | `KeywordScope` (whole-word include/exclude) and `FURNITURE`, the default scope |
| `furnace/discovery/run.py` | The Discover step |
| `furnace/selection.py` | Which URLs are due: never fetched, retries with doubling waits, refreshes |
| `furnace/vendors/base.py` | `Vendor`: sources, `product_ref()` (canonical URL and vendor key), `scope()`, fetch plans |
| `furnace/vendors/costco.py` | Costco's adapter |
| `furnace/records.py` | `FetchResult` (what a fetcher returns) and `FetchRecord` (what is stored) |
| `furnace/fetchers/` | `base.Fetcher` and the `zyte`, `jina`, `http`, `playwright` and `chrome` (real Chrome, persistent profile) fetchers |
| `furnace/bronze.py` | The write-once store: filesystem and S3 backends, bronze layout |
| `furnace/catalog.py` | URLs, fetches and discovery runs: `FileCatalog` (local) and `MongoCatalog` (`ingest`) |
| `furnace/fetch.py`, `furnace/__main__.py` | The Fetch step and the CLI |
| `scripts/pilot.py` | Fetcher comparison over the test-data URLs |

## Adding a vendor

Follow [docs/adding-a-vendor.md](docs/adding-a-vendor.md): probing a site,
choosing a fetcher, handling blocks, writing and testing the adapter, pacing,
Discover, and running the fetch.

## Rules

- Bronze is write-once: a re-fetch adds a snapshot, nothing is overwritten.
- Every fetch, failed ones included, gets a catalog record.
- Fetchers (`zyte`, `jina`, `http`, `playwright`) are interchangeable and return
  the same fetch record. Only usage-billed services, no monthly fees.
- API keys come from the environment or `furnace/.env` (gitignored): never
  commit or log them.
