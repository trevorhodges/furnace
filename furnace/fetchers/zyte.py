"""Zyte API (https://docs.zyte.com/zyte-api/): rendered or raw HTML through
Zyte's ban handling. Billed per successful response; bans are free."""

from __future__ import annotations

import base64
import time
from typing import Any, Optional

import httpx

from furnace.fetchers.base import (
    Fetcher,
    FetcherUnavailable,
    backoff_delay,
    outcome_for_status,
)
from furnace.records import FetchResult, Outcome

ENDPOINT = "https://api.zyte.com/v1/extract"
# 520: Zyte couldn't get a ban-free response in time. 521 is meant to be
# permanent, but Zyte's docs say it is sometimes a misflagged ban.
# 429: over the account's rate limit.
RETRY_STATUSES = {429, 520, 521}
# The account can't fetch at all: 401 a bad key, 402 payment, 403 suspended
# (spent credit or a reached spending limit suspends it until topped up).
ACCOUNT_STATUSES = {401, 402, 403}


class ZyteFetcher(Fetcher):
    """options: mode ("browser" or "http"), geolocation, actions, retries."""

    name = "zyte"
    # Zyte spreads requests over its own IPs; the plan's concurrency is the limit
    max_concurrency = 16

    def __init__(self, api_key: str, options=None, client=None, sleep=time.sleep):
        super().__init__(options, sleep)
        if not api_key:
            raise ValueError("ZYTE_API_KEY is not set")
        self._client = client or httpx.Client(timeout=200.0)
        self._auth = (api_key, "")

    def request_body(self, url: str) -> dict[str, Any]:
        mode = self.options.get("mode", "browser")
        body: dict[str, Any] = {"url": url}
        if mode == "browser":
            body["browserHtml"] = True
            if self.options.get("actions"):
                body["actions"] = self.options["actions"]
        elif mode == "http":
            body["httpResponseBody"] = True
            body["httpResponseHeaders"] = True
        else:
            raise ValueError(f"zyte mode must be browser or http, not {mode!r}")
        if self.options.get("geolocation"):
            body["geolocation"] = self.options["geolocation"]
        return body

    def fetch(self, url: str) -> FetchResult:
        body = self.request_body(url)
        retries = int(self.options.get("retries", 3))
        start = time.monotonic()
        result: Optional[FetchResult] = None
        for attempt in range(1, retries + 2):
            result = self._attempt(url, body)
            result.attempts = attempt
            if result.http_status not in RETRY_STATUSES or attempt > retries:
                break
            self._sleep(backoff_delay(attempt))
        assert result is not None
        result.elapsed_ms = int((time.monotonic() - start) * 1000)
        return result

    def _attempt(self, url: str, body: dict[str, Any]) -> FetchResult:
        base = {"url": url, "fetcher": self.name, "options": dict(self.options)}
        try:
            response = self._client.post(ENDPOINT, json=body, auth=self._auth)
        except httpx.HTTPError as e:
            return FetchResult(**base, outcome=Outcome.error, error=repr(e))

        data = _json(response)
        if response.status_code != 200:
            # A Zyte API error (problem+json): the vendor's status is unknown
            detail = f"zyte {response.status_code}: {data.get('title') or ''}"
            if data.get("detail"):
                detail += f" ({data['detail']})"
            if response.status_code in ACCOUNT_STATUSES:
                raise FetcherUnavailable(detail)
            outcome = (
                Outcome.blocked
                if response.status_code in RETRY_STATUSES
                else Outcome.error
            )
            return FetchResult(
                **base,
                outcome=outcome,
                http_status=response.status_code,
                error=detail,
                billed=False,
            )

        if "browserHtml" in data:
            page = data["browserHtml"].encode("utf-8")
            content_type = "text/html; charset=utf-8"
            headers: dict[str, str] = {}
        else:
            page = base64.b64decode(data.get("httpResponseBody") or "")
            headers = {
                h["name"].lower(): h["value"]
                for h in data.get("httpResponseHeaders") or []
            }
            content_type = headers.get("content-type")
        status = data.get("statusCode")
        return FetchResult(
            **base,
            final_url=data.get("url"),
            outcome=outcome_for_status(status, page),
            http_status=status,
            headers=headers,
            content_type=content_type,
            body=page,
            billed=True,
        )

    def close(self) -> None:
        self._client.close()


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}
