"""Orchestration engine coordinating fetching, adapter parsing, detail enrichment, and storage."""

from __future__ import annotations

from datetime import datetime, timezone

from land_scraper.adapters import AdapterRegistry
from land_scraper.fetcher import BotChallengeError, FetchError, PageFetcher, RobotsDisallowedError
from land_scraper.models import PropertyListing, ScrapeConfig, ScrapeResult
from land_scraper.parsers import canonicalize_url
from land_scraper.storage import ListingStorage


class ScrapeEngine:
    """Executes paginated search crawls and direct detail-page scrapes."""

    def __init__(
        self,
        config: ScrapeConfig,
        storage: ListingStorage | None = None,
        registry: AdapterRegistry | None = None,
        fetcher: PageFetcher | None = None,
    ) -> None:
        self.config = config
        self.storage = storage
        self.registry = registry or AdapterRegistry()
        self._external_fetcher = fetcher

    def _build_fetcher(self) -> PageFetcher:
        return PageFetcher(
            mode=self.config.mode,
            delay_seconds=self.config.delay_seconds,
            jitter_seconds=self.config.jitter_seconds,
            respect_robots=self.config.respect_robots,
            timeout_seconds=self.config.timeout_seconds,
            max_retries=self.config.max_retries,
            proxy=self.config.proxy,
            user_agent=self.config.user_agent,
        )

    async def run(self) -> ScrapeResult:
        """Execute the configured scrape workflow and return aggregated results."""
        result = ScrapeResult()
        if self._external_fetcher is not None:
            await self._execute(self._external_fetcher, result)
        else:
            async with self._build_fetcher() as fetcher:
                await self._execute(fetcher, result)
        result.finished_at = datetime.now(timezone.utc)
        return result

    async def _execute(self, fetcher: PageFetcher, result: ScrapeResult) -> None:
        visited_pages: set[str] = set()
        visited_details: set[str] = set()
        collected_keys: set[str] = set()

        for seed_url in self.config.urls:
            if self._reached_limit(result):
                break

            adapter = self.registry.resolve(
                seed_url,
                adapter_name=self.config.adapter_name,
                site_config=self.config.site_config,
            )

            if self.config.direct:
                await self._scrape_direct(
                    fetcher=fetcher,
                    adapter=adapter,
                    url=seed_url,
                    visited_details=visited_details,
                    collected_keys=collected_keys,
                    result=result,
                )
            else:
                await self._scrape_paginated(
                    fetcher=fetcher,
                    adapter=adapter,
                    start_url=seed_url,
                    visited_pages=visited_pages,
                    visited_details=visited_details,
                    collected_keys=collected_keys,
                    result=result,
                )

    def _reached_limit(self, result: ScrapeResult) -> bool:
        return (
            self.config.max_listings is not None
            and len(result.listings) >= self.config.max_listings
        )

    def _record_listing(
        self,
        listing: PropertyListing,
        collected_keys: set[str],
        result: ScrapeResult,
    ) -> None:
        key = listing.dedup_key
        if key in collected_keys:
            return
        collected_keys.add(key)
        result.listings.append(listing)

        if self.storage is not None:
            action, price_changed = self.storage.upsert(listing)
            if action == "inserted":
                result.new_count += 1
            else:
                result.updated_count += 1
            if price_changed:
                result.price_changes += 1

    async def _scrape_direct(
        self,
        *,
        fetcher: PageFetcher,
        adapter: object,
        url: str,
        visited_details: set[str],
        collected_keys: set[str],
        result: ScrapeResult,
    ) -> None:
        canon = canonicalize_url(url)
        if canon in visited_details:
            return
        visited_details.add(canon)

        try:
            resp = await fetcher.fetch(
                url,
                wait_for_selector=self.config.wait_for_selector,
                scroll_to_bottom=self.config.scroll_to_bottom,
            )
            result.details_fetched += 1
        except (RobotsDisallowedError, BotChallengeError) as exc:
            result.blocked_urls.append(url)
            result.errors.append(str(exc))
            return
        except FetchError as exc:
            result.errors.append(str(exc))
            return

        listing = adapter.parse_detail_page(resp.html, resp.final_url)  # type: ignore[attr-defined]
        if listing is not None:
            self._record_listing(listing, collected_keys, result)

    async def _scrape_paginated(
        self,
        *,
        fetcher: PageFetcher,
        adapter: object,
        start_url: str,
        visited_pages: set[str],
        visited_details: set[str],
        collected_keys: set[str],
        result: ScrapeResult,
    ) -> None:
        current_url: str | None = start_url
        pages_for_seed = 0

        while current_url and pages_for_seed < self.config.max_pages:
            if self._reached_limit(result):
                break

            canon_page = canonicalize_url(current_url)
            if canon_page in visited_pages:
                break
            visited_pages.add(canon_page)

            try:
                resp = await fetcher.fetch(
                    current_url,
                    wait_for_selector=self.config.wait_for_selector,
                    scroll_to_bottom=self.config.scroll_to_bottom,
                )
            except (RobotsDisallowedError, BotChallengeError) as exc:
                result.blocked_urls.append(current_url)
                result.errors.append(str(exc))
                break
            except FetchError as exc:
                result.errors.append(str(exc))
                break

            result.pages_fetched += 1
            pages_for_seed += 1

            cards, next_url = adapter.parse_search_page(resp.html, resp.final_url)  # type: ignore[attr-defined]

            for card in cards:
                if self._reached_limit(result):
                    break

                enriched = card
                detail_canon = canonicalize_url(card.url)
                if (
                    self.config.follow_details
                    and card.url
                    and detail_canon != canon_page
                    and detail_canon not in visited_details
                ):
                    visited_details.add(detail_canon)
                    try:
                        detail_resp = await fetcher.fetch(
                            card.url,
                            wait_for_selector=self.config.wait_for_selector,
                            scroll_to_bottom=self.config.scroll_to_bottom,
                        )
                        result.details_fetched += 1
                        detail_listing = adapter.parse_detail_page(  # type: ignore[attr-defined]
                            detail_resp.html,
                            detail_resp.final_url,
                        )
                        if detail_listing is not None:
                            enriched = adapter.merge_listings(card, detail_listing)  # type: ignore[attr-defined]
                    except (RobotsDisallowedError, BotChallengeError) as exc:
                        result.blocked_urls.append(card.url)
                        result.errors.append(str(exc))
                    except FetchError as exc:
                        result.errors.append(str(exc))

                self._record_listing(enriched, collected_keys, result)

            current_url = next_url
