"""Declarative YAML CSS-selector adapter with spec-table mapping and JSON-LD fallback."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import yaml
from bs4 import BeautifulSoup, Tag

from land_scraper.adapters.base import BaseAdapter
from land_scraper.adapters.jsonld import JsonLdAdapter
from land_scraper.models import AgentInfo, ListingStatus, Location, PropertyListing
from land_scraper.parsers import (
    clean_text,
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

_ATTR_RE = re.compile(r"^(?P<selector>.*?)::(?P<kind>attr\((?P<attr>[^)]+)\)|text)$")

_SPEC_KEY_MAP: dict[str, str] = {
    "zoning": "zoning",
    "zone": "zoning",
    "zoning code": "zoning",
    "apn": "parcel_number",
    "parcel": "parcel_number",
    "parcel number": "parcel_number",
    "parcel id": "parcel_number",
    "parcel #": "parcel_number",
    "tax id": "parcel_number",
    "assessor parcel number": "parcel_number",
    "annual taxes": "annual_taxes",
    "property taxes": "annual_taxes",
    "taxes": "annual_taxes",
    "tax": "annual_taxes",
    "utilities": "utilities",
    "water": "utilities",
    "electric": "utilities",
    "electricity": "utilities",
    "power": "utilities",
    "sewer": "utilities",
    "road access": "road_access",
    "access": "road_access",
    "road frontage": "road_access",
    "county": "county",
    "parish": "county",
    "borough": "county",
    "mls": "external_id",
    "mls id": "external_id",
    "mls #": "external_id",
    "mls number": "external_id",
    "listing id": "external_id",
    "acreage": "acreage",
    "acres": "acreage",
    "lot size": "acreage",
    "property type": "property_type",
    "land type": "property_type",
    "type": "property_type",
    "status": "status",
}


def _parse_selector_spec(expr: str) -> tuple[str, str | None]:
    """Split 'css::attr(href)' into ('css', 'href'), or ('css', None) for text."""
    stripped = expr.strip()
    match = _ATTR_RE.match(stripped)
    if not match:
        return stripped, None
    selector = match.group("selector").strip()
    if match.group("kind").startswith("attr"):
        return selector, match.group("attr").strip()
    return selector, None


def _extract_from_element(el: Tag, attr: str | None) -> str | None:
    if attr:
        val = el.get(attr)
        if isinstance(val, list):
            val = " ".join(str(x) for x in val)
        return clean_text(val)
    return clean_text(el.get_text(" ", strip=True))


def _select_one(root: Tag | BeautifulSoup, spec: str | list[str] | None) -> str | None:
    """Extract the first matching value using one or more CSS selector expressions."""
    if not spec:
        return None
    specs = [spec] if isinstance(spec, str) else list(spec)
    expanded: list[str] = []
    for item in specs:
        expanded.extend(part.strip() for part in str(item).split("||") if part.strip())

    for expr in expanded:
        selector, attr = _parse_selector_spec(expr)
        el = root if not selector else root.select_one(selector)
        if el is not None:
            val = _extract_from_element(el, attr)
            if val is not None:
                return val
    return None


def _select_all(root: Tag | BeautifulSoup, spec: str | list[str] | None) -> list[str]:
    """Extract all matching values using one or more CSS selector expressions."""
    if not spec:
        return []
    specs = [spec] if isinstance(spec, str) else list(spec)
    expanded: list[str] = []
    for item in specs:
        expanded.extend(part.strip() for part in str(item).split("||") if part.strip())

    results: list[str] = []
    for expr in expanded:
        selector, attr = _parse_selector_spec(expr)
        elements = [root] if not selector else root.select(selector)
        for el in elements:
            if isinstance(el, Tag):
                val = _extract_from_element(el, attr)
                if val is not None:
                    results.append(val)
    return results


class ConfigurableAdapter(BaseAdapter):
    """Declarative YAML CSS-selector adapter for scraping custom listing sites."""

    def __init__(self, config: dict[str, Any], source_path: str | None = None) -> None:
        self.config = config
        self.name = str(config.get("name") or "custom").strip()
        self.domains = [str(d).strip() for d in config.get("domains", []) if str(d).strip()]
        self.use_jsonld: bool = bool(config.get("use_jsonld", False))
        self.source_path = source_path
        self._jsonld_adapter = JsonLdAdapter(source_name=self.name)

    @classmethod
    def from_yaml(cls, path: str | Path) -> ConfigurableAdapter:
        """Load a ConfigurableAdapter from a YAML file path."""
        yaml_path = Path(path)
        with yaml_path.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        if not isinstance(data, dict):
            raise ValueError(f"Adapter YAML must contain a top-level mapping: {yaml_path}")
        if "name" not in data:
            data["name"] = yaml_path.stem
        return cls(data, source_path=str(yaml_path))

    @classmethod
    def from_dict(cls, config: dict[str, Any]) -> ConfigurableAdapter:
        """Construct a ConfigurableAdapter from a Python dictionary."""
        return cls(config)

    def _build_listing(
        self,
        root: Tag | BeautifulSoup,
        base_url: str,
        fields_cfg: dict[str, Any],
        extra_cfg: dict[str, Any] | None = None,
        spec_table_cfg: dict[str, Any] | None = None,
        fallback_url: str | None = None,
    ) -> PropertyListing | None:
        raw_url = _select_one(root, fields_cfg.get("url"))
        listing_url = urljoin(base_url, raw_url) if raw_url else (fallback_url or base_url)

        title = _select_one(root, fields_cfg.get("title"))
        description = _select_one(root, fields_cfg.get("description"))
        external_id = _select_one(root, fields_cfg.get("external_id"))

        raw_price = _select_one(root, fields_cfg.get("price"))
        default_currency = _select_one(root, fields_cfg.get("currency")) or "USD"
        price, currency = parse_price(raw_price, default_currency=default_currency)

        raw_acreage = _select_one(root, fields_cfg.get("acreage"))
        raw_lot_sqft = _select_one(root, fields_cfg.get("lot_sqft"))
        acreage, lot_sqft = (None, None)
        if raw_acreage:
            acreage, lot_sqft = parse_area(raw_acreage, default_unit="acres")
        if raw_lot_sqft:
            sq_acres, sq_ft = parse_area(raw_lot_sqft, default_unit="sqft")
            if lot_sqft is None:
                lot_sqft = sq_ft
            if acreage is None:
                acreage = sq_acres

        building_sqft = parse_number(_select_one(root, fields_cfg.get("building_sqft")))
        bedrooms = parse_int(_select_one(root, fields_cfg.get("bedrooms")))
        bathrooms = parse_number(_select_one(root, fields_cfg.get("bathrooms")))
        property_type = _select_one(root, fields_cfg.get("property_type"))

        raw_status = _select_one(root, fields_cfg.get("status"))
        status = ListingStatus(parse_status(raw_status)) if raw_status else ListingStatus.ACTIVE
        date_listed = parse_date(_select_one(root, fields_cfg.get("date_listed")))

        # Location: support single-line 'location' / 'full_address' or granular fields
        loc_kwargs: dict[str, Any] = {}
        raw_location = _select_one(root, fields_cfg.get("location") or fields_cfg.get("full_address"))
        if raw_location:
            loc_kwargs.update(parse_address(raw_location))

        for loc_key in ("address", "city", "county", "state", "postal_code", "country"):
            val = _select_one(root, fields_cfg.get(loc_key))
            if val:
                loc_kwargs[loc_key] = val

        lat = parse_number(_select_one(root, fields_cfg.get("latitude")))
        lon = parse_number(_select_one(root, fields_cfg.get("longitude")))
        if lat is None or lon is None:
            map_url = _select_one(root, fields_cfg.get("map_url"))
            if map_url:
                m_lat, m_lon = parse_coordinates_from_url(map_url)
                lat = lat if lat is not None else m_lat
                lon = lon if lon is not None else m_lon
        if lat is not None and -90.0 <= lat <= 90.0:
            loc_kwargs["latitude"] = lat
        if lon is not None and -180.0 <= lon <= 180.0:
            loc_kwargs["longitude"] = lon

        # Land & property details
        zoning = _select_one(root, fields_cfg.get("zoning"))
        parcel_number = _select_one(root, fields_cfg.get("parcel_number"))
        raw_taxes = _select_one(root, fields_cfg.get("annual_taxes"))
        annual_taxes, _ = parse_price(raw_taxes) if raw_taxes else (None, "USD")
        road_access = _select_one(root, fields_cfg.get("road_access"))

        utilities: list[str] = []
        if fields_cfg.get("utilities"):
            utilities = parse_utilities(_select_all(root, fields_cfg.get("utilities")))

        # Agent contact
        agent_profile = _select_one(root, fields_cfg.get("agent_profile_url"))
        agent = AgentInfo(
            name=_select_one(root, fields_cfg.get("agent_name")),
            brokerage=_select_one(root, fields_cfg.get("agent_brokerage")),
            phone=_select_one(root, fields_cfg.get("agent_phone")),
            email=_select_one(root, fields_cfg.get("agent_email")),
            profile_url=urljoin(base_url, agent_profile) if agent_profile else None,
        )

        # Images
        image_urls: list[str] = []
        img_spec = fields_cfg.get("image_urls") or fields_cfg.get("image_url")
        if img_spec:
            for raw_img in _select_all(root, img_spec):
                image_urls.append(urljoin(base_url, raw_img))

        # Arbitrary extra fields
        extra: dict[str, Any] = {}
        for extra_key, extra_sel in (extra_cfg or {}).items():
            val = _select_one(root, extra_sel)
            if val is not None:
                extra[extra_key] = val

        # Optional spec_table key-value extraction
        if spec_table_cfg:
            row_sel = spec_table_cfg.get("row_selector")
            key_sel = spec_table_cfg.get("key_selector")
            val_sel = spec_table_cfg.get("value_selector")
            if row_sel and key_sel and val_sel:
                for row in root.select(row_sel):
                    raw_k = _select_one(row, key_sel)
                    raw_v = _select_one(row, val_sel)
                    if not raw_k or not raw_v:
                        continue
                    norm_k = re.sub(r"[:\s]+$", "", raw_k).strip().lower()
                    mapped = _SPEC_KEY_MAP.get(norm_k)
                    if mapped == "zoning" and not zoning:
                        zoning = raw_v
                    elif mapped == "parcel_number" and not parcel_number:
                        parcel_number = raw_v
                    elif mapped == "annual_taxes" and annual_taxes is None:
                        annual_taxes, _ = parse_price(raw_v)
                    elif mapped == "utilities":
                        if norm_k in {"water", "electric", "electricity", "power", "sewer"}:
                            low_v = raw_v.lower()
                            if low_v not in {"no", "none", "n/a", "unavailable"}:
                                label = f"{raw_k.rstrip(':')}: {raw_v}" if low_v not in {"yes", "available"} else raw_k.rstrip(":")
                                utilities.append(label)
                        else:
                            utilities.extend(parse_utilities(raw_v))
                    elif mapped == "road_access" and not road_access:
                        road_access = raw_v
                    elif mapped == "county" and not loc_kwargs.get("county"):
                        loc_kwargs["county"] = raw_v
                    elif mapped == "external_id":
                        if not external_id:
                            external_id = raw_v
                        else:
                            extra.setdefault("mls_id", raw_v)
                    elif mapped == "acreage" and acreage is None:
                        acreage, spec_sqft = parse_area(raw_v, default_unit="acres")
                        if lot_sqft is None:
                            lot_sqft = spec_sqft
                    elif mapped == "property_type" and not property_type:
                        property_type = raw_v
                    elif mapped == "status" and not raw_status:
                        parsed_st = parse_status(raw_v)
                        if parsed_st != "unknown":
                            status = ListingStatus(parsed_st)
                    else:
                        extra[norm_k.replace(" ", "_")] = raw_v

        if not title and price is None and acreage is None and not raw_url and not description:
            return None

        return PropertyListing(
            source=self.name,
            external_id=external_id,
            url=listing_url,
            title=title,
            description=description,
            status=status,
            date_listed=date_listed,
            price=price,
            currency=currency,
            acreage=acreage,
            lot_sqft=lot_sqft,
            building_sqft=building_sqft,
            bedrooms=bedrooms,
            bathrooms=bathrooms,
            property_type=property_type,
            location=Location(**loc_kwargs),
            zoning=zoning,
            parcel_number=parcel_number,
            annual_taxes=annual_taxes,
            utilities=utilities,
            road_access=road_access,
            agent=agent,
            image_urls=image_urls,
            extra=extra,
        )

    def parse_search_page(self, html: str, url: str) -> tuple[list[PropertyListing], str | None]:
        soup = BeautifulSoup(html, "lxml")
        search_cfg = self.config.get("search") or {}
        card_selector = search_cfg.get("card_selector")
        fields_cfg = search_cfg.get("fields") or {}
        extra_cfg = search_cfg.get("extra") or {}

        listings: list[PropertyListing] = []
        if card_selector:
            for card in soup.select(card_selector):
                listing = self._build_listing(
                    card,
                    base_url=url,
                    fields_cfg=fields_cfg,
                    extra_cfg=extra_cfg,
                )
                if listing is not None:
                    listings.append(listing)

        next_page: str | None = None
        next_sel = search_cfg.get("next_page_selector")
        if next_sel:
            raw_next = _select_one(soup, next_sel)
            if raw_next:
                next_page = urljoin(url, raw_next)

        if self.use_jsonld and not listings:
            jsonld_listings, jsonld_next = self._jsonld_adapter.parse_search_page(html, url)
            listings = jsonld_listings
            next_page = next_page or jsonld_next

        return listings, next_page

    def parse_detail_page(self, html: str, url: str) -> PropertyListing | None:
        soup = BeautifulSoup(html, "lxml")
        detail_cfg = self.config.get("detail") or {}
        fields_cfg = detail_cfg.get("fields") or {}
        extra_cfg = detail_cfg.get("extra") or {}
        spec_table_cfg = detail_cfg.get("spec_table")

        css_listing = self._build_listing(
            soup,
            base_url=url,
            fields_cfg=fields_cfg,
            extra_cfg=extra_cfg,
            spec_table_cfg=spec_table_cfg,
            fallback_url=url,
        )

        if self.use_jsonld:
            jsonld_listing = self._jsonld_adapter.parse_detail_page(html, url)
            if css_listing and jsonld_listing:
                # CSS selectors take precedence over JSON-LD fallback
                return self.merge_listings(jsonld_listing, css_listing)
            return css_listing or jsonld_listing

        return css_listing
