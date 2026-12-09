"""Tests for SQLite ListingStorage: deduplication, price history, filtering, stats, and exports."""

from __future__ import annotations

import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from land_scraper.models import ListingStatus, Location, PropertyListing
from land_scraper.storage import ListingFilter, ListingStorage


def _make_listing(
    *,
    source: str = "example_land",
    external_id: str | None = "EX-1",
    url: str = "https://exampleland.test/listings/1",
    title: str = "10 Acre Pine Tract",
    price: float | None = 200_000.0,
    acreage: float | None = 10.0,
    city: str = "Austin",
    county: str = "Travis County",
    state: str = "TX",
    property_type: str = "Ranch Land",
    status: ListingStatus = ListingStatus.ACTIVE,
    scraped_at: datetime | None = None,
) -> PropertyListing:
    return PropertyListing(
        source=source,
        external_id=external_id,
        url=url,
        title=title,
        price=price,
        acreage=acreage,
        property_type=property_type,
        status=status,
        location=Location(city=city, county=county, state=state),
        scraped_at=scraped_at or datetime.now(timezone.utc),
    )


def test_upsert_dedup_and_price_history(tmp_path: Path) -> None:
    db_file = tmp_path / "test.db"
    t0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(days=1)
    t2 = t0 + timedelta(days=2)

    with ListingStorage(db_file) as storage:
        # Initial insert
        l1 = _make_listing(external_id="EX-101", price=385_000.0, scraped_at=t0)
        action, changed = storage.upsert(l1)
        assert action == "inserted"
        assert changed is False
        assert len(storage.get_price_history(l1.dedup_key)) == 1

        # Re-upsert same price -> updated, no new price history row
        l1_same = _make_listing(external_id="EX-101", price=385_000.0, scraped_at=t1)
        action, changed = storage.upsert(l1_same)
        assert action == "updated"
        assert changed is False
        assert len(storage.get_price_history(l1.dedup_key)) == 1

        # Re-upsert with price reduction -> records new price point
        l1_drop = _make_listing(external_id="EX-101", price=350_000.0, scraped_at=t2)
        action, changed = storage.upsert(l1_drop)
        assert action == "updated"
        assert changed is True
        history = storage.get_price_history(l1.dedup_key)
        assert [p.price for p in history] == [385_000.0, 350_000.0]

        # Dedup by canonical URL when external_id is absent
        u1 = _make_listing(
            external_id=None,
            url="https://site.test/lot/9?utm_source=email#gallery",
            price=95_000.0,
        )
        u2 = _make_listing(
            external_id=None,
            url="https://site.test/lot/9?fbclid=xyz",
            price=90_000.0,
        )
        assert u1.dedup_key == "url:https://site.test/lot/9"
        assert storage.upsert(u1) == ("inserted", False)
        assert storage.upsert(u2) == ("updated", True)
        assert len(storage.query()) == 2


def test_filters_sorting_and_stats(tmp_path: Path) -> None:
    db_file = tmp_path / "filter.db"
    with ListingStorage(db_file) as storage:
        storage.upsert_many(
            [
                _make_listing(
                    source="example_land",
                    external_id="1",
                    title="Austin Hill Country Ranch",
                    price=385_000.0,
                    acreage=12.5,
                    city="Austin",
                    county="Travis County",
                    state="TX",
                    property_type="Ranch Land",
                    status=ListingStatus.ACTIVE,
                ),
                _make_listing(
                    source="example_land",
                    external_id="2",
                    title="Bozeman Mountain Timber",
                    price=1_250_000.0,
                    acreage=40.0,
                    city="Bozeman",
                    county="Gallatin County",
                    state="MT",
                    property_type="Timberland",
                    status=ListingStatus.PENDING,
                ),
                _make_listing(
                    source="jsonld",
                    external_id="3",
                    title="Bend Creekside Orchard",
                    price=450_000.0,
                    acreage=6.0,
                    city="Bend",
                    county="Deschutes County",
                    state="OR",
                    property_type="Agricultural",
                    status=ListingStatus.ACTIVE,
                ),
            ]
        )

        # State filter accepts full name or code
        tx_rows = storage.query(ListingFilter(state="Texas"))
        assert len(tx_rows) == 1
        assert tx_rows[0].external_id == "1"

        # Composable numeric & status filters
        filtered = storage.query(
            ListingFilter(min_price=300_000, max_price=500_000, min_acres=5.0, status="active", sort="price_asc")
        )
        assert [r.external_id for r in filtered] == ["1", "3"]

        # County & free-text search
        assert len(storage.query(ListingFilter(county="Gallatin"))) == 1
        assert len(storage.query(ListingFilter(search="Orchard"))) == 1

        # Sorting by $/acre ascending
        by_ppa = storage.query(ListingFilter(sort="ppa_asc"))
        assert [r.external_id for r in by_ppa] == ["1", "2", "3"]

        # Stats
        summary = storage.stats()
        assert summary["total_listings"] == 3
        assert summary["min_price"] == 385_000.0
        assert summary["max_price"] == 1_250_000.0
        assert summary["total_acreage"] == pytest.approx(58.5)
        assert len(summary["by_source"]) == 2
        assert len(summary["by_state"]) == 3


def test_exports_csv_json_jsonl(tmp_path: Path) -> None:
    db_file = tmp_path / "export.db"
    with ListingStorage(db_file) as storage:
        storage.upsert_many(
            [
                _make_listing(external_id="A", price=100_000.0, acreage=5.0, state="TX"),
                _make_listing(external_id="B", price=250_000.0, acreage=25.0, state="MT"),
            ]
        )

        csv_out = tmp_path / "out.csv"
        json_out = tmp_path / "out.json"
        jsonl_out = tmp_path / "out.jsonl"

        assert storage.export(csv_out) == 2
        assert storage.export(json_out, ListingFilter(state="TX")) == 1
        assert storage.export(jsonl_out) == 2

        with csv_out.open("r", encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
        assert len(rows) == 2
        assert "price_per_acre" in rows[0]

        parsed_json = json.loads(json_out.read_text(encoding="utf-8"))
        assert len(parsed_json) == 1
        assert parsed_json[0]["external_id"] == "A"

        jsonl_lines = jsonl_out.read_text(encoding="utf-8").strip().splitlines()
        assert len(jsonl_lines) == 2
        assert json.loads(jsonl_lines[0])["source"] == "example_land"

        with pytest.raises(ValueError, match="Unsupported export extension"):
            storage.export(tmp_path / "out.xml")
