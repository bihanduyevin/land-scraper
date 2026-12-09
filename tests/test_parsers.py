"""Tests for data parsers, normalizers, and Pydantic models."""

from __future__ import annotations

import pytest

from land_scraper.models import AgentInfo, ListingStatus, Location, PropertyListing
from land_scraper.parsers import (
    canonicalize_url,
    normalize_state,
    parse_acreage,
    parse_address,
    parse_area,
    parse_coordinates_from_url,
    parse_date,
    parse_int,
    parse_number,
    parse_price,
    parse_status,
    parse_utilities,
)


@pytest.mark.parametrize(
    ("raw", "expected_price", "expected_currency"),
    [
        ("$385,000", 385_000.0, "USD"),
        ("$1.25M", 1_250_000.0, "USD"),
        ("450k", 450_000.0, "USD"),
        ("€320,000", 320_000.0, "EUR"),
        ("£250,000", 250_000.0, "GBP"),
        ("CAD 520,000", 520_000.0, "CAD"),
        ("1.5 billion", 1_500_000_000.0, "USD"),
        (299_500, 299_500.0, "USD"),
        ("Call for Price", None, "USD"),
        ("", None, "USD"),
        (None, None, "USD"),
    ],
)
def test_parse_price(raw: object, expected_price: float | None, expected_currency: str) -> None:
    price, currency = parse_price(raw)  # type: ignore[arg-type]
    assert price == expected_price
    assert currency == expected_currency


def test_parse_area_conversions() -> None:
    acres, sqft = parse_area("12.5 acres")
    assert acres == pytest.approx(12.5)
    assert sqft == pytest.approx(12.5 * 43_560.0)

    acres_sf, sqft_sf = parse_area("43,560 sq ft")
    assert acres_sf == pytest.approx(1.0)
    assert sqft_sf == pytest.approx(43_560.0)

    acres_ha, _ = parse_area("2.5 hectares")
    assert acres_ha == pytest.approx(2.5 * 2.4710538, rel=1e-4)

    acres_sqm, sqft_sqm = parse_area("10,000 m²")
    assert acres_sqm == pytest.approx(2.471054, rel=1e-4)
    assert sqft_sqm == pytest.approx(107_639.1, rel=1e-3)

    assert parse_acreage("0.5 +/- ac.") == pytest.approx(0.5)
    assert parse_acreage("unknown") is None


def test_property_listing_syncs_acreage_lot_sqft_and_price_per_acre() -> None:
    listing_from_acres = PropertyListing(
        source="test",
        url="https://example.com/lot/1?utm_medium=email#top",
        price=250_000,
        acreage=10.0,
        utilities=["Well", "Electric", "well", "None"],
        image_urls=["https://example.com/1.jpg", "https://example.com/1.jpg", "https://example.com/2.jpg"],
    )
    assert listing_from_acres.lot_sqft == pytest.approx(435_600.0)
    assert listing_from_acres.price_per_acre == pytest.approx(25_000.0)
    assert listing_from_acres.canonical_url == "https://example.com/lot/1"
    assert listing_from_acres.utilities == ["Well", "Electric"]
    assert listing_from_acres.image_urls == ["https://example.com/1.jpg", "https://example.com/2.jpg"]

    listing_from_sqft = PropertyListing(
        source="test",
        url="https://example.com/lot/2",
        price=100_000,
        lot_sqft=87_120.0,
    )
    assert listing_from_sqft.acreage == pytest.approx(2.0)
    assert listing_from_sqft.price_per_acre == pytest.approx(50_000.0)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "1234 Oak Ridge Rd, Austin, TX 78701",
            {"address": "1234 Oak Ridge Rd", "city": "Austin", "county": None, "state": "TX", "postal_code": "78701", "country": "US"},
        ),
        (
            "0 County Road 42, Bozeman, MT 59715-1234",
            {"address": "0 County Road 42", "city": "Bozeman", "county": None, "state": "MT", "postal_code": "59715-1234", "country": "US"},
        ),
        (
            "Bozeman, Montana",
            {"address": None, "city": "Bozeman", "county": None, "state": "MT", "postal_code": None, "country": "US"},
        ),
        (
            "Travis County, TX",
            {"address": None, "city": None, "county": "Travis County", "state": "TX", "postal_code": None, "country": "US"},
        ),
        (
            "123 Main St, Denver, CO 80202, USA",
            {"address": "123 Main St", "city": "Denver", "county": None, "state": "CO", "postal_code": "80202", "country": "US"},
        ),
    ],
)
def test_parse_address(raw: str, expected: dict[str, str | None]) -> None:
    assert parse_address(raw) == expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.google.com/maps/@30.2672,-97.7431,15z", (30.2672, -97.7431)),
        ("https://maps.google.com/?q=45.6770,-111.0429", (45.6770, -111.0429)),
        ("https://www.google.com/maps/search/?api=1&query=34.1347%2C-116.3131", (34.1347, -116.3131)),
        ("https://www.google.com/maps/place/Test/data=!3d48.4111!4d-114.3353", (48.4111, -114.3353)),
        ("https://www.google.com/maps/place/40.7128,-74.0060", (40.7128, -74.0060)),
        ("https://example.com/no-coords", (None, None)),
    ],
)
def test_parse_coordinates_from_url(url: str, expected: tuple[float | None, float | None]) -> None:
    assert parse_coordinates_from_url(url) == expected


def test_canonicalize_url() -> None:
    raw = "HTTPS://Example.COM:443/listings/42/?utm_source=google&id=99&fbclid=abc&gclid=def&page=2#gallery"
    assert canonicalize_url(raw) == "https://example.com/listings/42?id=99&page=2"
    assert canonicalize_url("http://localhost:80/test/") == "http://localhost/test"


def test_status_utilities_numbers_and_dates() -> None:
    assert parse_status("For Sale") == "active"
    assert parse_status("Under Contract") == "pending"
    assert parse_status("Closed") == "sold"
    assert parse_status("Live Auction") == "auction"
    assert parse_status("Withdrawn") == "off_market"
    assert parse_status("Something Else") == "unknown"

    assert parse_utilities("Water, Power; Septic | power | N/A") == ["Water", "Power", "Septic"]
    assert parse_number("2,450 sq ft") == 2450.0
    assert parse_int("3 Beds") == 3
    assert normalize_state("texas") == "TX"

    dt = parse_date("2026-03-15")
    assert dt is not None and dt.year == 2026 and dt.month == 3 and dt.day == 15

    agent = AgentInfo(email="mailto:broker@test.com?subject=Hi", phone="tel:+1-512-555-0100")
    assert agent.email == "broker@test.com"
    assert agent.phone == "+1-512-555-0100"

    loc = Location(city="Austin", state="Texas")
    assert loc.state == "TX"
    assert loc.format_short() == "Austin, TX"
    assert ListingStatus("active") == ListingStatus.ACTIVE
