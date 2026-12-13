"""Plain HTTP GET, for vendors that serve complete HTML to ordinary clients."""

from __future__ import annotations

import time

import httpx

from furnace.fetchers.base import Fetcher, outcome_for_status
from furnace.records import FetchResult, Outcome

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)


class HttpFetcher(Fetcher):
    name = "http"
    max_concurrency = 2

    def __init__(self, options=None, client=None, sleep=time.sleep):
        super().__init__(options, sleep)
        self._client = client or httpx.Client(
            timeout=60.0,
            follow_redirects=True,
            headers={
                "User-Agent": self.options.get("user_agent", USER_AGENT),
                "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )

    def fetch(self, url: str) -> FetchResult:
        start = time.monotonic()
        base = {"url": url, "fetcher": self.name, "options": dict(self.options)}
        try:
            response = self._client.get(url)
        except httpx.HTTPError as e:
            return FetchResult(
                **base,
                outcome=Outcome.error,
                error=repr(e),
                elapsed_ms=int((time.monotonic() - start) * 1000),
            )
        return FetchResult(
            **base,
            final_url=str(response.url),
            outcome=outcome_for_status(response.status_code, response.content),
            http_status=response.status_code,
            headers={k.lower(): v for k, v in response.headers.items()},
            content_type=response.headers.get("content-type"),
            body=response.content,
            billed=False,
            elapsed_ms=int((time.monotonic() - start) * 1000),
        )

    def close(self) -> None:
        self._client.close()
