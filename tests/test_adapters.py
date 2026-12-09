"""Tests for ConfigurableAdapter, JsonLdAdapter, BaseAdapter.merge_listings, and AdapterRegistry."""

from __future__ import annotations

from pathlib import Path

import pytest

from land_scraper.adapters import AdapterRegistry, BaseAdapter, ConfigurableAdapter, JsonLdAdapter
from land_scraper.models import AgentInfo, ListingStatus, Location, PropertyListing

FIXTURES = Path(__file__).parent / "fixtures"
EXAMPLE_YAML = Path(__file__).parent.parent / "adapters" / "example_land.yaml"


def test_configurable_adapter_search_and_detail() -> None:
    adapter = ConfigurableAdapter.from_yaml(EXAMPLE_YAML)
    assert adapter.name == "example_land"
    assert adapter.matches_url("https://www.exampleland.test/search")
    assert adapter.matches_url("https://sub.exampleland.test/listings/101")
    assert not adapter.matches_url("https://otherdomain.test/search")

    search_html = (FIXTURES / "search_page_1.html").read_text(encoding="utf-8")
    cards, next_url = adapter.parse_search_page(search_html, "https://exampleland.test/search")
    assert len(cards) == 2
    assert next_url == "https://exampleland.test/search?page=2"

    first = cards[0]
    assert first.external_id == "EX-101"
    assert first.title == "12.5 Acre Hill Country Ranch Tract"
    assert first.price == 385_000.0
    assert first.acreage == 12.5
    assert first.canonical_url == "https://exampleland.test/listings/101"
    assert first.location.city == "Austin"
    assert first.location.state == "TX"
    assert first.location.postal_code == "78701"
    assert first.extra["featured_badge"] == "Featured"

    second = cards[1]
    assert second.price == 1_250_000.0
    assert second.acreage == pytest.approx(1.0)
    assert second.lot_sqft == pytest.approx(43_560.0)

    detail_html = (FIXTURES / "detail_listing_1.html").read_text(encoding="utf-8")
    detail = adapter.parse_detail_page(detail_html, "https://exampleland.test/listings/101")
    assert detail is not None
    # CSS title overrides JSON-LD fallback title
    assert detail.title == "12.5 Acre Hill Country Ranch Tract"
    # JSON-LD datePosted fills missing CSS date_listed via use_jsonld: true
    assert detail.date_listed is not None and detail.date_listed.year == 2026
    assert detail.building_sqft == 1800.0
    assert detail.bedrooms == 3
    assert detail.bathrooms == 2.5
    assert detail.location.county == "Travis County"
    assert detail.location.latitude == pytest.approx(30.2672)
    assert detail.location.longitude == pytest.approx(-97.7431)
    # Spec table auto-mapping
    assert detail.zoning == "AG-1 Agricultural"
    assert detail.parcel_number == "04-2819-0112"
    assert detail.annual_taxes == 2450.0
    assert detail.road_access == "Paved County Road"
    assert detail.utilities == ["Well Water", "Electricity", "High-Speed Fiber"]
    assert detail.extra["mls_id"] == "MLS-998877"
    assert detail.extra["water_rights"] == "Included (Surface & Well)"
    assert detail.extra["school_district"] == "Dripping Springs ISD"
    # Deduplicated gallery images
    assert detail.image_urls == [
        "https://exampleland.test/images/101-main.jpg",
        "https://exampleland.test/images/101-creek.jpg",
    ]
    # Agent cleanup
    assert detail.agent.name == "Sarah Jenkins"
    assert detail.agent.brokerage == "Lone Star Land Partners"
    assert detail.agent.phone == "+1-512-555-0199"
    assert detail.agent.email == "sarah@lonestarland.test"
    assert detail.agent.profile_url == "https://exampleland.test/agents/sarah-jenkins"


def test_merge_listings_never_overwrites_populated_with_none() -> None:
    base = PropertyListing(
        source="example_land",
        external_id="EX-101",
        url="https://exampleland.test/listings/101",
        title="Search Card Title",
        price=385_000.0,
        acreage=12.5,
        status=ListingStatus.ACTIVE,
        location=Location(city="Austin", state="TX"),
        image_urls=["https://exampleland.test/thumb.jpg"],
        extra={"featured_badge": "Featured"},
    )
    detail = PropertyListing(
        source="example_land",
        url="https://exampleland.test/listings/101",
        title=None,
        price=None,
        description="Full detail description.",
        status=ListingStatus.UNKNOWN,
        location=Location(county="Travis County", latitude=30.2672, longitude=-97.7431),
        zoning="AG-1",
        agent=AgentInfo(name="Sarah Jenkins"),
        image_urls=["https://exampleland.test/main.jpg"],
        extra={"school_district": "Dripping Springs ISD"},
    )

    merged = BaseAdapter.merge_listings(base, detail)
    assert merged.external_id == "EX-101"
    assert merged.title == "Search Card Title"
    assert merged.price == 385_000.0
    assert merged.acreage == 12.5
    assert merged.status == ListingStatus.ACTIVE
    assert merged.description == "Full detail description."
    assert merged.location.city == "Austin"
    assert merged.location.state == "TX"
    assert merged.location.county == "Travis County"
    assert merged.location.latitude == pytest.approx(30.2672)
    assert merged.zoning == "AG-1"
    assert merged.agent.name == "Sarah Jenkins"
    assert merged.image_urls == [
        "https://exampleland.test/thumb.jpg",
        "https://exampleland.test/main.jpg",
    ]
    assert merged.extra == {
        "featured_badge": "Featured",
        "school_district": "Dripping Springs ISD",
    }


def test_jsonld_and_opengraph_adapter() -> None:
    adapter = JsonLdAdapter()

    search_html = (FIXTURES / "jsonld_search.html").read_text(encoding="utf-8")
    listings, next_url = adapter.parse_search_page(search_html, "https://structured.test/search")
    assert len(listings) == 1
    assert next_url == "https://structured.test/search?page=2"
    item = listings[0]
    assert item.external_id == "JL-500"
    assert item.title == "40 Acre Mountain Meadow"
    assert item.price == 525_000.0
    assert item.acreage == 40.0
    assert item.location.city == "Whitefish"
    assert item.location.state == "MT"
    assert item.location.latitude == pytest.approx(48.4111)
    assert item.agent.name == "Mark Rivera"
    assert item.agent.brokerage == "Big Sky Realty"

    og_html = (FIXTURES / "og_detail.html").read_text(encoding="utf-8")
    og_listing = adapter.parse_detail_page(og_html, "https://ogsite.test/lots/desert-10")
    assert og_listing is not None
    assert og_listing.title == "10 Acre Desert View Parcel"
    assert og_listing.price == 145_000.0
    assert og_listing.location.city == "Joshua Tree"
    assert og_listing.location.state == "CA"
    assert og_listing.location.latitude == pytest.approx(34.1347)
    assert og_listing.location.longitude == pytest.approx(-116.3131)


def test_adapter_registry_resolution() -> None:
    registry = AdapterRegistry(adapters_dir=EXAMPLE_YAML.parent)
    names = [a.name for a in registry.list_adapters()]
    assert "example_land" in names
    assert "jsonld" in names

    # Domain auto-resolution
    assert registry.resolve("https://exampleland.test/search").name == "example_land"
    # Fallback to jsonld
    assert registry.resolve("https://unknown-site.test/listings").name == "jsonld"
    # Explicit site config
    assert registry.resolve("https://anything.test", site_config=EXAMPLE_YAML).name == "example_land"
    # Unknown adapter name raises KeyError
    with pytest.raises(KeyError):
        registry.get("nonexistent_adapter")
