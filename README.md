<div align="center">

# 🌾 land-scraper

**A modular, polite Python web scraper for land & real estate listings**  
*Pluggable YAML & Schema.org JSON-LD adapters · Dual `httpx` / Playwright fetcher · SQLite deduplication & price-history tracking · Rich CLI*

[![CI](https://github.com/bihanduyevin/land-scraper/actions/workflows/ci.yml/badge.svg)](https://github.com/bihanduyevin/land-scraper/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![Powered by httpx & Playwright](https://img.shields.io/badge/fetcher-httpx%20%2B%20Playwright-2EAD33?logo=playwright&logoColor=white)](https://playwright.dev/python/)
[![Storage: SQLite + CSV/JSON](https://img.shields.io/badge/storage-SQLite%20%7C%20CSV%20%7C%20JSONL-003B57?logo=sqlite&logoColor=white)](https://www.sqlite.org/)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](https://github.com/bihanduyevin/land-scraper/pulls)

[Architecture](#-architecture--data-flow) ·
[Quick Start](#-quick-start--setup) ·
[CLI Cookbook](#-cli-command-cookbook) ·
[Add a Site](#-add-any-new-website-in-2-minutes) ·
[Data Schema](#-extracted-data-schema-reference) ·
[Collaborate](#-colleague-collaboration-guide) ·
[Ethical Policy](#-responsible--ethical-scraping-policy)

</div>

---

## ✨ Why `land-scraper`?

- **Normalized Real Estate Schema:** Parses messy prices (`$385,000`, `$1.25M`, `450k`, `€320,000`), auto-converts areas across acres, sq ft, hectares, and m², keeps `acreage` ↔ `lot_sqft` synced, computes `price_per_acre`, parses US addresses, and extracts coordinates from Google Maps URLs.
- **Zero-Code Site Onboarding:** Add new listing websites by dropping a declarative YAML recipe into `adapters/` — complete with `selector::attr(name)` extraction, key-value `spec_table` auto-mapping, and optional Schema.org JSON-LD + OpenGraph enrichment.
- **Dual-Mode Polite Fetcher:** Fast async `httpx` for static/SSR pages and headless Chromium via `playwright` for JavaScript-rendered apps — with per-origin `robots.txt` caching, per-domain rate limiting + jitter, `Retry-After`-aware exponential backoff, and clean `BotChallengeError` detection.
- **Built-In Price History & Analytics:** Every scrape upserts into an indexed SQLite database, automatically records price changes across runs, and exports filtered subsets to `.csv`, `.json`, or `.jsonl`.

---

## 🗺️ Architecture & Data Flow

```mermaid
flowchart LR
    Seeds["Seed URLs<br/>(Search or Direct)"] --> Fetcher["PageFetcher<br/>(httpx / Playwright + robots.txt)"]
    Fetcher --> Registry["Adapter Registry<br/>(YAML CSS / JSON-LD / Custom Python)"]
    Registry --> Engine["ScrapeEngine<br/>(Pagination + Detail Enrichment)"]
    Engine --> Storage["SQLite Storage<br/>(Dedup + Price History)"]
    Storage --> Outputs["Outputs<br/>(Rich CLI / CSV / JSON / JSONL)"]
```

---

## 🚀 Quick Start & Setup

<details open>
<summary><strong>1. Installation & Environment Setup (macOS / Linux vs Windows PowerShell)</strong></summary>

### macOS / Linux (`bash` / `zsh`)

```bash
git clone https://github.com/bihanduyevin/land-scraper.git
cd land-scraper

python3.11 -m venv .venv
source .venv/bin/activate

# Core + Playwright browser backend + pytest dev tools
pip install -e ".[browser,dev]"

# Optional: download Chromium binary for --mode playwright
playwright install chromium

# Verify installation
land-scraper --help
land-scraper adapters
```

### Windows (PowerShell)

```powershell
git clone https://github.com/bihanduyevin/land-scraper.git
cd land-scraper

python -m venv .venv
.\.venv\Scripts\Activate.ps1

# Core + Playwright browser backend + pytest dev tools
pip install -e ".[browser,dev]"

# Optional: download Chromium binary for --mode playwright
playwright install chromium

# Verify installation (or use `python -m land_scraper` if script shims are restricted)
land-scraper --help
python -m land_scraper adapters
```

</details>

---

## 📖 CLI Command Cookbook

<details>
<summary><strong>2. Complete CLI Command Cookbook (Scrape, Filter, Track Prices & Export)</strong></summary>

### Scrape a Static / SSR Search Page (Auto-Resolved Adapter)

```bash
land-scraper scrape "https://exampleland.test/search?state=TX" \
  --max-pages 5 \
  --delay 1.5 \
  --jitter 0.5 \
  --db data/listings.db \
  --export-csv data/tx_land.csv
```

### Scrape a JavaScript-Rendered Site with Playwright

```bash
land-scraper scrape "https://js-land-portal.example/search" \
  --mode playwright \
  --wait-for "article.listing-card" \
  --scroll \
  --max-pages 3 \
  --site-config adapters/example_land.yaml
```

### Scrape Direct Listing Detail URLs (JSON-LD Universal Fallback)

```bash
land-scraper scrape \
  "https://brokerage.example/listings/12-acre-creek" \
  "https://brokerage.example/listings/40-acre-timber" \
  --direct \
  --adapter jsonld \
  --export-json data/shortlist.json
```

### Fast Card-Only Crawl (Skip Detail Pages + Cap Results)

```bash
land-scraper scrape "https://exampleland.test/search" \
  --no-details \
  --max-listings 25 \
  --proxy "http://proxy.internal:8080"
```

### Query & Filter Stored Listings

```bash
# Texas ranches between $150k and $500k with at least 10 acres, sorted by lowest $/acre
land-scraper list \
  --state TX \
  --min-price 150000 \
  --max-price 500000 \
  --min-acres 10 \
  --status active \
  --sort ppa_asc \
  --limit 20

# Free-text search across title, description, address, county, and APN
land-scraper list --county Travis --search "creek"
```

### Portfolio Stats & Price-Drop History

```bash
# Aggregate price ranges, avg $/acre, and breakdowns by source & state
land-scraper stats --db data/listings.db

# Inspect chronological price changes for a specific listing
land-scraper history "example_land:id:EX-101" --db data/listings.db
```

### Export Filtered Slices (`.csv`, `.json`, `.jsonl`)

```bash
land-scraper export reports/montana_timber.csv --state MT --type Timber --sort acres_desc
land-scraper export reports/all_active.jsonl --status active --limit 500
```

</details>

---

## 🧩 Add Any New Website in 2 Minutes

<details>
<summary><strong>3. Declarative YAML Adapter Recipe & <code>spec_table</code> Auto-Mapping Guide</strong></summary>

### Step 1: Scaffold a New Adapter

```bash
land-scraper init-adapter "hill_country" --domain "hillcountryland.example"
```

This creates `adapters/hill_country.yaml`, which `AdapterRegistry` auto-loads on every run.

### Step 2: Map CSS Selectors (`adapters/example_land.yaml`)

- **Text content:** `"h2.listing-title"`
- **HTML attribute:** `"a.listing-link::attr(href)"` or `"::attr(data-listing-id)"` (attribute on the card root)
- **Fallback chain:** `"h1.title || meta[property='og:title']::attr(content)"`
- **Hybrid JSON-LD enrichment:** Set `use_jsonld: true` to fill any gaps from Schema.org / OpenGraph automatically without overriding your CSS selectors.

```yaml
name: hill_country
domains:
  - hillcountryland.example
use_jsonld: true

search:
  card_selector: "article.listing-card"
  next_page_selector: "nav.pagination a.next-page::attr(href)"
  fields:
    url: "a.listing-link::attr(href)"
    external_id: "::attr(data-listing-id)"
    title: "h2.listing-title"
    price: ".listing-price"
    acreage: ".listing-acreage"
    location: ".listing-location"
    property_type: ".listing-type"
    status: ".listing-status"
    image_urls: "img.listing-thumb::attr(src)"

detail:
  fields:
    description: ".property-description"
    map_url: "a.google-maps-link::attr(href)"
    image_urls: ".photo-gallery img::attr(src)"
    agent_name: ".agent-card .agent-name"
    agent_brokerage: ".agent-card .agent-brokerage"
    agent_phone: ".agent-card .agent-phone"
    agent_email: ".agent-card a.agent-email::attr(href)"
  spec_table:
    row_selector: "table.property-specs tr"
    key_selector: "th"
    value_selector: "td"
  extra:
    school_district: ".detail-school-district"
```

### Automatic `spec_table` Label Mapping

| Table Label(s) (Case-Insensitive) | Canonical Field Mapped |
| :--- | :--- |
| `Zoning`, `Zone`, `Zoning Code` | `zoning` |
| `APN`, `Parcel`, `Parcel Number`, `Parcel ID`, `Tax ID` | `parcel_number` |
| `Annual Taxes`, `Property Taxes`, `Taxes` | `annual_taxes` (parsed float) |
| `Utilities`, `Water`, `Electric`, `Power`, `Sewer` | `utilities` (deduplicated list) |
| `Road Access`, `Access`, `Road Frontage` | `road_access` |
| `County`, `Parish`, `Borough` | `location.county` |
| `MLS`, `MLS ID`, `MLS #`, `Listing ID` | `external_id` (or `extra.mls_id`) |
| *Any other label (e.g. `Water Rights`, `HOA`)* | Preserved automatically in `extra` |

</details>

---

## 📊 Extracted Data Schema Reference

<details>
<summary><strong>4. Full Canonical Schema Table (Pydantic Fields, Normalization & CSV Columns)</strong></summary>

| Field | Python Type | Normalization Rule | CSV Column |
| :--- | :--- | :--- | :--- |
| `dedup_key` | `str` (property) | `source:id:<external_id>` or `url:<canonical_url>` | `dedup_key` |
| `source` | `str` | Adapter / hostname identifier | `source` |
| `external_id` | `str \| None` | Site listing ID or MLS number | `external_id` |
| `url` | `str` | Original discovered URL | `url` |
| `canonical_url` | `str` | Strips `#fragment`, `utm_*`, `fbclid`, `gclid`; sorts query params | `canonical_url` |
| `title` | `str \| None` | Collapsed whitespace | `title` |
| `description` | `str \| None` | Full cleaned listing summary | `description` |
| `status` | `ListingStatus` | Normalized to `active`, `pending`, `sold`, `off_market`, `auction`, `unknown` | `status` |
| `price` | `float \| None` | Parses `$385,000`, `$1.25M`, `450k`, `€320,000`, `CAD 520,000` | `price` |
| `currency` | `str` | ISO 4217 code (`USD`, `EUR`, `GBP`, `CAD`, `AUD`, ...) | `currency` |
| `acreage` | `float \| None` | Converted from acres, sq ft, hectares, m², sq mi; synced with `lot_sqft` | `acreage` |
| `price_per_acre` | `float \| None` | Computed `round(price / acreage, 2)` | `price_per_acre` |
| `lot_sqft` | `float \| None` | Synced with `acreage * 43,560` | `lot_sqft` |
| `building_sqft` | `float \| None` | Numeric sq ft extracted from text | `building_sqft` |
| `bedrooms` | `int \| None` | Extracted integer count | `bedrooms` |
| `bathrooms` | `float \| None` | Extracted decimal count (e.g. `2.5`) | `bathrooms` |
| `property_type` | `str \| None` | Normalized label (`Ranch Land`, `Timberland`, etc.) | `property_type` |
| `location.address` | `str \| None` | Parsed street address from single-line US address | `address` |
| `location.city` | `str \| None` | Parsed city | `city` |
| `location.county` | `str \| None` | Parsed county/parish/borough | `county` |
| `location.state` | `str \| None` | Full US state names normalized to 2-letter codes (`Texas` → `TX`) | `state` |
| `location.postal_code` | `str \| None` | 5-digit or ZIP+4 postal code | `postal_code` |
| `location.country` | `str` | Uppercase country code (default `US`) | `country` |
| `location.latitude` | `float \| None` | Validated `[-90, 90]`; extracted from JSON-LD or Google Maps links | `latitude` |
| `location.longitude` | `float \| None` | Validated `[-180, 180]`; extracted from JSON-LD or Google Maps links | `longitude` |
| `zoning` | `str \| None` | Zoning classification / code | `zoning` |
| `parcel_number` | `str \| None` | Assessor Parcel Number (APN) / Tax ID | `parcel_number` |
| `annual_taxes` | `float \| None` | Parsed numeric annual property tax | `annual_taxes` |
| `utilities` | `list[str]` | Split & case-insensitively deduplicated (`Well`, `Electric`, ...) | `utilities` (`; `-joined) |
| `road_access` | `str \| None` | Road / frontage type (`Paved County Road`, `Gravel`, ...) | `road_access` |
| `agent.name` | `str \| None` | Listing agent name | `agent_name` |
| `agent.brokerage` | `str \| None` | Brokerage / firm name | `agent_brokerage` |
| `agent.phone` | `str \| None` | Strips `tel:` prefix automatically | `agent_phone` |
| `agent.email` | `str \| None` | Strips `mailto:` prefix and query strings automatically | `agent_email` |
| `agent.profile_url` | `str \| None` | Resolved absolute agent profile URL | `agent_profile_url` |
| `image_urls` | `list[str]` | Resolved & order-preserving deduplicated URLs | `image_count`, `primary_image_url` |
| `date_listed` | `datetime \| None` | UTC timezone-aware listing date | `date_listed` |
| `scraped_at` | `datetime` | UTC timestamp of crawl | `scraped_at` |
| `extra` | `dict[str, Any]` | Arbitrary site-specific attributes (JSON/JSONL & SQLite) | *(stored in JSON/DB)* |

</details>

---

## 🤝 Colleague Collaboration Guide

<details>
<summary><strong>5. Cloning, Adding a Site Adapter PR & Co-Authoring Commits</strong></summary>

Contributions — especially new site adapter recipes under `adapters/` — are welcome!

### 1. Clone & Create a Feature Branch

```bash
git clone https://github.com/bihanduyevin/land-scraper.git
cd land-scraper
git checkout -b feat/adapter-my-land-site
```

### 2. Add Your Adapter & Fixture Test

```bash
land-scraper init-adapter my_land_site --domain mylandsite.example
# Edit adapters/my_land_site.yaml and add an anonymized HTML fixture under tests/fixtures/
pytest -v
```

### 3. Co-Author Commits Together (Pair Programming)

When pairing with a colleague on an adapter or parser enhancement, add a `Co-authored-by:` trailer at the end of your commit message:

```bash
git commit -m "feat(adapters): add my_land_site YAML recipe

Co-authored-by: Colleague Name <colleague-username@users.noreply.github.com>"
```

### 4. Push & Open a Pull Request

```bash
git push -u origin feat/adapter-my-land-site
gh pr create --base main --title "feat(adapters): add my_land_site recipe"
```

GitHub Actions automatically runs the full `pytest -v` matrix across **Python 3.11** and **Python 3.12** on every pull request.

</details>

---

## 🛡️ Responsible & Ethical Scraping Policy

<details>
<summary><strong>6. Politeness Defaults, robots.txt Compliance & Anti-Bot Boundaries</strong></summary>

`land-scraper` is built for responsible, transparent market research and internal data engineering:

1. **`robots.txt` Respected by Default:** `PageFetcher` fetches and caches each origin's `/robots.txt` automatically and raises `RobotsDisallowedError` on disallowed paths. The `--ignore-robots` flag exists strictly for explicitly authorized targets (e.g., sites you own or have written permission to crawl).
2. **Conservative Rate Limiting:** Requests to the same host are serialized with a configurable base delay (`--delay 1.5`) plus random jitter (`--jitter 0.5`), and `429 Too Many Requests` / `5xx` responses honor HTTP `Retry-After` headers with exponential backoff.
3. **Transparent Identification:** Sends a clear `User-Agent` header identifying `LandScraperBot`.
4. **Zero Anti-Bot / CAPTCHA Bypassing:** When a site presents a Cloudflare, PerimeterX, DataDome, reCAPTCHA, or hCaptcha challenge, `PageFetcher` immediately stops and raises `BotChallengeError`. It never attempts to defeat, solve, or circumvent CAPTCHAs, authentication gates, or paywalls.
5. **Terms of Service & Privacy:** Always review the target website's Terms of Service, use official APIs when available, and handle any agent contact information in compliance with applicable data-protection laws.

</details>

---

## 🧪 Running Tests Locally

```bash
pytest -v
```

Tests run completely offline against local HTML fixtures and an ephemeral `localhost` HTTP test server covering parsers, SQLite deduplication & price-history tracking, YAML & JSON-LD adapters, pagination, detail enrichment, `robots.txt` enforcement, `BotChallengeError` detection, and all CLI commands.
