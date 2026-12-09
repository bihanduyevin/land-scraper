"""Parsing and normalization utilities for land and real estate data."""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

SQFT_PER_ACRE: float = 43_560.0
ACRES_PER_HECTARE: float = 2.471053814671653
SQFT_PER_SQM: float = 10.763910416709722
ACRES_PER_SQM: float = SQFT_PER_SQM / SQFT_PER_ACRE
ACRES_PER_SQ_MILE: float = 640.0

TRACKING_PARAMS: frozenset[str] = frozenset(
    {
        "fbclid",
        "gclid",
        "gbraid",
        "wbraid",
        "msclkid",
        "mc_cid",
        "mc_eid",
        "yclid",
        "igshid",
        "_hsenc",
        "_hsmi",
        "ref_src",
    }
)

US_STATES: dict[str, str] = {
    "alabama": "AL",
    "alaska": "AK",
    "arizona": "AZ",
    "arkansas": "AR",
    "california": "CA",
    "colorado": "CO",
    "connecticut": "CT",
    "delaware": "DE",
    "district of columbia": "DC",
    "florida": "FL",
    "georgia": "GA",
    "hawaii": "HI",
    "idaho": "ID",
    "illinois": "IL",
    "indiana": "IN",
    "iowa": "IA",
    "kansas": "KS",
    "kentucky": "KY",
    "louisiana": "LA",
    "maine": "ME",
    "maryland": "MD",
    "massachusetts": "MA",
    "michigan": "MI",
    "minnesota": "MN",
    "mississippi": "MS",
    "missouri": "MO",
    "montana": "MT",
    "nebraska": "NE",
    "nevada": "NV",
    "new hampshire": "NH",
    "new jersey": "NJ",
    "new mexico": "NM",
    "new york": "NY",
    "north carolina": "NC",
    "north dakota": "ND",
    "ohio": "OH",
    "oklahoma": "OK",
    "oregon": "OR",
    "pennsylvania": "PA",
    "rhode island": "RI",
    "south carolina": "SC",
    "south dakota": "SD",
    "tennessee": "TN",
    "texas": "TX",
    "utah": "UT",
    "vermont": "VT",
    "virginia": "VA",
    "washington": "WA",
    "west virginia": "WV",
    "wisconsin": "WI",
    "wyoming": "WY",
}

US_STATE_CODES: frozenset[str] = frozenset(US_STATES.values())

_CURRENCY_PREFIX_MAP: list[tuple[str, str]] = [
    ("CA$", "CAD"),
    ("C$", "CAD"),
    ("CAD", "CAD"),
    ("AU$", "AUD"),
    ("A$", "AUD"),
    ("AUD", "AUD"),
    ("USD", "USD"),
    ("US$", "USD"),
    ("EUR", "EUR"),
    ("GBP", "GBP"),
    ("JPY", "JPY"),
    ("€", "EUR"),
    ("£", "GBP"),
    ("¥", "JPY"),
    ("$", "USD"),
]

_PRICE_RE = re.compile(
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"\s*(?P<suffix>billion|bn|b|million|mn|m|thousand|k)?\b",
    re.IGNORECASE,
)

_AREA_RE = re.compile(
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?:\s*\+/-|\s*±)?"
    r"(?:\s*(?P<unit>"
    r"acres?|ac\.?"
    r"|hectares?|ha\.?"
    r"|sq\.?\s*(?:ft\.?|feet|foot)|square\s*(?:feet|foot|ft\.?)|sqft|sf"
    r"|sq\.?\s*(?:m\.?|meters?|metres?)|square\s*(?:meters?|metres?)|sqm|m2|m²"
    r"|sq\.?\s*(?:mi\.?|miles?)|square\s*miles?"
    r")(?![A-Za-z0-9_]))?",
    re.IGNORECASE,
)

_COORD_PATTERNS: list[re.Pattern[str]] = [
    # Google Maps @lat,lng,zoom
    re.compile(r"@(-?\d{1,2}\.\d+),\s*(-?\d{1,3}\.\d+)"),
    # Google Maps /place/lat,lng
    re.compile(r"/place/(-?\d{1,2}\.\d+),\s*(-?\d{1,3}\.\d+)"),
    # Google Maps !3d<lat>!4d<lng>
    re.compile(r"!3d(-?\d{1,2}\.\d+)!4d(-?\d{1,3}\.\d+)"),
    # Query params: q=, query=, ll=, destination=, center=, sll=
    re.compile(
        r"[?&](?:q|query|ll|sll|center|destination)="
        r"(?:loc:)?(-?\d{1,2}\.\d+)(?:%2C|,)\s*(-?\d{1,3}\.\d+)",
        re.IGNORECASE,
    ),
]


def clean_text(raw: Any) -> str | None:
    """Collapse internal whitespace and return None for blank strings."""
    if raw is None:
        return None
    text = re.sub(r"\s+", " ", str(raw)).strip()
    return text or None


def normalize_state(raw: str | None) -> str | None:
    """Normalize a US state name or abbreviation to uppercase 2-letter code."""
    text = clean_text(raw)
    if not text:
        return None
    upper = text.upper()
    if upper in US_STATE_CODES:
        return upper
    lower = text.lower().rstrip(".")
    if lower in US_STATES:
        return US_STATES[lower]
    return text


def parse_price(raw: str | int | float | None, default_currency: str = "USD") -> tuple[float | None, str]:
    """Parse human-formatted price strings into (amount, currency_code).

    Supports forms like '$385,000', '$1.25M', '450k', '€320,000', '£250,000',
    'CAD 520,000', or numeric values. Returns (None, default_currency) when no
    numeric price can be extracted (e.g. 'Call for Price', 'TBD').
    """
    if raw is None:
        return None, default_currency
    if isinstance(raw, bool):
        return None, default_currency
    if isinstance(raw, (int, float)):
        if math.isnan(raw) or math.isinf(raw) or raw < 0:
            return None, default_currency
        return round(float(raw), 2), default_currency

    text = clean_text(raw)
    if not text:
        return None, default_currency

    currency = default_currency
    upper_text = text.upper()
    for token, code in _CURRENCY_PREFIX_MAP:
        if token.isalpha():
            if re.search(rf"\b{re.escape(token)}\b", upper_text):
                currency = code
                break
        elif token in text:
            currency = code
            break

    # Reject non-price phrases that have no digits
    match = _PRICE_RE.search(text)
    if not match:
        return None, currency

    num_str = match.group("num").replace(",", "")
    try:
        value = float(num_str)
    except ValueError:
        return None, currency

    suffix = (match.group("suffix") or "").lower()
    if suffix in {"k", "thousand"}:
        value *= 1_000.0
    elif suffix in {"m", "mn", "million"}:
        value *= 1_000_000.0
    elif suffix in {"b", "bn", "billion"}:
        value *= 1_000_000_000.0

    return round(value, 2), currency


def parse_area(raw: str | int | float | None, default_unit: str = "acres") -> tuple[float | None, float | None]:
    """Parse land area into (acreage, lot_sqft).

    Supports acres, sq ft, hectares, sq meters, and sq miles.
    Bare numbers are interpreted according to `default_unit` ('acres' or 'sqft').
    """
    if raw is None or isinstance(raw, bool):
        return None, None

    if isinstance(raw, (int, float)):
        if math.isnan(raw) or math.isinf(raw) or raw <= 0:
            return None, None
        if default_unit == "sqft":
            sqft = float(raw)
            return round(sqft / SQFT_PER_ACRE, 6), round(sqft, 2)
        acres = float(raw)
        return round(acres, 6), round(acres * SQFT_PER_ACRE, 2)

    text = clean_text(raw)
    if not text:
        return None, None

    match = _AREA_RE.search(text)
    if not match:
        return None, None

    num_str = match.group("num").replace(",", "")
    try:
        value = float(num_str)
    except ValueError:
        return None, None
    if value <= 0:
        return None, None

    unit_raw = (match.group("unit") or "").lower().strip().rstrip(".")
    unit_compact = re.sub(r"\s+", "", unit_raw)

    if not unit_compact:
        if default_unit == "sqft":
            return round(value / SQFT_PER_ACRE, 6), round(value, 2)
        return round(value, 6), round(value * SQFT_PER_ACRE, 2)

    if unit_compact in {"acre", "acres", "ac"}:
        acres = value
        sqft = value * SQFT_PER_ACRE
    elif unit_compact in {"hectare", "hectares", "ha"}:
        acres = value * ACRES_PER_HECTARE
        sqft = acres * SQFT_PER_ACRE
    elif any(
        tok in unit_compact
        for tok in ("sqft", "sqfoot", "sqfeet", "squarefeet", "squarefoot", "squareft")
    ) or unit_compact == "sf":
        sqft = value
        acres = value / SQFT_PER_ACRE
    elif any(
        tok in unit_compact
        for tok in ("sqm", "sqmeter", "sqmetre", "squaremeter", "squaremetre", "m2", "m²")
    ):
        sqft = value * SQFT_PER_SQM
        acres = value * ACRES_PER_SQM
    elif any(tok in unit_compact for tok in ("sqmi", "sqmile", "squaremile")):
        acres = value * ACRES_PER_SQ_MILE
        sqft = acres * SQFT_PER_ACRE
    else:
        acres = value
        sqft = value * SQFT_PER_ACRE

    return round(acres, 6), round(sqft, 2)


def parse_acreage(raw: str | int | float | None) -> float | None:
    """Parse an area value into acres."""
    acres, _ = parse_area(raw, default_unit="acres")
    return acres


def parse_number(raw: str | int | float | None) -> float | None:
    """Extract the first numeric value from text (e.g. '2,450 sq ft', '2.5 baths')."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        if math.isnan(raw) or math.isinf(raw):
            return None
        return float(raw)
    text = clean_text(raw)
    if not text:
        return None
    match = re.search(r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?", text)
    if not match:
        return None
    try:
        return float(match.group(0).replace(",", ""))
    except ValueError:
        return None


def parse_int(raw: str | int | float | None) -> int | None:
    """Extract an integer count from text (e.g. '3 Beds' -> 3)."""
    val = parse_number(raw)
    if val is None:
        return None
    return int(round(val))


def parse_address(raw: str | None) -> dict[str, str | None]:
    """Parse a single-line US address into structured components.

    Handles formats such as:
    - '1234 Oak Ridge Rd, Austin, TX 78701'
    - '0 County Road 42, Bozeman, MT 59715-1234'
    - 'Austin, TX 78701'
    - 'Travis County, TX'
    - 'Bozeman, Montana'
    - '123 Main St, Suite 4, Denver, CO 80202, USA'
    """
    result: dict[str, str | None] = {
        "address": None,
        "city": None,
        "county": None,
        "state": None,
        "postal_code": None,
        "country": "US",
    }
    text = clean_text(raw)
    if not text:
        return result

    parts = [p.strip() for p in text.split(",") if p.strip()]
    if not parts:
        return result

    # Strip trailing country token if US
    if len(parts) >= 2 and parts[-1].upper() in {"US", "USA", "UNITED STATES", "UNITED STATES OF AMERICA"}:
        result["country"] = "US"
        parts.pop()

    # Check if final segment is a standalone ZIP code (e.g. 'Austin, TX, 78701')
    if len(parts) >= 2 and re.fullmatch(r"\d{5}(?:-\d{4})?", parts[-1]):
        result["postal_code"] = parts.pop()

    # Parse last segment for State + optional ZIP
    if parts:
        last = parts[-1]
        state_zip = re.fullmatch(
            r"(?P<state>[A-Za-z][A-Za-z\s\.]+?)(?:\s+(?P<zip>\d{5}(?:-\d{4})?))?",
            last,
        )
        if state_zip:
            candidate_state = state_zip.group("state").strip()
            normalized = normalize_state(candidate_state)
            if normalized in US_STATE_CODES:
                result["state"] = normalized
                if state_zip.group("zip"):
                    result["postal_code"] = state_zip.group("zip")
                parts.pop()

    # Remaining parts: could be [street, ..., city] or [city/county]
    if len(parts) == 1:
        part = parts[0]
        if re.search(r"\b(?:county|parish|borough)\b", part, re.IGNORECASE):
            result["county"] = part
        elif result["state"] or result["postal_code"]:
            result["city"] = part
        else:
            result["address"] = part
    elif len(parts) >= 2:
        last_place = parts[-1]
        if re.search(r"\b(?:county|parish|borough)\b", last_place, re.IGNORECASE):
            result["county"] = last_place
            if len(parts) >= 3:
                result["city"] = parts[-2]
                result["address"] = ", ".join(parts[:-2])
            else:
                result["address"] = parts[0]
        else:
            result["city"] = last_place
            result["address"] = ", ".join(parts[:-1])

    return result


def parse_coordinates_from_url(url: str | None) -> tuple[float | None, float | None]:
    """Extract (latitude, longitude) from a Google Maps or geo URL."""
    if not url:
        return None, None
    for pattern in _COORD_PATTERNS:
        match = pattern.search(url)
        if match:
            try:
                lat = float(match.group(1))
                lon = float(match.group(2))
            except ValueError:
                continue
            if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                return lat, lon
    return None, None


def canonicalize_url(url: str) -> str:
    """Normalize a URL by stripping fragments and tracking query parameters."""
    text = url.strip()
    if not text:
        return ""
    parsed = urlsplit(text)
    scheme = (parsed.scheme or "https").lower()
    hostname = (parsed.hostname or "").lower()
    port = parsed.port

    netloc = hostname
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        netloc = f"{hostname}:{port}"

    path = parsed.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")

    filtered_params = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in TRACKING_PARAMS
    ]
    filtered_params.sort(key=lambda item: (item[0], item[1]))
    query = urlencode(filtered_params, doseq=True)

    return urlunsplit((scheme, netloc, path, query, ""))


def parse_status(raw: str | None) -> str:
    """Normalize listing status string to a canonical ListingStatus value."""
    text = clean_text(raw)
    if not text:
        return "unknown"
    lower = text.lower()
    if any(tok in lower for tok in ("sold", "closed")):
        return "sold"
    if any(tok in lower for tok in ("pending", "under contract", "contingent", "escrow")):
        return "pending"
    if "auction" in lower:
        return "auction"
    if any(tok in lower for tok in ("off market", "off-market", "withdrawn", "expired", "inactive", "unavailable")):
        return "off_market"
    if any(tok in lower for tok in ("active", "for sale", "available", "instock", "in stock", "new")):
        return "active"
    return "unknown"


def parse_utilities(raw: str | list[str] | tuple[str, ...] | None) -> list[str]:
    """Split, clean, and case-insensitively deduplicate utility strings."""
    if raw is None:
        return []
    items: list[str] = []
    if isinstance(raw, str):
        items = re.split(r"[,;|•\n]+", raw)
    else:
        for entry in raw:
            if entry is not None:
                items.extend(re.split(r"[,;|•\n]+", str(entry)))

    seen: set[str] = set()
    cleaned: list[str] = []
    for item in items:
        val = clean_text(item)
        if not val:
            continue
        low = val.lower()
        if low in {"none", "n/a", "na", "unknown", "-", "--"}:
            continue
        if low not in seen:
            seen.add(low)
            cleaned.append(val)
    return cleaned


def parse_date(raw: str | datetime | None) -> datetime | None:
    """Parse common ISO or human date strings into timezone-aware UTC datetimes."""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    text = clean_text(raw)
    if not text:
        return None

    # Try ISO 8601 directly
    iso_candidate = text.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(iso_candidate)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        pass

    formats = (
        "%Y-%m-%d",
        "%m/%d/%Y",
        "%m-%d-%Y",
        "%B %d, %Y",
        "%b %d, %Y",
        "%d %B %Y",
        "%d %b %Y",
    )
    for fmt in formats:
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None
