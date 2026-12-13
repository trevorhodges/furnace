"""Jina Reader (https://jina.ai/reader): the page's outerHTML via r.jina.ai.

Works without an API key at a low rate limit. An API key (JINA_API_KEY) raises
the limit and is required for engine="browser". Billed in tokens with a key.
"""

from __future__ import annotations

import time
from typing import Any, Optional

import httpx

from furnace.fetchers.base import Fetcher, backoff_delay, outcome_for_status
from furnace.records import FetchResult, Outcome

ENDPOINT = "https://r.jina.ai/"
RETRY_STATUSES = {429, 502, 503, 504}  # Jina's own throttling and gateway faults


class JinaFetcher(Fetcher):
    """options: engine ("browser", "curl"; default: Jina's choice), timeout,
    wait_for_selector, proxy (country code), retries."""

    name = "jina"

    def __init__(
        self, api_key: Optional[str] = None, options=None, client=None, sleep=time.sleep
    ):
        super().__init__(options, sleep)
        self._api_key = api_key or None
        # Without a key Jina allows about 20 requests a minute
        self.max_concurrency = 4 if self._api_key else 1
        self._client = client or httpx.Client(timeout=200.0)

    def request_headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "X-Respond-With": "html",
            "X-No-Cache": "true",
        }
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        names = {
            "engine": "X-Engine",
            "timeout": "X-Timeout",
            "wait_for_selector": "X-Wait-For-Selector",
            "proxy": "X-Proxy",
        }
        for option, header in names.items():
            if self.options.get(option) is not None:
                headers[header] = str(self.options[option])
        return headers

    def fetch(self, url: str) -> FetchResult:
        retries = int(self.options.get("retries", 3))
        start = time.monotonic()
        result: Optional[FetchResult] = None
        for attempt in range(1, retries + 2):
            result, retry = self._attempt(url)
            result.attempts = attempt
            if not retry or attempt > retries:
                break
            self._sleep(backoff_delay(attempt))
        assert result is not None
        result.elapsed_ms = int((time.monotonic() - start) * 1000)
        return result

    def _attempt(self, url: str) -> tuple[FetchResult, bool]:
        base: dict[str, Any] = {
            "url": url,
            "fetcher": self.name,
            "options": {**self.options, "api_key": bool(self._api_key)},
        }
        try:
            response = self._client.get(ENDPOINT + url, headers=self.request_headers())
        except httpx.HTTPError as e:
            return FetchResult(**base, outcome=Outcome.error, error=repr(e)), True

        try:
            payload = response.json()
        except ValueError:
            payload = {}
        data = payload.get("data") if isinstance(payload, dict) else None
        if response.status_code != 200 or not isinstance(data, dict):
            message = payload.get("message") if isinstance(payload, dict) else None
            error = f"jina {response.status_code}: {message or response.text[:200]}"
            retry = response.status_code in RETRY_STATUSES
            return FetchResult(**base, outcome=Outcome.error, error=error), retry

        page = (data.get("html") or "").encode("utf-8")
        status = data.get("httpStatus")
        usage = data.get("usage") or {}
        return (
            FetchResult(
                **base,
                final_url=data.get("finalUrl") or data.get("url"),
                outcome=outcome_for_status(status, page),
                http_status=status,
                content_type="text/html; charset=utf-8",
                body=page,
                billed=bool(self._api_key),
                headers={"x-jina-tokens": str(usage.get("tokens", ""))},
            ),
            False,
        )

    def close(self) -> None:
        self._client.close()
