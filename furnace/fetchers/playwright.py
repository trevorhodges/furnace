"""Local headless Chromium through Playwright: a fallback and a debugging aid.

One browser per fetcher, used from one thread (Playwright's sync API is not
thread-safe), so max_concurrency is 1.
"""

from __future__ import annotations

import time

from furnace.fetchers.base import Fetcher, outcome_for_status
from furnace.records import FetchResult, Outcome


class PlaywrightFetcher(Fetcher):
    """options: headless (default True), wait_for_selector, timeout_ms."""

    name = "playwright"
    max_concurrency = 1

    def __init__(self, options=None, sleep=time.sleep):
        super().__init__(options, sleep)
        self._playwright = None
        self._browser = None

    def _ensure_browser(self):
        if self._browser is None:
            from playwright.sync_api import sync_playwright

            self._playwright = sync_playwright().start()
            self._browser = self._playwright.chromium.launch(
                headless=self.options.get("headless", True)
            )
        return self._browser

    def fetch(self, url: str) -> FetchResult:
        start = time.monotonic()
        base = {"url": url, "fetcher": self.name, "options": dict(self.options)}
        timeout = int(self.options.get("timeout_ms", 60000))
        page = None
        try:
            page = self._ensure_browser().new_page()
            response = page.goto(url, wait_until="domcontentloaded", timeout=timeout)
            if self.options.get("wait_for_selector"):
                page.wait_for_selector(
                    self.options["wait_for_selector"], timeout=timeout
                )
            html = page.content().encode("utf-8")
            status = response.status if response else None
            return FetchResult(
                **base,
                final_url=page.url,
                outcome=outcome_for_status(status, html),
                http_status=status,
                headers=dict(response.headers) if response else {},
                content_type="text/html; charset=utf-8",
                body=html,
                billed=False,
                elapsed_ms=int((time.monotonic() - start) * 1000),
            )
        except Exception as e:  # Playwright raises its own error types
            return FetchResult(
                **base,
                outcome=Outcome.error,
                error=repr(e),
                elapsed_ms=int((time.monotonic() - start) * 1000),
            )
        finally:
            if page is not None:
                page.close()

    def close(self) -> None:
        if self._browser is not None:
            self._browser.close()
        if self._playwright is not None:
            self._playwright.stop()
        self._browser = self._playwright = None
