"""Rich Click CLI for land-scraper."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any, Callable

import click
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from land_scraper.adapters import AdapterRegistry
from land_scraper.engine import ScrapeEngine
from land_scraper.models import FetchMode, ScrapeConfig
from land_scraper.storage import ListingFilter, ListingStorage

console = Console(emoji=False)

_SORT_CHOICES = [
    "recent",
    "oldest",
    "price_asc",
    "price_desc",
    "acres_asc",
    "acres_desc",
    "ppa_asc",
    "ppa_desc",
]

_ADAPTER_TEMPLATE = """# Site adapter recipe for {name}
# Generated via `land-scraper init-adapter {name}`

name: {name}
domains:
  - {domain}

# Enable Schema.org JSON-LD / OpenGraph fallback enrichment
use_jsonld: true

search:
  card_selector: "article.listing-card"
  next_page_selector: "a.next-page::attr(href)"
  fields:
    url: "a.listing-link::attr(href)"
    external_id: "::attr(data-id)"
    title: "h2.listing-title"
    price: ".price"
    acreage: ".acreage"
    location: ".location"
    property_type: ".property-type"
    status: ".status"
    image_urls: "img::attr(src)"
  extra: {{}}

detail:
  fields:
    title: "h1.property-title"
    price: ".detail-price"
    acreage: ".detail-acreage"
    location: ".detail-address"
    description: ".property-description"
    map_url: "a[href*='google.com/maps']::attr(href)"
    image_urls: ".gallery img::attr(src)"
    agent_name: ".agent-name"
    agent_brokerage: ".agent-brokerage"
    agent_phone: ".agent-phone"
    agent_email: "a[href^='mailto:']::attr(href)"
  spec_table:
    row_selector: "table.specs tr"
    key_selector: "th"
    value_selector: "td"
  extra: {{}}
"""


def _fmt_currency(value: float | None, currency: str = "USD") -> str:
    if value is None:
        return "-"
    symbol = {"USD": "$", "EUR": "€", "GBP": "£", "CAD": "CA$", "AUD": "A$"}.get(currency, f"{currency} ")
    return f"{symbol}{value:,.0f}" if value == int(value) else f"{symbol}{value:,.2f}"


def _fmt_acres(value: float | None) -> str:
    if value is None:
        return "-"
    return f"{value:,.2f} ac"


def _filter_options(func: Callable[..., Any]) -> Callable[..., Any]:
    """Attach shared listing query filter options to Click commands."""
    options = [
        click.option("--source", default=None, help="Filter by adapter/source name."),
        click.option("--state", default=None, help="Filter by US state code or full name."),
        click.option("--county", default=None, help="Filter by county (substring match)."),
        click.option("--city", default=None, help="Filter by city (substring match)."),
        click.option("--min-price", type=float, default=None, help="Minimum price."),
        click.option("--max-price", type=float, default=None, help="Maximum price."),
        click.option("--min-acres", type=float, default=None, help="Minimum acreage."),
        click.option("--max-acres", type=float, default=None, help="Maximum acreage."),
        click.option("--type", "property_type", default=None, help="Filter by property type."),
        click.option("--status", default=None, help="Filter by listing status (active, pending, sold, ...)."),
        click.option("--search", default=None, help="Free-text search across title, description, address, APN."),
        click.option(
            "--sort",
            type=click.Choice(_SORT_CHOICES, case_sensitive=False),
            default="recent",
            show_default=True,
            help="Sort order.",
        ),
        click.option("--limit", type=int, default=50, show_default=True, help="Maximum rows to return."),
    ]
    for opt in reversed(options):
        func = opt(func)
    return func


@click.group()
@click.version_option(package_name="land-scraper")
def main() -> None:
    """Modular, polite web scraper for land and real estate listings."""


@main.command()
@click.argument("urls", nargs=-1, required=True)
@click.option("--adapter", "adapter_name", default=None, help="Explicit adapter name from registry.")
@click.option("--site-config", type=click.Path(exists=True, dir_okay=False), default=None, help="Path to YAML adapter recipe.")
@click.option(
    "--mode",
    type=click.Choice(["httpx", "playwright"], case_sensitive=False),
    default="httpx",
    show_default=True,
    help="Fetching backend.",
)
@click.option("--direct", is_flag=True, help="Treat input URLs directly as listing detail pages.")
@click.option("--max-pages", type=int, default=5, show_default=True, help="Maximum search pages per seed URL.")
@click.option("--max-listings", type=int, default=None, help="Stop after collecting this many listings.")
@click.option("--no-details", is_flag=True, help="Skip fetching individual detail pages.")
@click.option("--delay", type=float, default=1.5, show_default=True, help="Base delay between requests per domain (s).")
@click.option("--jitter", type=float, default=0.5, show_default=True, help="Random extra delay per request (s).")
@click.option("--ignore-robots", is_flag=True, help="Opt out of robots.txt checks (use responsibly).")
@click.option("--wait-for", "wait_for_selector", default=None, help="CSS selector to wait for (Playwright mode).")
@click.option("--scroll", "scroll_to_bottom", is_flag=True, help="Scroll page to trigger lazy loading (Playwright mode).")
@click.option("--proxy", default=None, help="HTTP/SOCKS proxy URL.")
@click.option("--db", "db_path", default="data/listings.db", show_default=True, help="SQLite database path.")
@click.option("--export-csv", type=click.Path(dir_okay=False), default=None, help="Also export results to CSV.")
@click.option("--export-json", type=click.Path(dir_okay=False), default=None, help="Also export results to JSON.")
def scrape(
    urls: tuple[str, ...],
    adapter_name: str | None,
    site_config: str | None,
    mode: str,
    direct: bool,
    max_pages: int,
    max_listings: int | None,
    no_details: bool,
    delay: float,
    jitter: float,
    ignore_robots: bool,
    wait_for_selector: str | None,
    scroll_to_bottom: bool,
    proxy: str | None,
    db_path: str,
    export_csv: str | None,
    export_json: str | None,
) -> None:
    """Scrape land and real estate listings from one or more seed URLs."""
    config = ScrapeConfig(
        urls=list(urls),
        adapter_name=adapter_name,
        site_config=site_config,
        mode=FetchMode(mode.lower()),
        direct=direct,
        max_pages=max_pages,
        max_listings=max_listings,
        follow_details=not no_details,
        delay_seconds=delay,
        jitter_seconds=jitter,
        respect_robots=not ignore_robots,
        wait_for_selector=wait_for_selector,
        scroll_to_bottom=scroll_to_bottom,
        proxy=proxy,
    )

    with ListingStorage(db_path) as storage:
        engine = ScrapeEngine(config=config, storage=storage)
        result = asyncio.run(engine.run())

        if export_csv:
            count = storage.export_csv(export_csv)
            console.print(f"[green]Exported {count} listing(s) to {export_csv}[/green]")
        if export_json:
            count = storage.export_json(export_json)
            console.print(f"[green]Exported {count} listing(s) to {export_json}[/green]")

    summary_lines = [
        f"[bold]Listings collected:[/bold] {len(result.listings)}",
        f"[bold]Search pages fetched:[/bold] {result.pages_fetched}   "
        f"[bold]Detail pages fetched:[/bold] {result.details_fetched}",
        f"[bold]Inserted:[/bold] {result.new_count}   "
        f"[bold]Updated:[/bold] {result.updated_count}   "
        f"[bold]Price changes:[/bold] {result.price_changes}",
        f"[bold]Database:[/bold] {db_path}",
    ]
    if result.blocked_urls:
        summary_lines.append(f"[yellow]Blocked URLs ({len(result.blocked_urls)}):[/yellow] {', '.join(result.blocked_urls)}")
    if result.errors:
        summary_lines.append(f"[red]Errors ({len(result.errors)}):[/red] {result.errors[0]}")

    console.print(Panel("\n".join(summary_lines), title="Scrape Summary", border_style="cyan"))


@main.command("list")
@click.option("--db", "db_path", default="data/listings.db", show_default=True, help="SQLite database path.")
@_filter_options
def list_listings(
    db_path: str,
    source: str | None,
    state: str | None,
    county: str | None,
    city: str | None,
    min_price: float | None,
    max_price: float | None,
    min_acres: float | None,
    max_acres: float | None,
    property_type: str | None,
    status: str | None,
    search: str | None,
    sort: str,
    limit: int,
) -> None:
    """Display stored listings in a formatted table with composable filters."""
    filters = ListingFilter(
        source=source,
        state=state,
        county=county,
        city=city,
        min_price=min_price,
        max_price=max_price,
        min_acres=min_acres,
        max_acres=max_acres,
        property_type=property_type,
        status=status,
        search=search,
        sort=sort,
        limit=limit,
    )
    with ListingStorage(db_path) as storage:
        rows = storage.query(filters)

    if not rows:
        console.print("[yellow]No listings matched your filters.[/yellow]")
        return

    table = Table(title=f"Stored Listings ({len(rows)})", show_lines=False)
    table.add_column("Dedup Key", style="dim", no_wrap=True, max_width=26)
    table.add_column("Title", style="bold", max_width=34)
    table.add_column("Location", max_width=22)
    table.add_column("Price", justify="right", style="green")
    table.add_column("Acreage", justify="right", style="cyan")
    table.add_column("$/Acre", justify="right")
    table.add_column("Status", style="magenta")
    table.add_column("Source", style="dim")

    for item in rows:
        table.add_row(
            item.dedup_key,
            item.title or "(untitled)",
            item.location.format_short() or "-",
            _fmt_currency(item.price, item.currency),
            _fmt_acres(item.acreage),
            _fmt_currency(item.price_per_acre, item.currency),
            item.status.value,
            item.source,
        )

    console.print(table)


@main.command()
@click.argument("output", type=click.Path(dir_okay=False))
@click.option("--db", "db_path", default="data/listings.db", show_default=True, help="SQLite database path.")
@_filter_options
def export(
    output: str,
    db_path: str,
    source: str | None,
    state: str | None,
    county: str | None,
    city: str | None,
    min_price: float | None,
    max_price: float | None,
    min_acres: float | None,
    max_acres: float | None,
    property_type: str | None,
    status: str | None,
    search: str | None,
    sort: str,
    limit: int,
) -> None:
    """Export filtered listings to .csv, .json, or .jsonl."""
    filters = ListingFilter(
        source=source,
        state=state,
        county=county,
        city=city,
        min_price=min_price,
        max_price=max_price,
        min_acres=min_acres,
        max_acres=max_acres,
        property_type=property_type,
        status=status,
        search=search,
        sort=sort,
        limit=limit,
    )
    with ListingStorage(db_path) as storage:
        try:
            count = storage.export(output, filters=filters)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc

    console.print(f"[green]Exported {count} listing(s) to {output}[/green]")


@main.command()
@click.option("--db", "db_path", default="data/listings.db", show_default=True, help="SQLite database path.")
def stats(db_path: str) -> None:
    """Show aggregate statistics, price ranges, and source/state breakdowns."""
    with ListingStorage(db_path) as storage:
        data = storage.stats()

    overview = [
        f"[bold]Total listings:[/bold] {data['total_listings']} ({data['priced_listings']} priced)",
        f"[bold]Price range:[/bold] {_fmt_currency(data['min_price'])} – {_fmt_currency(data['max_price'])}  "
        f"([bold]Avg:[/bold] {_fmt_currency(data['avg_price'])})",
        f"[bold]Total acreage:[/bold] {_fmt_acres(data['total_acreage'])}  "
        f"([bold]Avg:[/bold] {_fmt_acres(data['avg_acreage'])})",
        f"[bold]Average $/acre:[/bold] {_fmt_currency(data['avg_price_per_acre'])}",
        f"[bold]Price history snapshots:[/bold] {data['price_history_records']}",
    ]
    console.print(Panel("\n".join(overview), title="Portfolio Overview", border_style="green"))

    if data["by_source"]:
        src_table = Table(title="Breakdown by Source")
        src_table.add_column("Source", style="bold")
        src_table.add_column("Listings", justify="right")
        src_table.add_column("Avg Price", justify="right", style="green")
        src_table.add_column("Avg Acres", justify="right", style="cyan")
        src_table.add_column("Avg $/Acre", justify="right")
        for row in data["by_source"]:
            src_table.add_row(
                row["source"],
                str(row["count"]),
                _fmt_currency(row["avg_price"]),
                _fmt_acres(row["avg_acreage"]),
                _fmt_currency(row["avg_price_per_acre"]),
            )
        console.print(src_table)

    if data["by_state"]:
        st_table = Table(title="Breakdown by State")
        st_table.add_column("State", style="bold")
        st_table.add_column("Listings", justify="right")
        st_table.add_column("Avg Price", justify="right", style="green")
        st_table.add_column("Avg Acres", justify="right", style="cyan")
        st_table.add_column("Avg $/Acre", justify="right")
        for row in data["by_state"]:
            st_table.add_row(
                row["state"],
                str(row["count"]),
                _fmt_currency(row["avg_price"]),
                _fmt_acres(row["avg_acreage"]),
                _fmt_currency(row["avg_price_per_acre"]),
            )
        console.print(st_table)


@main.command()
@click.argument("dedup_key")
@click.option("--db", "db_path", default="data/listings.db", show_default=True, help="SQLite database path.")
def history(dedup_key: str, db_path: str) -> None:
    """Display chronological price history for a listing."""
    with ListingStorage(db_path) as storage:
        listing = storage.get(dedup_key)
        points = storage.get_price_history(dedup_key)

    if not points:
        console.print(f"[yellow]No price history found for '{dedup_key}'.[/yellow]")
        return

    title = f"Price History — {listing.title if listing and listing.title else dedup_key}"
    table = Table(title=title)
    table.add_column("Recorded At (UTC)", style="cyan")
    table.add_column("Price", justify="right", style="green")
    table.add_column("Change", justify="right")
    table.add_column("% Change", justify="right")

    prev_price: float | None = None
    for pt in points:
        if prev_price is None:
            delta_str = "Initial"
            pct_str = "-"
        else:
            delta = pt.price - prev_price
            pct = (delta / prev_price * 100.0) if prev_price else 0.0
            sign = "+" if delta > 0 else ""
            color = "red" if delta > 0 else "green"
            delta_str = f"[{color}]{sign}{_fmt_currency(delta, pt.currency)}[/{color}]"
            pct_str = f"[{color}]{sign}{pct:.2f}%[/{color}]"
        table.add_row(
            pt.recorded_at.strftime("%Y-%m-%d %H:%M:%S"),
            _fmt_currency(pt.price, pt.currency),
            delta_str,
            pct_str,
        )
        prev_price = pt.price

    console.print(table)


@main.command()
@click.option("--adapters-dir", default="adapters", show_default=True, help="Directory to scan for YAML recipes.")
def adapters(adapters_dir: str) -> None:
    """List all registered built-in and YAML site adapters."""
    registry = AdapterRegistry(adapters_dir=adapters_dir)
    items = registry.list_adapters()

    table = Table(title=f"Registered Adapters ({len(items)})")
    table.add_column("Name", style="bold cyan")
    table.add_column("Type")
    table.add_column("Domains")
    table.add_column("Source", style="dim")

    for adapter in items:
        table.add_row(
            adapter.name,
            adapter.__class__.__name__,
            ", ".join(adapter.domains) if adapter.domains else "(universal fallback)",
            adapter.source_path or "built-in",
        )

    console.print(table)


@main.command("init-adapter")
@click.argument("name")
@click.option("--domain", default="example.com", show_default=True, help="Target domain for this adapter.")
@click.option("--output-dir", default="adapters", show_default=True, help="Directory to create the YAML recipe in.")
@click.option("--force", is_flag=True, help="Overwrite an existing recipe file.")
def init_adapter(name: str, domain: str, output_dir: str, force: bool) -> None:
    """Scaffold a commented YAML site adapter recipe in adapters/."""
    safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "_", name.strip()).strip("_").lower()
    if not safe_name:
        raise click.ClickException("Adapter name must contain alphanumeric characters.")

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{safe_name}.yaml"

    if target.exists() and not force:
        raise click.ClickException(f"Adapter file already exists: {target} (use --force to overwrite).")

    target.write_text(_ADAPTER_TEMPLATE.format(name=safe_name, domain=domain), encoding="utf-8")
    console.print(f"[green]Created adapter recipe:[/green] {target}")


if __name__ == "__main__":
    main()
