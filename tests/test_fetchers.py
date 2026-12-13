import base64
import json

import httpx
import pytest

from furnace.fetchers.base import backoff_delay, outcome_for_status
from furnace.fetchers.jina import JinaFetcher
from furnace.fetchers.zyte import ZyteFetcher
from furnace.records import Outcome

URL = "https://www.costco.com/p/-/chair/4000262413"


def client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.mark.parametrize(
    "status,body,outcome",
    [
        (200, b"<html>", Outcome.ok),
        (200, b"", Outcome.error),
        (404, b"gone", Outcome.not_found),
        (410, b"", Outcome.not_found),
        (403, b"denied", Outcome.blocked),
        (429, b"", Outcome.blocked),
        (500, b"", Outcome.error),
        (None, None, Outcome.error),
    ],
)
def test_outcome_for_status(status, body, outcome):
    assert outcome_for_status(status, body) == outcome


def test_backoff_grows_and_is_capped():
    upper = lambda lo, hi: hi  # noqa: E731
    assert backoff_delay(1, upper) == 9.0
    assert backoff_delay(2, upper) == 15.0
    assert backoff_delay(10, upper) == 63.0


def test_zyte_browser_page():
    def handler(request):
        sent = json.loads(request.content)
        assert sent == {"url": URL, "browserHtml": True, "geolocation": "US"}
        assert request.headers["authorization"].startswith("Basic ")
        return httpx.Response(
            200, json={"url": URL + "?x", "statusCode": 200, "browserHtml": "<html>é"}
        )

    f = ZyteFetcher("key", {"geolocation": "US"}, client=client(handler))
    r = f.fetch(URL)
    assert r.outcome == Outcome.ok
    assert r.body == "<html>é".encode()
    assert r.final_url == URL + "?x"
    assert r.billed is True


def test_zyte_http_mode_decodes_body_and_headers():
    def handler(request):
        assert json.loads(request.content)["httpResponseBody"] is True
        return httpx.Response(
            200,
            json={
                "url": URL,
                "statusCode": 404,
                "httpResponseBody": base64.b64encode(b"missing").decode(),
                "httpResponseHeaders": [{"name": "Content-Type", "value": "text/html"}],
            },
        )

    r = ZyteFetcher("key", {"mode": "http"}, client=client(handler)).fetch(URL)
    assert r.outcome == Outcome.not_found
    assert r.body == b"missing"
    assert r.content_type == "text/html"


def test_zyte_retries_bans_then_reports_blocked_unbilled():
    calls, waits = [], []

    def handler(request):
        calls.append(1)
        return httpx.Response(520, json={"title": "Website Ban", "status": 520})

    f = ZyteFetcher("key", {"retries": 2}, client=client(handler), sleep=waits.append)
    r = f.fetch(URL)
    assert len(calls) == 3 and len(waits) == 2
    assert r.outcome == Outcome.blocked
    assert r.attempts == 3
    assert r.billed is False
    assert "Website Ban" in r.error


def test_zyte_retry_can_succeed():
    responses = iter(
        [
            httpx.Response(520, json={"title": "Website Ban"}),
            httpx.Response(200, json={"statusCode": 200, "browserHtml": "<p>"}),
        ]
    )
    f = ZyteFetcher("key", client=client(lambda r: next(responses)), sleep=lambda s: 0)
    r = f.fetch(URL)
    assert r.outcome == Outcome.ok and r.attempts == 2


def test_zyte_needs_a_key():
    with pytest.raises(ValueError):
        ZyteFetcher("")


def test_jina_without_key_reads_vendor_status():
    def handler(request):
        assert str(request.url) == "https://r.jina.ai/" + URL
        assert request.headers["x-respond-with"] == "html"
        assert "authorization" not in request.headers
        return httpx.Response(
            200,
            json={
                "code": 200,
                "data": {
                    "html": "<html>",
                    "finalUrl": URL + "/",
                    "httpStatus": 200,
                    "usage": {"tokens": 42},
                },
            },
        )

    f = JinaFetcher(None, client=client(handler))
    assert f.max_concurrency == 1  # the keyless rate limit
    r = f.fetch(URL)
    assert r.outcome == Outcome.ok
    assert r.final_url == URL + "/"
    assert r.billed is False
    assert r.options["api_key"] is False
    assert r.headers["x-jina-tokens"] == "42"


def test_jina_key_and_options_become_headers():
    def handler(request):
        assert request.headers["authorization"] == "Bearer jina-secret-123"
        assert request.headers["x-engine"] == "browser"
        assert request.headers["x-wait-for-selector"] == "#main"
        return httpx.Response(200, json={"data": {"html": "x", "httpStatus": 403}})

    f = JinaFetcher(
        "jina-secret-123",
        {"engine": "browser", "wait_for_selector": "#main"},
        client=client(handler),
    )
    r = f.fetch(URL)
    assert r.outcome == Outcome.blocked  # the vendor's 403, seen through Jina
    assert (
        "jina-secret-123" not in r.model_dump_json()
    )  # the key itself is never recorded


def test_jina_error_is_reported_not_raised():
    def handler(request):
        return httpx.Response(401, json={"code": 401, "message": "needs a key"})

    r = JinaFetcher(None, client=client(handler), sleep=lambda s: 0).fetch(URL)
    assert r.outcome == Outcome.error
    assert "needs a key" in r.error
    assert r.attempts == 1  # 401 is not worth retrying


def test_chrome_profiles_are_named_beside_the_default(tmp_path):
    from furnace.config import Settings
    from furnace.fetchers import chrome_profile, make_fetcher

    settings = Settings(chrome_profile=tmp_path / "chrome-profile")
    assert chrome_profile(settings) == tmp_path / "chrome-profile"
    assert chrome_profile(settings, "westelm") == tmp_path / "chrome-profile-westelm"
    with pytest.raises(ValueError):
        chrome_profile(settings, "../elsewhere")
    fetcher = make_fetcher("chrome", settings, {"profile": "westelm"})
    assert fetcher.options["user_data_dir"] == str(tmp_path / "chrome-profile-westelm")
    assert "profile" not in fetcher.options
