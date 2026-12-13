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

## Rules

- Bronze is write-once: a re-fetch adds a snapshot, nothing is overwritten.
- Every fetch, failed ones included, gets a catalog record.
- Fetchers (`zyte`, `jina`, `http`, `playwright`) are interchangeable and return
  the same fetch record. Only usage-billed services, no monthly fees.
- API keys come from the environment or `furnace/.env` (gitignored): never
  commit or log them.
