# CLAUDE.md

Furnace is the scraper: the **Discover** and **Fetch** steps of the ingestion
pipeline. It finds product URLs on vendor sites and stores what it downloads,
unchanged and with full provenance, as **bronze**. It never parses a product
page: that is Foundry's Extract step.

Design, storage layout and catalog:
[docs/design/ingestion-pipeline.md](../docs/design/ingestion-pipeline.md) in the
root repo. Open work: the `ingestion` initiative in
[docs/backlog.toml](../docs/backlog.toml) (bronze phase).

Status: being built. The old all-in-one tool is `../furnace-legacy`. Port from
it deliberately (see the design's "Where legacy Furnace's code goes"); don't
copy its structure.

## Commands

```bash
make build                     # .venv (python3.11) + requirements; then .venv/bin/playwright install chromium
make test | lint | format      # tests need no network or services
.venv/bin/python -m furnace fetch --vendor costco --fetcher jina URL ...
    # -o key=value fetcher options (e.g. -o mode=http for zyte), --urls-file,
    # --concurrency, --delay, --store local|s3
make pilot ARGS="--fetchers jina zyte --limit 10"   # ING-017 report in pilot/
```

`FURNACE_STORE=local` (default) writes bronze to `furnace/bronze/` with a JSON
catalog in `bronze/_catalog/`; `s3` writes to the `bronze` bucket on Concierge's
MinIO and the catalog to MongoDB's `ingest` database. Settings: `furnace/config.py`.

## Layout

| Path | Purpose |
|------|---------|
| `furnace/records.py` | `FetchResult` (what a fetcher returns) and `FetchRecord` (what is stored) |
| `furnace/fetchers/` | `base.Fetcher` and the `zyte`, `jina`, `http`, `playwright` fetchers |
| `furnace/bronze.py` | The write-once store: filesystem and S3 backends, bronze layout |
| `furnace/catalog.py` | URL and fetch records: `FileCatalog` (local) and `MongoCatalog` (`ingest`) |
| `furnace/fetch.py`, `furnace/__main__.py` | The Fetch step and its CLI |
| `scripts/pilot.py` | Fetcher comparison over the test-data URLs |

## Rules

- Bronze is write-once: a re-fetch adds a snapshot, nothing is overwritten.
- Every fetch, failed ones included, gets a catalog record.
- Fetchers (`zyte`, `jina`, `http`, `playwright`) are interchangeable and return
  the same fetch record. Only usage-billed services, no monthly fees.
- API keys come from the environment or `furnace/.env` (gitignored): never
  commit or log them.
