"""Canonical Pydantic v2 data models for land and real estate listings."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, computed_field, field_validator, model_validator

from land_scraper.parsers import (
    SQFT_PER_ACRE,
    canonicalize_url,
    clean_text,
    normalize_state,
    parse_status,
    parse_utilities,
)


class FetchMode(str, Enum):
    """HTTP fetching backend."""

    HTTPX = "httpx"
    PLAYWRIGHT = "playwright"


class ListingStatus(str, Enum):
    """Normalized market status of a property listing."""

    ACTIVE = "active"
    PENDING = "pending"
    SOLD = "sold"
    OFF_MARKET = "off_market"
    AUCTION = "auction"
    UNKNOWN = "unknown"


class Location(BaseModel):
    """Geographic location and coordinates of a property."""

    address: str | None = None
    city: str | None = None
    county: str | None = None
    state: str | None = None
    postal_code: str | None = None
    country: str = "US"
    latitude: float | None = Field(default=None, ge=-90.0, le=90.0)
    longitude: float | None = Field(default=None, ge=-180.0, le=180.0)

    @field_validator("address", "city", "county", "postal_code", mode="before")
    @classmethod
    def _clean_optional_str(cls, v: Any) -> str | None:
        return clean_text(v)

    @field_validator("state", mode="before")
    @classmethod
    def _normalize_state(cls, v: Any) -> str | None:
        return normalize_state(v)

    @field_validator("country", mode="before")
    @classmethod
    def _clean_country(cls, v: Any) -> str:
        val = clean_text(v)
        return val.upper() if val and len(val) <= 3 else (val or "US")

    def format_short(self) -> str:
        """Render a concise city/county, state display string."""
        parts: list[str] = []
        if self.city:
            parts.append(self.city)
        elif self.county:
            parts.append(self.county)
        if self.state:
            parts.append(self.state)
        if not parts and self.address:
            return self.address
        return ", ".join(parts)


class AgentInfo(BaseModel):
    """Listing broker or agent contact details."""

    name: str | None = None
    brokerage: str | None = None
    phone: str | None = None
    email: str | None = None
    profile_url: str | None = None

    @field_validator("name", "brokerage", "profile_url", mode="before")
    @classmethod
    def _clean_str(cls, v: Any) -> str | None:
        return clean_text(v)

    @field_validator("email", mode="before")
    @classmethod
    def _clean_email(cls, v: Any) -> str | None:
        val = clean_text(v)
        if val and val.lower().startswith("mailto:"):
            val = clean_text(val[7:].split("?", 1)[0])
        return val

    @field_validator("phone", mode="before")
    @classmethod
    def _clean_phone(cls, v: Any) -> str | None:
        val = clean_text(v)
        if val and val.lower().startswith("tel:"):
            val = clean_text(val[4:])
        return val


class PricePoint(BaseModel):
    """Historical price snapshot for a listing."""

    dedup_key: str
    price: float
    currency: str = "USD"
    recorded_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class PropertyListing(BaseModel):
    """Canonical normalized land or real estate listing."""

    # Listing metadata
    source: str
    external_id: str | None = None
    url: str
    canonical_url: str = ""
    title: str | None = None
    description: str | None = None
    status: ListingStatus = ListingStatus.ACTIVE
    date_listed: datetime | None = None
    scraped_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    # Financials & sizing
    price: float | None = Field(default=None, ge=0.0)
    currency: str = "USD"
    acreage: float | None = Field(default=None, gt=0.0)
    lot_sqft: float | None = Field(default=None, gt=0.0)
    building_sqft: float | None = Field(default=None, ge=0.0)
    bedrooms: int | None = Field(default=None, ge=0)
    bathrooms: float | None = Field(default=None, ge=0.0)
    property_type: str | None = None

    # Location
    location: Location = Field(default_factory=Location)

    # Land & property details
    zoning: str | None = None
    parcel_number: str | None = None
    annual_taxes: float | None = Field(default=None, ge=0.0)
    utilities: list[str] = Field(default_factory=list)
    road_access: str | None = None

    # Contact & media
    agent: AgentInfo = Field(default_factory=AgentInfo)
    image_urls: list[str] = Field(default_factory=list)
    extra: dict[str, Any] = Field(default_factory=dict)

    @field_validator("status", mode="before")
    @classmethod
    def _coerce_status(cls, v: Any) -> ListingStatus:
        if isinstance(v, ListingStatus):
            return v
        return ListingStatus(parse_status(str(v) if v is not None else None))

    @field_validator("utilities", mode="before")
    @classmethod
    def _coerce_utilities(cls, v: Any) -> list[str]:
        return parse_utilities(v)

    @field_validator("title", "description", "external_id", "property_type", "zoning", "parcel_number", "road_access", mode="before")
    @classmethod
    def _clean_optional_text(cls, v: Any) -> str | None:
        return clean_text(v)

    @model_validator(mode="after")
    def _normalize_fields(self) -> PropertyListing:
        # Canonical URL
        if not self.canonical_url:
            self.canonical_url = canonicalize_url(self.url)
        else:
            self.canonical_url = canonicalize_url(self.canonical_url)

        # Keep acreage and lot_sqft synchronized
        if self.acreage is not None and self.lot_sqft is None:
            self.lot_sqft = round(self.acreage * SQFT_PER_ACRE, 2)
        elif self.lot_sqft is not None and self.acreage is None:
            self.acreage = round(self.lot_sqft / SQFT_PER_ACRE, 6)

        # Deduplicate image_urls preserving order
        seen_imgs: set[str] = set()
        dedup_imgs: list[str] = []
        for img in self.image_urls:
            cleaned = clean_text(img)
            if cleaned and cleaned not in seen_imgs:
                seen_imgs.add(cleaned)
                dedup_imgs.append(cleaned)
        self.image_urls = dedup_imgs

        # Ensure utilities remain deduplicated
        self.utilities = parse_utilities(self.utilities)

        # Normalize currency uppercase
        self.currency = (self.currency or "USD").strip().upper()
        return self

    @computed_field  # type: ignore[prop-decorator]
    @property
    def price_per_acre(self) -> float | None:
        """Computed price per acre when both price and positive acreage exist."""
        if self.price is not None and self.acreage is not None and self.acreage > 0:
            return round(self.price / self.acreage, 2)
        return None

    @property
    def dedup_key(self) -> str:
        """Stable deduplication key: source:id:<external_id> or url:<canonical_url>."""
        if self.external_id:
            return f"{self.source}:id:{self.external_id}"
        return f"url:{self.canonical_url}"

    def to_flat_dict(self) -> dict[str, Any]:
        """Flatten nested models for tabular CSV export."""
        return {
            "dedup_key": self.dedup_key,
            "source": self.source,
            "external_id": self.external_id or "",
            "url": self.url,
            "canonical_url": self.canonical_url,
            "title": self.title or "",
            "status": self.status.value,
            "price": self.price if self.price is not None else "",
            "currency": self.currency,
            "acreage": self.acreage if self.acreage is not None else "",
            "price_per_acre": self.price_per_acre if self.price_per_acre is not None else "",
            "lot_sqft": self.lot_sqft if self.lot_sqft is not None else "",
            "building_sqft": self.building_sqft if self.building_sqft is not None else "",
            "bedrooms": self.bedrooms if self.bedrooms is not None else "",
            "bathrooms": self.bathrooms if self.bathrooms is not None else "",
            "property_type": self.property_type or "",
            "address": self.location.address or "",
            "city": self.location.city or "",
            "county": self.location.county or "",
            "state": self.location.state or "",
            "postal_code": self.location.postal_code or "",
            "country": self.location.country,
            "latitude": self.location.latitude if self.location.latitude is not None else "",
            "longitude": self.location.longitude if self.location.longitude is not None else "",
            "zoning": self.zoning or "",
            "parcel_number": self.parcel_number or "",
            "annual_taxes": self.annual_taxes if self.annual_taxes is not None else "",
            "utilities": "; ".join(self.utilities),
            "road_access": self.road_access or "",
            "agent_name": self.agent.name or "",
            "agent_brokerage": self.agent.brokerage or "",
            "agent_phone": self.agent.phone or "",
            "agent_email": self.agent.email or "",
            "agent_profile_url": self.agent.profile_url or "",
            "image_count": len(self.image_urls),
            "primary_image_url": self.image_urls[0] if self.image_urls else "",
            "date_listed": self.date_listed.isoformat() if self.date_listed else "",
            "scraped_at": self.scraped_at.isoformat(),
            "description": self.description or "",
        }


class ScrapeConfig(BaseModel):
    """Runtime configuration for a scrape job."""

    urls: list[str] = Field(default_factory=list)
    adapter_name: str | None = None
    site_config: str | None = None
    mode: FetchMode = FetchMode.HTTPX
    direct: bool = False
    max_pages: int = Field(default=5, ge=1)
    max_listings: int | None = Field(default=None, ge=1)
    follow_details: bool = True
    delay_seconds: float = Field(default=1.5, ge=0.0)
    jitter_seconds: float = Field(default=0.5, ge=0.0)
    respect_robots: bool = True
    wait_for_selector: str | None = None
    scroll_to_bottom: bool = False
    proxy: str | None = None
    timeout_seconds: float = Field(default=30.0, gt=0.0)
    max_retries: int = Field(default=3, ge=0)
    user_agent: str = "LandScraperBot/0.1 (+https://github.com/bihanduyevin/land-scraper)"


class ScrapeResult(BaseModel):
    """Aggregated outcome of a scrape run."""

    listings: list[PropertyListing] = Field(default_factory=list)
    pages_fetched: int = 0
    details_fetched: int = 0
    new_count: int = 0
    updated_count: int = 0
    price_changes: int = 0
    errors: list[str] = Field(default_factory=list)
    blocked_urls: list[str] = Field(default_factory=list)
    started_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    finished_at: datetime | None = None
