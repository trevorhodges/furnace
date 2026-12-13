"""A local browser through Playwright: headless Chromium by default, or real
Chrome with a persistent profile (make_fetcher("chrome")).

One browser per fetcher, used from one thread (Playwright's sync API is not
thread-safe), so max_concurrency is 1.
"""

from __future__ import annotations

import time
from pathlib import Path

from furnace.fetchers.base import Fetcher, outcome_for_status
from furnace.records import FetchResult, Outcome

# A product page has loaded (not a bot check): structured data is present
READY_SELECTOR = 'script[type="application/ld+json"]'


class PlaywrightFetcher(Fetcher):
    """options: headless (default True), channel ("chrome" for installed Chrome),
    user_data_dir (a persistent profile: cookies and history kept between runs),
    wait_for_selector, timeout_ms, settle_ms (pause after load, like a reader),
    challenge_wait_ms: when the first response is a bot check (429/403, as from
    Kasada), how long to let the page solve it and load the real page, which
    is recognised by ready_selector."""

    name = "playwright"
    max_concurrency = 1

    def __init__(self, options=None, sleep=time.sleep, name: str = "playwright"):
        super().__init__(options, sleep)
        self.name = name
        self._playwright = None
        self._context = None
        self._page = None

    def _ensure_context(self):
        if self._context is None:
            from playwright.sync_api import sync_playwright

            self._playwright = sync_playwright().start()
            chromium = self._playwright.chromium
            launch = {"headless": self.options.get("headless", True)}
            if self.options.get("channel") == "chrome":
                # Don't announce automation (navigator.webdriver, the info bar)
                launch["args"] = [
                    "--disable-blink-features=AutomationControlled",
                    "--start-maximized",
                ]
                launch["ignore_default_args"] = ["--enable-automation"]
            if self.options.get("channel"):
                launch["channel"] = self.options["channel"]
            profile = self.options.get("user_data_dir")
            if profile:
                Path(profile).expanduser().mkdir(parents=True, exist_ok=True)
                self._context = chromium.launch_persistent_context(
                    str(Path(profile).expanduser()), no_viewport=True, **launch
                )
            else:
                self._context = chromium.launch(**launch).new_context()
        return self._context

    def fetch(self, url: str) -> FetchResult:
        start = time.monotonic()
        options = {k: v for k, v in self.options.items() if k != "user_data_dir"}
        base = {"url": url, "fetcher": self.name, "options": options}
        timeout = int(self.options.get("timeout_ms", 60000))
        page = on_response = None
        try:
            page = self._tab()
            # The last main-frame document response: after a bot check reloads
            # the page, this is the real one
            navigations = []

            def on_response(r):
                if r.request.is_navigation_request() and r.frame == page.main_frame:
                    navigations.append(r)

            page.on("response", on_response)
            response = page.goto(url, wait_until="domcontentloaded", timeout=timeout)
            challenge_wait = int(self.options.get("challenge_wait_ms", 0))
            if (
                challenge_wait
                and response is not None
                and response.status in (403, 429)
            ):
                try:
                    page.wait_for_selector(
                        self.options.get("ready_selector", READY_SELECTOR),
                        state="attached",
                        timeout=challenge_wait,
                    )
                    page.wait_for_load_state("domcontentloaded")
                except Exception:
                    pass  # still challenged: recorded as blocked below
                if navigations:
                    response = navigations[-1]
            if self.options.get("wait_for_selector"):
                page.wait_for_selector(
                    self.options["wait_for_selector"], timeout=timeout
                )
            if self.options.get("settle_ms"):
                page.wait_for_timeout(int(self.options["settle_ms"]))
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
            if on_response is not None and not page.is_closed():
                page.remove_listener("response", on_response)

    def _tab(self):
        """One tab for the whole run, as a person browsing would use."""
        if self._page is None or self._page.is_closed():
            context = self._ensure_context()
            self._page = context.pages[0] if context.pages else context.new_page()
        return self._page

    def close(self) -> None:
        if self._context is not None:
            browser = self._context.browser
            self._context.close()
            if browser is not None:  # a persistent context has no separate browser
                browser.close()
        if self._playwright is not None:
            self._playwright.stop()
        self._context = self._playwright = self._page = None
