"""End-to-end tests for PageFetcher, ScrapeEngine, and Click CLI against a local HTTP server."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterator

import pytest
from click.testing import CliRunner

from land_scraper.adapters import AdapterRegistry
from land_scraper.cli import main
from land_scraper.engine import ScrapeEngine
from land_scraper.fetcher import BotChallengeError, PageFetcher, RobotsDisallowedError
from land_scraper.models import FetchMode, ScrapeConfig
from land_scraper.storage import ListingStorage

FIXTURES = Path(__file__).parent / "fixtures"
EXAMPLE_YAML = Path(__file__).parent.parent / "adapters" / "example_land.yaml"


class _MockSiteState:
    def __init__(self) -> None:
        self.flaky_hits = 0
        self.listing_101_price = "$385,000"


def _make_handler(state: _MockSiteState) -> type[BaseHTTPRequestHandler]:
    search_1 = (FIXTURES / "search_page_1.html").read_text(encoding="utf-8")
    search_2 = (FIXTURES / "search_page_2.html").read_text(encoding="utf-8")
    detail_1_template = (FIXTURES / "detail_listing_1.html").read_text(encoding="utf-8")

    detail_2 = """<!DOCTYPE html>
    <html><body>
      <span class="meta-listing-id">EX-102</span>
      <h1 class="property-title">Timberline Creekside Acreage</h1>
      <div class="detail-price">$1.25M</div>
      <div class="detail-acreage">43,560 sq ft</div>
      <div class="detail-full-address">0 County Road 42, Bozeman, MT 59715</div>
      <p class="property-description">Year-round mountain creek with timbered views.</p>
      <table class="property-specs">
        <tr><th>County</th><td>Gallatin County</td></tr>
        <tr><th>Zoning</th><td>Residential-Rural</td></tr>
      </table>
    </body></html>
    """

    detail_3 = """<!DOCTYPE html>
    <html><body>
      <span class="meta-listing-id">EX-103</span>
      <h1 class="property-title">2.5 Hectare Valley Orchard Parcel</h1>
      <div class="detail-price">450k</div>
      <div class="detail-acreage">2.5 hectares</div>
      <div class="detail-full-address">500 Meadow View Ln, Bend, OR 97701</div>
      <p class="property-description">Fertile valley soil with irrigation canal access.</p>
      <table class="property-specs">
        <tr><th>County</th><td>Deschutes County</td></tr>
      </table>
    </body></html>
    """

    challenge_html = """<!DOCTYPE html>
    <html>
      <head><title>Just a moment...</title></head>
      <body>
        <div id="cf-wrapper">Please complete the security check to continue.</div>
        <script src="/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1"></script>
      </body>
    </html>
    """

    class MockHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _send(self, code: int, body: str, content_type: str = "text/html; charset=utf-8", extra_headers: dict[str, str] | None = None) -> None:
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            path = self.path.split("#", 1)[0]
            if path == "/robots.txt":
                self._send(200, "User-agent: *\nDisallow: /private/\n", content_type="text/plain")
            elif path in {"/search", "/search?page=1"}:
                self._send(200, search_1.replace("$385,000", state.listing_101_price))
            elif path == "/search?page=2":
                self._send(200, search_2)
            elif path.startswith("/listings/101"):
                self._send(200, detail_1_template.replace("$385,000", state.listing_101_price))
            elif path.startswith("/listings/102"):
                self._send(200, detail_2)
            elif path.startswith("/listings/103"):
                self._send(200, detail_3)
            elif path.startswith("/private/"):
                self._send(200, "<html><body>Private area</body></html>")
            elif path == "/challenge":
                self._send(403, challenge_html, extra_headers={"cf-mitigated": "challenge"})
            elif path == "/flaky":
                state.flaky_hits += 1
                if state.flaky_hits == 1:
                    self._send(429, "Too Many Requests", extra_headers={"Retry-After": "0"})
                else:
                    self._send(200, detail_3)
            else:
                self._send(404, "Not Found")

    return MockHandler


@pytest.fixture()
def mock_server(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[str, _MockSiteState]]:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    state = _MockSiteState()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(state))
    host, port = server.server_address
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://{host}:{port}", state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


async def test_fetcher_robots_bot_challenge_and_retries(mock_server: tuple[str, _MockSiteState]) -> None:
    base_url, state = mock_server

    async with PageFetcher(
        mode=FetchMode.HTTPX,
        delay_seconds=0.0,
        jitter_seconds=0.0,
        respect_robots=True,
        max_retries=2,
    ) as fetcher:
        # Allowed page succeeds
        ok = await fetcher.fetch(f"{base_url}/search")
        assert ok.status_code == 200

        # robots.txt blocks /private/
        with pytest.raises(RobotsDisallowedError):
            await fetcher.fetch(f"{base_url}/private/secret")

        # Anti-bot interstitial raises BotChallengeError cleanly
        with pytest.raises(BotChallengeError) as exc_info:
            await fetcher.fetch(f"{base_url}/challenge")
        assert "Cloudflare" in exc_info.value.reason

        # 429 with Retry-After: 0 retries cleanly and succeeds
        retried = await fetcher.fetch(f"{base_url}/flaky")
        assert retried.status_code == 200
        assert state.flaky_hits == 2

    # Opt-out of robots.txt works when explicitly requested
    async with PageFetcher(
        mode=FetchMode.HTTPX,
        delay_seconds=0.0,
        jitter_seconds=0.0,
        respect_robots=False,
    ) as fetcher_opt_out:
        private_ok = await fetcher_opt_out.fetch(f"{base_url}/private/secret")
        assert private_ok.status_code == 200


async def test_engine_pagination_enrichment_and_price_history(
    mock_server: tuple[str, _MockSiteState],
    tmp_path: Path,
) -> None:
    base_url, state = mock_server
    db_file = tmp_path / "engine.db"
    registry = AdapterRegistry(adapters_dir=EXAMPLE_YAML.parent)

    config = ScrapeConfig(
        urls=[f"{base_url}/search"],
        adapter_name="example_land",
        max_pages=5,
        follow_details=True,
        delay_seconds=0.0,
        jitter_seconds=0.0,
    )

    with ListingStorage(db_file) as storage:
        engine = ScrapeEngine(config=config, storage=storage, registry=registry)
        res1 = await engine.run()
        assert res1.pages_fetched == 2
        assert res1.details_fetched == 3
        assert len(res1.listings) == 3
        assert res1.new_count == 3
        assert res1.price_changes == 0

        # Verify detail enrichment merged with search card (featured_badge + zoning + county)
        listing_101 = storage.get("example_land:id:EX-101")
        assert listing_101 is not None
        assert listing_101.zoning == "AG-1 Agricultural"
        assert listing_101.extra["featured_badge"] == "Featured"
        assert listing_101.location.county == "Travis County"

        # Simulate price drop on second crawl
        state.listing_101_price = "$360,000"
        res2 = await engine.run()
        assert res2.new_count == 0
        assert res2.updated_count == 3
        assert res2.price_changes == 1

        history = storage.get_price_history("example_land:id:EX-101")
        assert [pt.price for pt in history] == [385_000.0, 360_000.0]


async def test_engine_records_blocked_urls_gracefully(mock_server: tuple[str, _MockSiteState]) -> None:
    base_url, _ = mock_server
    config = ScrapeConfig(
        urls=[f"{base_url}/private/secret", f"{base_url}/challenge"],
        adapter_name="example_land",
        direct=True,
        delay_seconds=0.0,
        jitter_seconds=0.0,
    )
    engine = ScrapeEngine(config=config)
    result = await engine.run()
    assert len(result.listings) == 0
    assert len(result.blocked_urls) == 2
    assert len(result.errors) == 2


def test_cli_end_to_end(mock_server: tuple[str, _MockSiteState], tmp_path: Path) -> None:
    base_url, state = mock_server
    db_file = tmp_path / "cli.db"
    csv_file = tmp_path / "listings.csv"
    json_file = tmp_path / "listings.json"
    jsonl_file = tmp_path / "filtered.jsonl"
    runner = CliRunner()

    # 1. Scrape paginated search with CSV & JSON exports
    res = runner.invoke(
        main,
        [
            "scrape",
            f"{base_url}/search",
            "--site-config",
            str(EXAMPLE_YAML),
            "--delay",
            "0",
            "--jitter",
            "0",
            "--db",
            str(db_file),
            "--export-csv",
            str(csv_file),
            "--export-json",
            str(json_file),
        ],
    )
    assert res.exit_code == 0, res.output
    assert "Listings collected:" in res.output
    assert csv_file.exists() and json_file.exists()

    # 2. Trigger a price drop via direct detail scrape
    state.listing_101_price = "$349,000"
    res_direct = runner.invoke(
        main,
        [
            "scrape",
            f"{base_url}/listings/101",
            "--site-config",
            str(EXAMPLE_YAML),
            "--direct",
            "--delay",
            "0",
            "--jitter",
            "0",
            "--db",
            str(db_file),
        ],
    )
    assert res_direct.exit_code == 0, res_direct.output
    assert "Price changes: 1" in res_direct.output

    # 3. list command with filters
    res_list = runner.invoke(
        main,
        ["list", "--db", str(db_file), "--state", "TX", "--min-acres", "10"],
        env={"COLUMNS": "140"},
    )
    assert res_list.exit_code == 0, res_list.output
    assert "example_land:id:EX-101" in res_list.output
    assert "Hill Country" in res_list.output

    # 4. export command (.jsonl)
    res_export = runner.invoke(
        main,
        ["export", str(jsonl_file), "--db", str(db_file), "--state", "MT"],
    )
    assert res_export.exit_code == 0, res_export.output
    assert "Exported 1 listing(s)" in res_export.output
    assert jsonl_file.exists()

    # 5. stats command
    res_stats = runner.invoke(main, ["stats", "--db", str(db_file)])
    assert res_stats.exit_code == 0, res_stats.output
    assert "Portfolio Overview" in res_stats.output
    assert "Breakdown by State" in res_stats.output

    # 6. history command
    res_hist = runner.invoke(main, ["history", "example_land:id:EX-101", "--db", str(db_file)])
    assert res_hist.exit_code == 0, res_hist.output
    assert "$385,000" in res_hist.output
    assert "$349,000" in res_hist.output

    # 7. adapters & init-adapter commands
    res_adapters = runner.invoke(main, ["adapters", "--adapters-dir", str(EXAMPLE_YAML.parent)])
    assert res_adapters.exit_code == 0, res_adapters.output
    assert "example_land" in res_adapters.output

    new_adapters_dir = tmp_path / "custom_adapters"
    res_init = runner.invoke(
        main,
        ["init-adapter", "Texas Ranch", "--domain", "texasranch.test", "--output-dir", str(new_adapters_dir)],
    )
    assert res_init.exit_code == 0, res_init.output
    assert (new_adapters_dir / "texas_ranch.yaml").exists()
