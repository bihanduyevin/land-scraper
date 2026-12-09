"""Universal Schema.org JSON-LD and OpenGraph fallback adapter."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from land_scraper.adapters.base import BaseAdapter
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
)

LISTING_SCHEMA_TYPES: frozenset[str] = frozenset(
    {
        "RealEstateListing",
        "SingleFamilyResidence",
        "Residence",
        "House",
        "Apartment",
        "Landform",
        "Place",
        "Product",
        "Offer",
        "Accommodation",
    }
)


def _types_of(node: dict[str, Any]) -> set[str]:
    raw = node.get("@type")
    if isinstance(raw, str):
        return {raw}
    if isinstance(raw, list):
        return {str(t) for t in raw}
    return set()


def _flatten_jsonld(data: Any) -> list[dict[str, Any]]:
    """Flatten JSON-LD payloads including lists and @graph containers."""
    nodes: list[dict[str, Any]] = []
    if isinstance(data, list):
        for item in data:
            nodes.extend(_flatten_jsonld(item))
    elif isinstance(data, dict):
        if "@graph" in data and isinstance(data["@graph"], list):
            for item in data["@graph"]:
                nodes.extend(_flatten_jsonld(item))
        nodes.append(data)
    return nodes


def _extract_images(raw: Any, base_url: str) -> list[str]:
    urls: list[str] = []
    if isinstance(raw, str):
        urls.append(urljoin(base_url, raw.strip()))
    elif isinstance(raw, dict):
        candidate = raw.get("url") or raw.get("contentUrl")
        if isinstance(candidate, str) and candidate.strip():
            urls.append(urljoin(base_url, candidate.strip()))
    elif isinstance(raw, list):
        for item in raw:
            urls.extend(_extract_images(item, base_url))
    return urls


def _extract_quantitative(raw: Any) -> str | float | None:
    if isinstance(raw, (int, float)):
        return float(raw)
    if isinstance(raw, str):
        return raw
    if isinstance(raw, dict):
        val = raw.get("value")
        unit = raw.get("unitText") or raw.get("unitCode") or ""
        if val is not None:
            return f"{val} {unit}".strip()
    return None


def _source_from_url(url: str) -> str:
    host = (urlsplit(url).hostname or "jsonld").lower()
    if host.startswith("www."):
        host = host[4:]
    return host or "jsonld"


class JsonLdAdapter(BaseAdapter):
    """Universal adapter extracting Schema.org JSON-LD with OpenGraph fallback."""

    name: str = "jsonld"
    domains: list[str] = []

    def __init__(self, source_name: str | None = None) -> None:
        self._source_name = source_name

    def _extract_jsonld_nodes(self, soup: BeautifulSoup) -> list[dict[str, Any]]:
        nodes: list[dict[str, Any]] = []
        for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
            raw_text = script.string or script.get_text()
            if not raw_text or not raw_text.strip():
                continue
            try:
                parsed = json.loads(raw_text)
            except json.JSONDecodeError:
                continue
            nodes.extend(_flatten_jsonld(parsed))
        return nodes

    def _extract_og_metadata(self, soup: BeautifulSoup, url: str) -> dict[str, Any]:
        meta: dict[str, Any] = {}
        for tag in soup.find_all("meta"):
            key = tag.get("property") or tag.get("name")
            content = tag.get("content")
            if not key or not content:
                continue
            k = str(key).lower().strip()
            v = clean_text(content)
            if not v:
                continue
            if k == "og:image":
                meta.setdefault("images", []).append(urljoin(url, v))
            elif k not in meta:
                meta[k] = v

        if "og:title" not in meta and soup.title and soup.title.string:
            meta["og:title"] = clean_text(soup.title.string)

        # Look for Google Maps link coordinates in HTML
        for anchor in soup.find_all("a", href=True):
            href = str(anchor["href"])
            if "google.com/maps" in href or "maps.google." in href:
                lat, lon = parse_coordinates_from_url(href)
                if lat is not None and lon is not None:
                    meta["latitude"] = lat
                    meta["longitude"] = lon
                    break
        return meta

    def _node_to_listing(
        self,
        node: dict[str, Any],
        page_url: str,
        og_meta: dict[str, Any] | None = None,
    ) -> PropertyListing | None:
        og = og_meta or {}
        node_url = node.get("url") or node.get("@id") or og.get("og:url") or page_url
        if isinstance(node_url, str):
            listing_url = urljoin(page_url, node_url)
        else:
            listing_url = page_url

        source = self._source_name or _source_from_url(listing_url)

        # Unwrap nested mainEntity / itemOffered if present
        item = node.get("itemOffered") if isinstance(node.get("itemOffered"), dict) else {}
        main_entity = node.get("mainEntity") if isinstance(node.get("mainEntity"), dict) else {}
        primary = item or main_entity or {}

        title = (
            clean_text(node.get("name"))
            or clean_text(primary.get("name"))
            or clean_text(og.get("og:title"))
        )
        description = (
            clean_text(node.get("description"))
            or clean_text(primary.get("description"))
            or clean_text(og.get("og:description"))
            or clean_text(og.get("description"))
        )

        # Offers / pricing
        offers = node.get("offers")
        if isinstance(offers, list) and offers:
            offer = offers[0] if isinstance(offers[0], dict) else {}
        elif isinstance(offers, dict):
            offer = offers
        else:
            offer = node if "Offer" in _types_of(node) else {}

        raw_price = (
            offer.get("price")
            or (offer.get("priceSpecification", {}) or {}).get("price")
            or node.get("price")
            or og.get("product:price:amount")
            or og.get("og:price:amount")
        )
        default_currency = (
            clean_text(offer.get("priceCurrency"))
            or clean_text(og.get("product:price:currency"))
            or clean_text(og.get("og:price:currency"))
            or "USD"
        )
        price, currency = parse_price(raw_price, default_currency=default_currency)

        availability = offer.get("availability") or node.get("availability")
        status_str = parse_status(str(availability).split("/")[-1] if availability else None)
        status = ListingStatus(status_str if status_str != "unknown" else "active")

        external_id = (
            clean_text(node.get("sku"))
            or clean_text(node.get("mlsId"))
            or clean_text(node.get("identifier"))
            or clean_text(offer.get("sku"))
        )
        if isinstance(node.get("identifier"), dict):
            external_id = clean_text(node["identifier"].get("value"))

        date_listed = parse_date(
            node.get("datePosted") or offer.get("validFrom") or node.get("datePublished")
        )

        # Sizing
        raw_lot = _extract_quantitative(node.get("lotSize") or primary.get("lotSize"))
        acreage, lot_sqft = parse_area(raw_lot, default_unit="acres") if raw_lot else (None, None)

        raw_floor = _extract_quantitative(node.get("floorSize") or primary.get("floorSize"))
        building_sqft = parse_number(raw_floor) if raw_floor else None

        bedrooms = parse_int(
            node.get("numberOfBedrooms")
            or primary.get("numberOfBedrooms")
            or node.get("numberOfRooms")
            or primary.get("numberOfRooms")
        )
        bathrooms = parse_number(
            node.get("numberOfBathroomsTotal")
            or primary.get("numberOfBathroomsTotal")
            or node.get("numberOfFullBathrooms")
        )

        # Property type
        node_types = _types_of(primary) or _types_of(node)
        property_type = clean_text(node.get("category"))
        if not property_type and node_types:
            preferred = [t for t in sorted(node_types) if t not in {"Offer", "Product", "Thing"}]
            property_type = preferred[0] if preferred else None

        # Location (PostalAddress + GeoCoordinates + OG fallback)
        addr_node = node.get("address") or primary.get("address")
        loc_kwargs: dict[str, Any] = {}
        if isinstance(addr_node, str):
            loc_kwargs.update(parse_address(addr_node))
        elif isinstance(addr_node, dict):
            loc_kwargs["address"] = clean_text(addr_node.get("streetAddress"))
            loc_kwargs["city"] = clean_text(addr_node.get("addressLocality"))
            loc_kwargs["state"] = clean_text(addr_node.get("addressRegion"))
            loc_kwargs["postal_code"] = clean_text(addr_node.get("postalCode"))
            country_raw = addr_node.get("addressCountry")
            if isinstance(country_raw, dict):
                country_raw = country_raw.get("name")
            if country_raw:
                loc_kwargs["country"] = str(country_raw)

        if not loc_kwargs.get("city") and og.get("og:locality"):
            loc_kwargs["city"] = og["og:locality"]
        if not loc_kwargs.get("state") and og.get("og:region"):
            loc_kwargs["state"] = og["og:region"]
        if not loc_kwargs.get("postal_code") and og.get("og:postal-code"):
            loc_kwargs["postal_code"] = og["og:postal-code"]

        geo_node = node.get("geo") or primary.get("geo")
        if isinstance(geo_node, dict):
            lat = parse_number(geo_node.get("latitude"))
            lon = parse_number(geo_node.get("longitude"))
            if lat is not None and -90.0 <= lat <= 90.0:
                loc_kwargs["latitude"] = lat
            if lon is not None and -180.0 <= lon <= 180.0:
                loc_kwargs["longitude"] = lon
        elif "latitude" in og and "longitude" in og:
            loc_kwargs["latitude"] = og["latitude"]
            loc_kwargs["longitude"] = og["longitude"]

        # Seller / Agent
        seller = offer.get("seller") or node.get("broker") or node.get("agent") or node.get("seller")
        agent = AgentInfo()
        if isinstance(seller, dict):
            brokerage = None
            parent_org = seller.get("worksFor") or seller.get("memberOf")
            if isinstance(parent_org, dict):
                brokerage = clean_text(parent_org.get("name"))
            elif isinstance(parent_org, str):
                brokerage = clean_text(parent_org)
            agent = AgentInfo(
                name=clean_text(seller.get("name")),
                brokerage=brokerage,
                phone=clean_text(seller.get("telephone")),
                email=clean_text(seller.get("email")),
                profile_url=urljoin(page_url, seller["url"]) if isinstance(seller.get("url"), str) else None,
            )

        images = _extract_images(node.get("image") or primary.get("image"), page_url)
        images.extend(og.get("images", []))

        if not title and price is None and acreage is None and not description:
            return None

        return PropertyListing(
            source=source,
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
            agent=agent,
            image_urls=images,
        )

    def _find_next_page(self, soup: BeautifulSoup, url: str) -> str | None:
        link_next = soup.find("link", rel="next", href=True)
        if link_next:
            return urljoin(url, str(link_next["href"]))
        a_next = soup.find("a", rel="next", href=True)
        if a_next:
            return urljoin(url, str(a_next["href"]))
        return None

    def parse_search_page(self, html: str, url: str) -> tuple[list[PropertyListing], str | None]:
        soup = BeautifulSoup(html, "lxml")
        nodes = self._extract_jsonld_nodes(soup)
        next_url = self._find_next_page(soup, url)

        listings: list[PropertyListing] = []
        seen_keys: set[str] = set()

        # First look for ItemList entries
        for node in nodes:
            if "ItemList" in _types_of(node):
                elements = node.get("itemListElement") or []
                if isinstance(elements, dict):
                    elements = [elements]
                for el in elements:
                    if not isinstance(el, dict):
                        continue
                    candidate = el.get("item") if isinstance(el.get("item"), dict) else el
                    if isinstance(candidate, dict):
                        listing = self._node_to_listing(candidate, url)
                        if listing and listing.dedup_key not in seen_keys:
                            seen_keys.add(listing.dedup_key)
                            listings.append(listing)

        # Next check top-level listing nodes
        if not listings:
            for node in nodes:
                if _types_of(node) & LISTING_SCHEMA_TYPES:
                    listing = self._node_to_listing(node, url)
                    if listing and listing.dedup_key not in seen_keys:
                        seen_keys.add(listing.dedup_key)
                        listings.append(listing)

        # OpenGraph fallback if nothing structured found
        if not listings:
            detail = self.parse_detail_page(html, url)
            if detail:
                listings.append(detail)

        return listings, next_url

    def parse_detail_page(self, html: str, url: str) -> PropertyListing | None:
        soup = BeautifulSoup(html, "lxml")
        nodes = self._extract_jsonld_nodes(soup)
        og_meta = self._extract_og_metadata(soup, url)

        # Prefer RealEstateListing / Residence / Offer / Place / Product nodes
        for preferred_type in (
            "RealEstateListing",
            "SingleFamilyResidence",
            "Residence",
            "House",
            "Landform",
            "Place",
            "Product",
            "Offer",
        ):
            for node in nodes:
                if preferred_type in _types_of(node):
                    listing = self._node_to_listing(node, url, og_meta=og_meta)
                    if listing:
                        return listing

        # Pure OpenGraph fallback
        if og_meta.get("og:title") or og_meta.get("product:price:amount") or og_meta.get("og:description"):
            return self._node_to_listing({}, url, og_meta=og_meta)

        return None
