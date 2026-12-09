"""Abstract base adapter and listing merge utilities."""

from __future__ import annotations

from abc import ABC, abstractmethod
from urllib.parse import urlsplit

from land_scraper.models import AgentInfo, ListingStatus, Location, PropertyListing


class BaseAdapter(ABC):
    """Abstract site adapter interface for parsing search and detail pages."""

    name: str = "base"
    domains: list[str] = []
    source_path: str | None = None

    def matches_url(self, url: str) -> bool:
        """Return True if the URL's host matches any domain declared by this adapter."""
        if not self.domains:
            return False
        host = (urlsplit(url).hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        for domain in self.domains:
            candidate = domain.lower().strip()
            if candidate.startswith("www."):
                candidate = candidate[4:]
            if host == candidate or host.endswith(f".{candidate}"):
                return True
        return False

    @abstractmethod
    def parse_search_page(self, html: str, url: str) -> tuple[list[PropertyListing], str | None]:
        """Parse a search results page into (listings, next_page_url)."""

    @abstractmethod
    def parse_detail_page(self, html: str, url: str) -> PropertyListing | None:
        """Parse an individual property detail page into a PropertyListing."""

    @staticmethod
    def merge_listings(base: PropertyListing, detail: PropertyListing) -> PropertyListing:
        """Enrich a base (search-card) listing with detail-page data.

        Populated fields on `base` are never overwritten with `None`, empty lists,
        or `ListingStatus.UNKNOWN`.
        """
        scalar_fields = (
            "external_id",
            "title",
            "description",
            "date_listed",
            "price",
            "acreage",
            "lot_sqft",
            "building_sqft",
            "bedrooms",
            "bathrooms",
            "property_type",
            "zoning",
            "parcel_number",
            "annual_taxes",
            "road_access",
        )

        merged_data: dict[str, object] = {
            "source": detail.source or base.source,
            "url": detail.url or base.url,
            "canonical_url": detail.canonical_url or base.canonical_url,
            "currency": detail.currency if detail.price is not None else base.currency,
            "scraped_at": detail.scraped_at,
        }

        # Status: prefer detail unless detail is UNKNOWN and base is known
        if detail.status != ListingStatus.UNKNOWN:
            merged_data["status"] = detail.status
        else:
            merged_data["status"] = base.status

        for field_name in scalar_fields:
            detail_val = getattr(detail, field_name)
            base_val = getattr(base, field_name)
            merged_data[field_name] = detail_val if detail_val is not None else base_val

        # Merge Location field by field
        loc_data: dict[str, object] = {}
        for loc_field in ("address", "city", "county", "state", "postal_code", "latitude", "longitude"):
            d_val = getattr(detail.location, loc_field)
            b_val = getattr(base.location, loc_field)
            loc_data[loc_field] = d_val if d_val is not None else b_val
        loc_data["country"] = (
            detail.location.country
            if detail.location.country and detail.location.country != "US"
            else (base.location.country or detail.location.country or "US")
        )
        merged_data["location"] = Location(**loc_data)  # type: ignore[arg-type]

        # Merge AgentInfo field by field
        agent_data: dict[str, object] = {}
        for agent_field in ("name", "brokerage", "phone", "email", "profile_url"):
            d_val = getattr(detail.agent, agent_field)
            b_val = getattr(base.agent, agent_field)
            agent_data[agent_field] = d_val if d_val is not None else b_val
        merged_data["agent"] = AgentInfo(**agent_data)  # type: ignore[arg-type]

        # Union utilities and image_urls (preserving order, deduplicated by model validator)
        merged_data["utilities"] = [*base.utilities, *detail.utilities]
        merged_data["image_urls"] = [*base.image_urls, *detail.image_urls]

        # Merge extra dicts without overwriting populated values with None
        merged_extra = dict(base.extra)
        for key, value in detail.extra.items():
            if value is not None and value != "":
                merged_extra[key] = value
        merged_data["extra"] = merged_extra

        return PropertyListing(**merged_data)  # type: ignore[arg-type]
