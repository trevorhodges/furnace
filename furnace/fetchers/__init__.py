"""Fetchers: interchangeable ways to download a URL. See base.Fetcher."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional

from furnace.config import Settings
from furnace.fetchers.base import Fetcher

NAMES = ("zyte", "jina", "http", "playwright", "chrome")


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
    if name == "chrome":
        from furnace.fetchers.playwright import PlaywrightFetcher

        # Real Chrome, a visible window, a persistent profile: looks like a person
        options = dict(options or {})
        return PlaywrightFetcher(
            {
                "channel": "chrome",
                "headless": False,
                "user_data_dir": str(
                    chrome_profile(settings, options.pop("profile", None))
                ),
                "challenge_wait_ms": 30000,
                "settle_ms": 2000,
                **options,
            },
            name="chrome",
        )
    raise ValueError(f"unknown fetcher {name!r}; choose from {', '.join(NAMES)}")


def chrome_profile(settings: Settings, profile: Optional[str] = None) -> Path:
    """The chrome fetcher's profile directory. A named profile sits beside the
    default one (chrome-profile-<name>), so vendors fetched at the same time each
    have their own: Chrome runs one process per profile."""
    if not profile:
        return settings.chrome_profile
    if not re.fullmatch(r"[a-z0-9-]+", profile):
        raise ValueError(f"chrome profile name {profile!r}: use a-z, 0-9 and -")
    base = settings.chrome_profile
    return base.with_name(f"{base.name}-{profile}")


__all__ = ["Fetcher", "NAMES", "chrome_profile", "make_fetcher"]
