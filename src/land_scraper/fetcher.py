"""Dual-mode polite async page fetcher with robots.txt, rate limiting, and anti-bot detection."""

from __future__ import annotations

import asyncio
import email.utils
import random
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from land_scraper.models import FetchMode


class FetchError(Exception):
    """Base exception raised when fetching a page fails."""

    def __init__(self, message: str, url: str = "", status_code: int | None = None) -> None:
        super().__init__(message)
        self.url = url
        self.status_code = status_code


class RobotsDisallowedError(FetchError):
    """Raised when robots.txt forbids fetching the target URL."""


class BotChallengeError(FetchError):
    """Raised when a CAPTCHA or anti-bot interstitial challenge is detected."""

    def __init__(self, message: str, url: str = "", reason: str = "", status_code: int | None = None) -> None:
        super().__init__(message, url=url, status_code=status_code)
        self.reason = reason


@dataclass
class FetchResponse:
    """Result of a single fetched web page."""

    url: str
    final_url: str
    status_code: int
    html: str
    headers: dict[str, str] = field(default_factory=dict)


_BOT_CHALLENGE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "Cloudflare challenge",
        re.compile(
            r"(?:<title>\s*Just a moment\.\.\.\s*</title>|/cdn-cgi/challenge-platform|_cf_chl_opt|cf-turnstile|Attention Required!\s*\|\s*Cloudflare)",
            re.IGNORECASE,
        ),
    ),
    (
        "PerimeterX / HUMAN challenge",
        re.compile(r"(?:id=[\"']px-captcha[\"']|perimeterx\.net|humansecurity\.com)", re.IGNORECASE),
    ),
    (
        "DataDome challenge",
        re.compile(r"(?:geo\.captcha-delivery\.com|datadome\.co/captcha)", re.IGNORECASE),
    ),
    (
        "Incapsula / Imperva challenge",
        re.compile(r"_Incapsula_Resource", re.IGNORECASE),
    ),
    (
        "Bot verification challenge",
        re.compile(
            r"(?:verify you are (?:a )?human|are you a robot\?|unusual traffic from your computer network|please complete the security check)",
            re.IGNORECASE,
        ),
    ),
]


def detect_bot_challenge(html: str, status_code: int, headers: dict[str, str] | None = None) -> str | None:
    """Inspect HTTP headers, status, and HTML for CAPTCHA or anti-bot interstitials.

    Returns a short reason string if an anti-bot challenge is detected, otherwise None.
    """
    lower_headers = {k.lower(): v.lower() for k, v in (headers or {}).items()}
    if lower_headers.get("cf-mitigated") == "challenge":
        return "Cloudflare challenge header (cf-mitigated)"
    if "x-datadome" in lower_headers and status_code in {403, 429}:
        return "DataDome challenge header"

    sample = html[:50_000]
    for reason, pattern in _BOT_CHALLENGE_PATTERNS:
        if pattern.search(sample):
            return reason

    # Explicit CAPTCHA widget on a challenge/error status or tiny interstitial page
    if re.search(r"(?:class=[\"'][^\"']*(?:g-recaptcha|h-captcha)[^\"']*[\"']|challenges\.cloudflare\.com/turnstile)", sample, re.IGNORECASE):
        if status_code in {403, 429, 503} or len(html) < 8_000:
            return "CAPTCHA interstitial detected"

    return None


def _parse_retry_after(value: str | None) -> float | None:
    """Parse HTTP Retry-After header (seconds or HTTP-date) into delay seconds."""
    if not value:
        return None
    stripped = value.strip()
    if stripped.isdigit():
        return max(0.0, float(stripped))
    try:
        target = email.utils.parsedate_to_datetime(stripped)
        if target is not None:
            delta = target.timestamp() - time.time()
            return max(0.0, delta)
    except (TypeError, ValueError):
        return None
    return None


class PageFetcher:
    """Async context-managed fetcher supporting httpx and Playwright backends.

    Enforces cached per-origin robots.txt rules, per-domain rate limiting with
    jitter, exponential backoff on 429/5xx, and clean BotChallengeError reporting.
    """

    def __init__(
        self,
        mode: FetchMode = FetchMode.HTTPX,
        delay_seconds: float = 1.5,
        jitter_seconds: float = 0.5,
        respect_robots: bool = True,
        timeout_seconds: float = 30.0,
        max_retries: int = 3,
        proxy: str | None = None,
        user_agent: str = "LandScraperBot/0.1 (+https://github.com/bihanduyevin/land-scraper)",
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.mode = mode
        self.delay_seconds = max(0.0, delay_seconds)
        self.jitter_seconds = max(0.0, jitter_seconds)
        self.respect_robots = respect_robots
        self.timeout_seconds = timeout_seconds
        self.max_retries = max(0, max_retries)
        self.proxy = proxy
        self.user_agent = user_agent
        self.extra_headers = extra_headers or {}

        self._client: httpx.AsyncClient | None = None
        self._playwright: Any = None
        self._browser: Any = None
        self._robots_cache: dict[str, RobotFileParser | None] = {}
        self._domain_locks: dict[str, asyncio.Lock] = {}
        self._domain_last_request: dict[str, float] = {}

    async def __aenter__(self) -> PageFetcher:
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            **self.extra_headers,
        }
        client_kwargs: dict[str, Any] = {
            "headers": headers,
            "timeout": httpx.Timeout(self.timeout_seconds),
            "follow_redirects": True,
        }
        if self.proxy:
            client_kwargs["proxy"] = self.proxy
        self._client = httpx.AsyncClient(**client_kwargs)

        if self.mode == FetchMode.PLAYWRIGHT:
            try:
                from playwright.async_api import async_playwright
            except ImportError as exc:
                await self._client.aclose()
                self._client = None
                raise ImportError(
                    "Playwright is required for '--mode playwright'. "
                    "Install it with: pip install 'land-scraper[browser]' && playwright install chromium"
                ) from exc

            self._playwright = await async_playwright().start()
            launch_kwargs: dict[str, Any] = {"headless": True}
            if self.proxy:
                launch_kwargs["proxy"] = {"server": self.proxy}
            self._browser = await self._playwright.chromium.launch(**launch_kwargs)

        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._browser is not None:
            await self._browser.close()
            self._browser = None
        if self._playwright is not None:
            await self._playwright.stop()
            self._playwright = None
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _origin(self, url: str) -> str:
        parsed = urlsplit(url)
        return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"

    async def _check_robots(self, url: str) -> None:
        if not self.respect_robots:
            return
        if self._client is None:
            raise RuntimeError("PageFetcher must be used as an async context manager.")

        origin = self._origin(url)
        if origin not in self._robots_cache:
            robots_url = f"{origin}/robots.txt"
            rp: RobotFileParser | None = None
            try:
                resp = await self._client.get(robots_url)
                if resp.status_code == 200:
                    rp = RobotFileParser()
                    rp.set_url(robots_url)
                    rp.parse(resp.text.splitlines())
                elif resp.status_code >= 500:
                    # Conservative RFC 9309 handling on 5xx: disallow temporarily
                    rp = RobotFileParser()
                    rp.set_url(robots_url)
                    rp.parse(["User-agent: *", "Disallow: /"])
            except httpx.HTTPError:
                rp = None
            self._robots_cache[origin] = rp

        parser = self._robots_cache[origin]
        if parser is not None and not parser.can_fetch(self.user_agent, url):
            raise RobotsDisallowedError(
                f"Blocked by robots.txt: {url}",
                url=url,
            )

    async def _throttle(self, url: str) -> None:
        if self.delay_seconds <= 0 and self.jitter_seconds <= 0:
            return
        domain = urlsplit(url).netloc.lower()
        lock = self._domain_locks.setdefault(domain, asyncio.Lock())
        async with lock:
            last = self._domain_last_request.get(domain)
            now = time.monotonic()
            if last is not None:
                required_gap = self.delay_seconds + random.uniform(0.0, self.jitter_seconds)
                elapsed = now - last
                if elapsed < required_gap:
                    await asyncio.sleep(required_gap - elapsed)
            self._domain_last_request[domain] = time.monotonic()

    async def fetch(
        self,
        url: str,
        *,
        wait_for_selector: str | None = None,
        scroll_to_bottom: bool = False,
    ) -> FetchResponse:
        """Fetch a URL using the configured backend with politeness and retry logic."""
        if self._client is None:
            raise RuntimeError("PageFetcher must be used as an async context manager.")

        await self._check_robots(url)

        if self.mode == FetchMode.PLAYWRIGHT:
            return await self._fetch_playwright(
                url,
                wait_for_selector=wait_for_selector,
                scroll_to_bottom=scroll_to_bottom,
            )
        return await self._fetch_httpx(url)

    async def _fetch_httpx(self, url: str) -> FetchResponse:
        assert self._client is not None
        last_error: Exception | None = None

        for attempt in range(self.max_retries + 1):
            await self._throttle(url)
            try:
                resp = await self._client.get(url)
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt < self.max_retries:
                    await asyncio.sleep(min(30.0, (2**attempt) * 0.5 + random.uniform(0, 0.25)))
                    continue
                raise FetchError(f"HTTP transport error fetching {url}: {exc}", url=url) from exc

            headers = {k.lower(): v for k, v in resp.headers.items()}
            html = resp.text

            # Detect CAPTCHA / anti-bot interstitials before retrying blindly
            challenge_reason = detect_bot_challenge(html, resp.status_code, headers)
            if challenge_reason:
                raise BotChallengeError(
                    f"Anti-bot challenge detected at {url}: {challenge_reason}",
                    url=str(resp.url),
                    reason=challenge_reason,
                    status_code=resp.status_code,
                )

            if resp.status_code in {429} or 500 <= resp.status_code < 600:
                if attempt < self.max_retries:
                    retry_after = _parse_retry_after(headers.get("retry-after"))
                    backoff = (
                        retry_after
                        if retry_after is not None
                        else min(60.0, (2**attempt) * 1.0 + random.uniform(0, 0.5))
                    )
                    await asyncio.sleep(backoff)
                    continue
                raise FetchError(
                    f"HTTP {resp.status_code} fetching {url} after {self.max_retries + 1} attempts",
                    url=str(resp.url),
                    status_code=resp.status_code,
                )

            if resp.status_code >= 400:
                raise FetchError(
                    f"HTTP {resp.status_code} fetching {url}",
                    url=str(resp.url),
                    status_code=resp.status_code,
                )

            return FetchResponse(
                url=url,
                final_url=str(resp.url),
                status_code=resp.status_code,
                html=html,
                headers=headers,
            )

        raise FetchError(f"Failed fetching {url}: {last_error}", url=url)

    async def _fetch_playwright(
        self,
        url: str,
        *,
        wait_for_selector: str | None = None,
        scroll_to_bottom: bool = False,
    ) -> FetchResponse:
        assert self._browser is not None
        last_error: Exception | None = None

        for attempt in range(self.max_retries + 1):
            await self._throttle(url)
            context = await self._browser.new_context(
                user_agent=self.user_agent,
                extra_http_headers=self.extra_headers,
            )
            page = await context.new_page()
            try:
                response = await page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=int(self.timeout_seconds * 1000),
                )
                if wait_for_selector:
                    await page.wait_for_selector(
                        wait_for_selector,
                        timeout=int(self.timeout_seconds * 1000),
                    )
                if scroll_to_bottom:
                    await self._scroll_page(page)

                html = await page.content()
                status_code = response.status if response is not None else 200
                headers = dict(response.headers) if response is not None else {}
                final_url = page.url
            except Exception as exc:
                last_error = exc
                if attempt < self.max_retries:
                    await asyncio.sleep(min(30.0, (2**attempt) * 1.0 + random.uniform(0, 0.5)))
                    continue
                raise FetchError(f"Playwright error fetching {url}: {exc}", url=url) from exc
            finally:
                await page.close()
                await context.close()

            challenge_reason = detect_bot_challenge(html, status_code, headers)
            if challenge_reason:
                raise BotChallengeError(
                    f"Anti-bot challenge detected at {final_url}: {challenge_reason}",
                    url=final_url,
                    reason=challenge_reason,
                    status_code=status_code,
                )

            if status_code == 429 or 500 <= status_code < 600:
                if attempt < self.max_retries:
                    retry_after = _parse_retry_after(headers.get("retry-after"))
                    backoff = (
                        retry_after
                        if retry_after is not None
                        else min(60.0, (2**attempt) * 1.0 + random.uniform(0, 0.5))
                    )
                    await asyncio.sleep(backoff)
                    continue
                raise FetchError(
                    f"HTTP {status_code} fetching {final_url} after {self.max_retries + 1} attempts",
                    url=final_url,
                    status_code=status_code,
                )

            if status_code >= 400:
                raise FetchError(
                    f"HTTP {status_code} fetching {final_url}",
                    url=final_url,
                    status_code=status_code,
                )

            return FetchResponse(
                url=url,
                final_url=final_url,
                status_code=status_code,
                html=html,
                headers=headers,
            )

        raise FetchError(f"Failed fetching {url}: {last_error}", url=url)

    @staticmethod
    async def _scroll_page(page: Any, max_scrolls: int = 8) -> None:
        """Incrementally scroll to bottom to trigger lazy-loaded listings."""
        prev_height = 0
        for _ in range(max_scrolls):
            height = await page.evaluate("document.body.scrollHeight")
            if height == prev_height:
                break
            prev_height = height
            await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            await asyncio.sleep(0.4)
