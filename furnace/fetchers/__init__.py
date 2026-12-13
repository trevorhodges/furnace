"""Fetchers: interchangeable ways to download a URL. See base.Fetcher."""

from __future__ import annotations

from typing import Any, Optional

from furnace.config import Settings
from furnace.fetchers.base import Fetcher

NAMES = ("zyte", "jina", "http", "playwright")


def make_fetcher(
    name: str, settings: Settings, options: Optional[dict[str, Any]] = None
) -> Fetcher:
    if name == "zyte":
        from furnace.fetchers.zyte import ZyteFetcher

        return ZyteFetcher(settings.zyte_api_key or "", options)
    if name == "jina":
        from furnace.fetchers.jina import JinaFetcher

        return JinaFetcher(settings.jina_api_key, options)
    if name == "http":
        from furnace.fetchers.http import HttpFetcher

        return HttpFetcher(options)
    if name == "playwright":
        from furnace.fetchers.playwright import PlaywrightFetcher

        return PlaywrightFetcher(options)
    raise ValueError(f"unknown fetcher {name!r}; choose from {', '.join(NAMES)}")


__all__ = ["Fetcher", "NAMES", "make_fetcher"]
