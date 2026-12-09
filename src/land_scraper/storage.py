"""SQLite storage with upsert deduplication, price-history tracking, filtering, and exports."""

from __future__ import annotations

import csv
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from land_scraper.models import AgentInfo, ListingStatus, Location, PricePoint, PropertyListing
from land_scraper.parsers import normalize_state

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS listings (
    dedup_key TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    external_id TEXT,
    url TEXT NOT NULL,
    canonical_url TEXT NOT NULL,
    title TEXT,
    description TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    price REAL,
    currency TEXT NOT NULL DEFAULT 'USD',
    acreage REAL,
    lot_sqft REAL,
    price_per_acre REAL,
    building_sqft REAL,
    bedrooms INTEGER,
    bathrooms REAL,
    property_type TEXT,
    address TEXT,
    city TEXT,
    county TEXT,
    state TEXT,
    postal_code TEXT,
    country TEXT NOT NULL DEFAULT 'US',
    latitude REAL,
    longitude REAL,
    zoning TEXT,
    parcel_number TEXT,
    annual_taxes REAL,
    utilities_json TEXT NOT NULL DEFAULT '[]',
    road_access TEXT,
    agent_name TEXT,
    agent_brokerage TEXT,
    agent_phone TEXT,
    agent_email TEXT,
    agent_profile_url TEXT,
    image_urls_json TEXT NOT NULL DEFAULT '[]',
    extra_json TEXT NOT NULL DEFAULT '{}',
    date_listed TEXT,
    first_seen_at TEXT NOT NULL,
    scraped_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_listings_source ON listings(source);
CREATE INDEX IF NOT EXISTS idx_listings_state ON listings(state);
CREATE INDEX IF NOT EXISTS idx_listings_county ON listings(county);
CREATE INDEX IF NOT EXISTS idx_listings_price ON listings(price);
CREATE INDEX IF NOT EXISTS idx_listings_acreage ON listings(acreage);
CREATE INDEX IF NOT EXISTS idx_listings_status ON listings(status);
CREATE INDEX IF NOT EXISTS idx_listings_canonical_url ON listings(canonical_url);

CREATE TABLE IF NOT EXISTS price_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_key TEXT NOT NULL,
    price REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'USD',
    recorded_at TEXT NOT NULL,
    FOREIGN KEY (dedup_key) REFERENCES listings(dedup_key) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_price_history_key_time
    ON price_history(dedup_key, recorded_at);
"""

_SORT_CLAUSES: dict[str, str] = {
    "recent": "scraped_at DESC",
    "oldest": "scraped_at ASC",
    "price_asc": "CASE WHEN price IS NULL THEN 1 ELSE 0 END, price ASC",
    "price_desc": "CASE WHEN price IS NULL THEN 1 ELSE 0 END, price DESC",
    "acres_asc": "CASE WHEN acreage IS NULL THEN 1 ELSE 0 END, acreage ASC",
    "acres_desc": "CASE WHEN acreage IS NULL THEN 1 ELSE 0 END, acreage DESC",
    "ppa_asc": "CASE WHEN price_per_acre IS NULL THEN 1 ELSE 0 END, price_per_acre ASC",
    "ppa_desc": "CASE WHEN price_per_acre IS NULL THEN 1 ELSE 0 END, price_per_acre DESC",
}


@dataclass
class ListingFilter:
    """Composable query filter for searching stored listings."""

    source: str | None = None
    state: str | None = None
    county: str | None = None
    city: str | None = None
    min_price: float | None = None
    max_price: float | None = None
    min_acres: float | None = None
    max_acres: float | None = None
    property_type: str | None = None
    status: str | None = None
    search: str | None = None
    sort: str = "recent"
    limit: int | None = None


class ListingStorage:
    """SQLite persistence layer with deduplication, price history, and exporters."""

    def __init__(self, db_path: str | Path = "data/listings.db") -> None:
        self.db_path = Path(db_path) if str(db_path) != ":memory:" else Path(":memory:")
        if str(db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        if str(db_path) != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.executescript(_SCHEMA_SQL)
        self._conn.commit()

    def __enter__(self) -> ListingStorage:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        self._conn.close()

    def _row_to_listing(self, row: sqlite3.Row) -> PropertyListing:
        date_listed = datetime.fromisoformat(row["date_listed"]) if row["date_listed"] else None
        scraped_at = datetime.fromisoformat(row["scraped_at"])
        return PropertyListing(
            source=row["source"],
            external_id=row["external_id"],
            url=row["url"],
            canonical_url=row["canonical_url"],
            title=row["title"],
            description=row["description"],
            status=ListingStatus(row["status"]),
            date_listed=date_listed,
            scraped_at=scraped_at,
            price=row["price"],
            currency=row["currency"],
            acreage=row["acreage"],
            lot_sqft=row["lot_sqft"],
            building_sqft=row["building_sqft"],
            bedrooms=row["bedrooms"],
            bathrooms=row["bathrooms"],
            property_type=row["property_type"],
            location=Location(
                address=row["address"],
                city=row["city"],
                county=row["county"],
                state=row["state"],
                postal_code=row["postal_code"],
                country=row["country"],
                latitude=row["latitude"],
                longitude=row["longitude"],
            ),
            zoning=row["zoning"],
            parcel_number=row["parcel_number"],
            annual_taxes=row["annual_taxes"],
            utilities=json.loads(row["utilities_json"] or "[]"),
            road_access=row["road_access"],
            agent=AgentInfo(
                name=row["agent_name"],
                brokerage=row["agent_brokerage"],
                phone=row["agent_phone"],
                email=row["agent_email"],
                profile_url=row["agent_profile_url"],
            ),
            image_urls=json.loads(row["image_urls_json"] or "[]"),
            extra=json.loads(row["extra_json"] or "{}"),
        )

    def upsert(self, listing: PropertyListing) -> tuple[str, bool]:
        """Insert or update a listing by dedup_key and record price changes.

        Returns:
            (action, price_changed) where action is 'inserted' or 'updated'.
        """
        key = listing.dedup_key
        now_iso = listing.scraped_at.isoformat()
        existing = self._conn.execute(
            "SELECT price, currency, first_seen_at FROM listings WHERE dedup_key = ?",
            (key,),
        ).fetchone()

        params = (
            key,
            listing.source,
            listing.external_id,
            listing.url,
            listing.canonical_url,
            listing.title,
            listing.description,
            listing.status.value,
            listing.price,
            listing.currency,
            listing.acreage,
            listing.lot_sqft,
            listing.price_per_acre,
            listing.building_sqft,
            listing.bedrooms,
            listing.bathrooms,
            listing.property_type,
            listing.location.address,
            listing.location.city,
            listing.location.county,
            listing.location.state,
            listing.location.postal_code,
            listing.location.country,
            listing.location.latitude,
            listing.location.longitude,
            listing.zoning,
            listing.parcel_number,
            listing.annual_taxes,
            json.dumps(listing.utilities),
            listing.road_access,
            listing.agent.name,
            listing.agent.brokerage,
            listing.agent.phone,
            listing.agent.email,
            listing.agent.profile_url,
            json.dumps(listing.image_urls),
            json.dumps(listing.extra),
            listing.date_listed.isoformat() if listing.date_listed else None,
            existing["first_seen_at"] if existing else now_iso,
            now_iso,
        )

        self._conn.execute(
            """
            INSERT INTO listings (
                dedup_key, source, external_id, url, canonical_url, title, description,
                status, price, currency, acreage, lot_sqft, price_per_acre,
                building_sqft, bedrooms, bathrooms, property_type,
                address, city, county, state, postal_code, country, latitude, longitude,
                zoning, parcel_number, annual_taxes, utilities_json, road_access,
                agent_name, agent_brokerage, agent_phone, agent_email, agent_profile_url,
                image_urls_json, extra_json, date_listed, first_seen_at, scraped_at
            ) VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?
            )
            ON CONFLICT(dedup_key) DO UPDATE SET
                source = excluded.source,
                external_id = COALESCE(excluded.external_id, listings.external_id),
                url = excluded.url,
                canonical_url = excluded.canonical_url,
                title = COALESCE(excluded.title, listings.title),
                description = COALESCE(excluded.description, listings.description),
                status = excluded.status,
                price = COALESCE(excluded.price, listings.price),
                currency = excluded.currency,
                acreage = COALESCE(excluded.acreage, listings.acreage),
                lot_sqft = COALESCE(excluded.lot_sqft, listings.lot_sqft),
                price_per_acre = COALESCE(excluded.price_per_acre, listings.price_per_acre),
                building_sqft = COALESCE(excluded.building_sqft, listings.building_sqft),
                bedrooms = COALESCE(excluded.bedrooms, listings.bedrooms),
                bathrooms = COALESCE(excluded.bathrooms, listings.bathrooms),
                property_type = COALESCE(excluded.property_type, listings.property_type),
                address = COALESCE(excluded.address, listings.address),
                city = COALESCE(excluded.city, listings.city),
                county = COALESCE(excluded.county, listings.county),
                state = COALESCE(excluded.state, listings.state),
                postal_code = COALESCE(excluded.postal_code, listings.postal_code),
                country = excluded.country,
                latitude = COALESCE(excluded.latitude, listings.latitude),
                longitude = COALESCE(excluded.longitude, listings.longitude),
                zoning = COALESCE(excluded.zoning, listings.zoning),
                parcel_number = COALESCE(excluded.parcel_number, listings.parcel_number),
                annual_taxes = COALESCE(excluded.annual_taxes, listings.annual_taxes),
                utilities_json = excluded.utilities_json,
                road_access = COALESCE(excluded.road_access, listings.road_access),
                agent_name = COALESCE(excluded.agent_name, listings.agent_name),
                agent_brokerage = COALESCE(excluded.agent_brokerage, listings.agent_brokerage),
                agent_phone = COALESCE(excluded.agent_phone, listings.agent_phone),
                agent_email = COALESCE(excluded.agent_email, listings.agent_email),
                agent_profile_url = COALESCE(excluded.agent_profile_url, listings.agent_profile_url),
                image_urls_json = excluded.image_urls_json,
                extra_json = excluded.extra_json,
                date_listed = COALESCE(excluded.date_listed, listings.date_listed),
                scraped_at = excluded.scraped_at
            """,
            params,
        )

        price_changed = False
        if existing is None:
            if listing.price is not None:
                self._conn.execute(
                    "INSERT INTO price_history (dedup_key, price, currency, recorded_at) VALUES (?, ?, ?, ?)",
                    (key, listing.price, listing.currency, now_iso),
                )
            self._conn.commit()
            return "inserted", False

        prev_price = existing["price"]
        if listing.price is not None and (prev_price is None or abs(float(prev_price) - listing.price) > 1e-6):
            self._conn.execute(
                "INSERT INTO price_history (dedup_key, price, currency, recorded_at) VALUES (?, ?, ?, ?)",
                (key, listing.price, listing.currency, now_iso),
            )
            price_changed = prev_price is not None

        self._conn.commit()
        return "updated", price_changed

    def upsert_many(self, listings: list[PropertyListing]) -> dict[str, int]:
        """Upsert multiple listings and return counts of inserted, updated, and price_changes."""
        counts = {"inserted": 0, "updated": 0, "price_changes": 0}
        for listing in listings:
            action, changed = self.upsert(listing)
            counts[action] += 1
            if changed:
                counts["price_changes"] += 1
        return counts

    def get(self, dedup_key: str) -> PropertyListing | None:
        """Fetch a single listing by its dedup_key."""
        row = self._conn.execute(
            "SELECT * FROM listings WHERE dedup_key = ?",
            (dedup_key,),
        ).fetchone()
        return self._row_to_listing(row) if row else None

    def query(self, filters: ListingFilter | None = None) -> list[PropertyListing]:
        """Query stored listings with composable filters and sorting."""
        f = filters or ListingFilter()
        where: list[str] = []
        params: list[Any] = []

        if f.source:
            where.append("LOWER(source) = LOWER(?)")
            params.append(f.source.strip())
        if f.state:
            norm_state = normalize_state(f.state) or f.state.strip()
            where.append("UPPER(state) = UPPER(?)")
            params.append(norm_state)
        if f.county:
            where.append("LOWER(county) LIKE LOWER(?)")
            params.append(f"%{f.county.strip()}%")
        if f.city:
            where.append("LOWER(city) LIKE LOWER(?)")
            params.append(f"%{f.city.strip()}%")
        if f.min_price is not None:
            where.append("price >= ?")
            params.append(f.min_price)
        if f.max_price is not None:
            where.append("price <= ?")
            params.append(f.max_price)
        if f.min_acres is not None:
            where.append("acreage >= ?")
            params.append(f.min_acres)
        if f.max_acres is not None:
            where.append("acreage <= ?")
            params.append(f.max_acres)
        if f.property_type:
            where.append("LOWER(property_type) LIKE LOWER(?)")
            params.append(f"%{f.property_type.strip()}%")
        if f.status:
            where.append("LOWER(status) = LOWER(?)")
            params.append(f.status.strip())
        if f.search:
            term = f"%{f.search.strip()}%"
            where.append(
                "(LOWER(COALESCE(title, '')) LIKE LOWER(?) "
                "OR LOWER(COALESCE(description, '')) LIKE LOWER(?) "
                "OR LOWER(COALESCE(address, '')) LIKE LOWER(?) "
                "OR LOWER(COALESCE(city, '')) LIKE LOWER(?) "
                "OR LOWER(COALESCE(county, '')) LIKE LOWER(?) "
                "OR LOWER(COALESCE(parcel_number, '')) LIKE LOWER(?))"
            )
            params.extend([term] * 6)

        sql = "SELECT * FROM listings"
        if where:
            sql += " WHERE " + " AND ".join(where)

        order_by = _SORT_CLAUSES.get(f.sort, _SORT_CLAUSES["recent"])
        sql += f" ORDER BY {order_by}"

        if f.limit is not None:
            sql += " LIMIT ?"
            params.append(f.limit)

        rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_listing(row) for row in rows]

    def get_price_history(self, dedup_key: str) -> list[PricePoint]:
        """Return chronological price history records for a listing."""
        rows = self._conn.execute(
            """
            SELECT dedup_key, price, currency, recorded_at
            FROM price_history
            WHERE dedup_key = ?
            ORDER BY recorded_at ASC, id ASC
            """,
            (dedup_key,),
        ).fetchall()
        return [
            PricePoint(
                dedup_key=row["dedup_key"],
                price=row["price"],
                currency=row["currency"],
                recorded_at=datetime.fromisoformat(row["recorded_at"]),
            )
            for row in rows
        ]

    def stats(self) -> dict[str, Any]:
        """Compute aggregate portfolio statistics across all stored listings."""
        summary = self._conn.execute(
            """
            SELECT
                COUNT(*) AS total_listings,
                COUNT(price) AS priced_listings,
                MIN(price) AS min_price,
                MAX(price) AS max_price,
                AVG(price) AS avg_price,
                SUM(acreage) AS total_acreage,
                AVG(acreage) AS avg_acreage,
                AVG(price_per_acre) AS avg_price_per_acre
            FROM listings
            """
        ).fetchone()

        ph_count = self._conn.execute("SELECT COUNT(*) AS cnt FROM price_history").fetchone()["cnt"]

        by_source = [
            dict(row)
            for row in self._conn.execute(
                """
                SELECT
                    source,
                    COUNT(*) AS count,
                    AVG(price) AS avg_price,
                    AVG(acreage) AS avg_acreage,
                    AVG(price_per_acre) AS avg_price_per_acre
                FROM listings
                GROUP BY source
                ORDER BY count DESC, source ASC
                """
            ).fetchall()
        ]

        by_state = [
            dict(row)
            for row in self._conn.execute(
                """
                SELECT
                    COALESCE(state, 'Unknown') AS state,
                    COUNT(*) AS count,
                    AVG(price) AS avg_price,
                    AVG(acreage) AS avg_acreage,
                    AVG(price_per_acre) AS avg_price_per_acre
                FROM listings
                GROUP BY COALESCE(state, 'Unknown')
                ORDER BY count DESC, state ASC
                """
            ).fetchall()
        ]

        return {
            "total_listings": summary["total_listings"],
            "priced_listings": summary["priced_listings"],
            "min_price": summary["min_price"],
            "max_price": summary["max_price"],
            "avg_price": round(summary["avg_price"], 2) if summary["avg_price"] is not None else None,
            "total_acreage": round(summary["total_acreage"], 4) if summary["total_acreage"] is not None else None,
            "avg_acreage": round(summary["avg_acreage"], 4) if summary["avg_acreage"] is not None else None,
            "avg_price_per_acre": (
                round(summary["avg_price_per_acre"], 2) if summary["avg_price_per_acre"] is not None else None
            ),
            "price_history_records": ph_count,
            "by_source": by_source,
            "by_state": by_state,
        }

    def export_csv(self, output_path: str | Path, filters: ListingFilter | None = None) -> int:
        """Export filtered listings to a CSV file and return row count."""
        listings = self.query(filters)
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        fieldnames = list(
            PropertyListing(source="_", url="https://example.com").to_flat_dict().keys()
        )
        with out.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            for item in listings:
                writer.writerow(item.to_flat_dict())
        return len(listings)

    def export_json(self, output_path: str | Path, filters: ListingFilter | None = None) -> int:
        """Export filtered listings to a pretty-printed JSON array and return count."""
        listings = self.query(filters)
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        payload = [item.model_dump(mode="json") for item in listings]
        out.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        return len(listings)

    def export_jsonl(self, output_path: str | Path, filters: ListingFilter | None = None) -> int:
        """Export filtered listings to newline-delimited JSON (.jsonl) and return count."""
        listings = self.query(filters)
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8") as fh:
            for item in listings:
                fh.write(json.dumps(item.model_dump(mode="json"), ensure_ascii=False) + "\n")
        return len(listings)

    def export(self, output_path: str | Path, filters: ListingFilter | None = None) -> int:
        """Export filtered listings inferring format from extension (.csv, .json, .jsonl)."""
        suffix = Path(output_path).suffix.lower()
        if suffix == ".csv":
            return self.export_csv(output_path, filters=filters)
        if suffix == ".json":
            return self.export_json(output_path, filters=filters)
        if suffix == ".jsonl":
            return self.export_jsonl(output_path, filters=filters)
        raise ValueError(f"Unsupported export extension '{suffix}'. Expected .csv, .json, or .jsonl.")
