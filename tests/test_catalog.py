"""The local file catalog: per-vendor files, writer locks, migration."""

import json

import pytest

from furnace.catalog import CatalogBusy, FileCatalog, Listing
from furnace.discovery.model import DiscoveryRun, ProductRef, ScopeDecision
from furnace.records import FetchRecord, Kind, Outcome


def record(vendor, url, outcome=Outcome.ok, n=0):
    return FetchRecord(
        fetch_id=f"{vendor}-{n}",
        vendor=vendor,
        kind=Kind.page,
        url=url,
        url_key=f"{n:016d}",
        fetcher="fake",
        outcome=outcome,
        started_at="2026-12-12T00:00:00Z",
    )


def discover_one(catalog, vendor, key):
    ref = ProductRef(
        url=f"https://{vendor}.example/p/{key}", vendor_key=key, hint="sofa"
    )
    listing = Listing(
        ref, ScopeDecision(in_scope=True, reason="include:sofa"), ["sitemap"], None
    )
    catalog.apply_discovery(DiscoveryRun(vendor=vendor, complete=True), [listing], 0.2)


def test_two_vendors_write_at_once_without_losing_anything(tmp_path):
    a, b = FileCatalog(tmp_path), FileCatalog(tmp_path)
    for i in range(150):  # past SAVE_EVERY, so both save mid-way
        a.add_fetch(record("costco", f"https://c.example/p/{i}", n=i))
        discover_one(b, "westelm", str(i))
    a.close()
    b.close()
    fresh = FileCatalog(tmp_path)
    assert len(fresh.entries("costco")) == 150
    assert len(fresh.entries("westelm")) == 150
    assert {r.vendor for r in fresh.fetches()} == {"costco"}
    assert [r.vendor for r in fresh.runs()] == ["westelm"] * 150


def test_a_second_writer_for_the_same_vendor_is_refused(tmp_path):
    first = FileCatalog(tmp_path)
    first.add_fetch(record("costco", "https://c.example/p/1"))
    second = FileCatalog(tmp_path)
    assert len(second.entries("costco")) == 1  # reading is always fine
    with pytest.raises(CatalogBusy, match="costco's catalog is being written by pid"):
        second.add_fetch(record("costco", "https://c.example/p/2", n=2))
    second.add_fetch(record("westelm", "https://w.example/p/1"))  # other vendors free
    first.close()
    second.add_fetch(record("costco", "https://c.example/p/2", n=2))  # now free
    second.close()
    assert len(FileCatalog(tmp_path).entries("costco")) == 2


def test_a_writer_sees_what_the_previous_writer_saved(tmp_path):
    early = FileCatalog(tmp_path)
    early.entries("costco")  # loaded before the other process wrote
    other = FileCatalog(tmp_path)
    other.add_fetch(record("costco", "https://c.example/p/1"))
    other.close()
    early.add_fetch(record("costco", "https://c.example/p/2", n=2))  # reloads on lock
    early.close()
    assert len(FileCatalog(tmp_path).entries("costco")) == 2


def test_the_old_shared_files_are_split_by_vendor(tmp_path):
    shared = tmp_path / "_catalog"
    shared.mkdir()
    lines = [
        record("costco", "https://c.example/p/1", n=1),
        record("shop", "https://s.example/p/1", n=1),
        record("costco", "https://c.example/p/2", outcome=Outcome.blocked, n=2),
    ]
    (shared / "fetches.jsonl").write_text(
        "".join(r.model_dump_json() + "\n" for r in lines)
    )
    # urls.json had applied the first two lines only
    old = FileCatalog(tmp_path / "scratch")
    for r in lines[:2]:
        old.add_fetch(r)
    entries = [
        e.model_dump(mode="json") for v in ("costco", "shop") for e in old.entries(v)
    ]
    (shared / "urls.json").write_text(
        json.dumps({"fetch_lines": 2, "entries": entries})
    )
    (shared / "discoveries.jsonl").write_text(
        DiscoveryRun(vendor="shop").model_dump_json() + "\n"
    )

    catalog = FileCatalog(tmp_path)
    assert sorted(p.name for p in shared.iterdir() if p.is_dir()) == ["costco", "shop"]
    assert (shared / "urls.json.premigration").exists()
    assert not (shared / "fetches.jsonl").exists()
    costco = {e.url: e for e in catalog.entries("costco")}
    assert costco["https://c.example/p/1"].last_outcome == Outcome.ok
    assert costco["https://c.example/p/2"].last_outcome == Outcome.blocked  # replayed
    assert len(catalog.entries("shop")) == 1
    assert len(list(catalog.runs("shop"))) == 1


def test_reserve_claims_the_vendor_before_any_work(tmp_path):
    first = FileCatalog(tmp_path)
    first.reserve("costco")
    with pytest.raises(CatalogBusy):
        FileCatalog(tmp_path).reserve("costco")
    FileCatalog(tmp_path).reserve("westelm")
    first.close()
    FileCatalog(tmp_path).reserve("costco")
