"""Retries, the give-up window and falling back to the next fetch plan."""

from __future__ import annotations

from furnace.bronze import BronzeStore, FilesystemBackend
from furnace.catalog import FileCatalog
from furnace.discovery.model import FetchPlan
from furnace.fetch import Pacer, run_fetch, run_plans
from furnace.fetchers.base import Fetcher
from furnace.records import FetchResult, Outcome
from furnace.vendors.base import has_product_json_ld

GOOD = (
    b'<html><script type="application/ld+json">{"@type": "BreadcrumbList"}</script>'
    b'<script type="application/ld+json">{"@context": "https://schema.org",'
    b' "@type": "ProductGroup", "name": "Sofa"}</script></html>'
)
HALF = b'<html><script type="application/ld+json">{"@type": "BreadcrumbList"}</script>'


class Scripted(Fetcher):
    """Answers each URL from a list of (outcome, body), one per call; the last
    answer repeats."""

    def __init__(self, name, script=None, default=(Outcome.ok, GOOD)):
        super().__init__()
        self.name = name
        self.script = {k: list(v) for k, v in (script or {}).items()}
        self.default = default
        self.calls: list[str] = []

    def fetch(self, url):
        self.calls.append(url)
        answers = self.script.get(url)
        outcome, body = (
            (answers.pop(0) if len(answers) > 1 else answers[0])
            if answers
            else self.default
        )
        return FetchResult(
            url=url,
            fetcher=self.name,
            outcome=outcome,
            http_status={Outcome.ok: 200, Outcome.not_found: 404}.get(outcome, 403),
            body=body if outcome == Outcome.ok else None,
        )


def url(i):
    return f"https://www.westelm.com/products/sofa-{i}/"


def setup(tmp_path):
    return BronzeStore(FilesystemBackend(tmp_path)), FileCatalog(tmp_path)


def fetch(tmp_path, fetcher, urls, **kw):
    store, catalog = setup(tmp_path)
    kw.setdefault("sleep", lambda s: None)
    kw.setdefault("retry_wait", lambda n: 0)
    return run_fetch(
        urls,
        vendor="westelm",
        fetcher=fetcher,
        store=store,
        catalog=catalog,
        concurrency=1,
        **kw,
    )


def test_product_json_ld_marks_a_complete_page():
    assert has_product_json_ld(GOOD)
    assert has_product_json_ld(GOOD.replace(b"ProductGroup", b"Product"))
    assert not has_product_json_ld(HALF)
    # the word in the page's text or in another script isn't the marker
    assert not has_product_json_ld(b'<p>"@type": "Product"</p>' + HALF)


def test_a_failing_page_is_retried_until_ok(tmp_path):
    f = Scripted(
        "zyte",
        {url(1): [(Outcome.blocked, None), (Outcome.error, None), (Outcome.ok, GOOD)]},
    )
    waits = []
    records = fetch(tmp_path, f, [url(1)], attempts=3, retry_wait=waits.append)
    assert [r.outcome for r in records] == [Outcome.blocked, Outcome.error, Outcome.ok]
    assert waits == [1, 2]  # a backoff before each retry


def test_retries_stop_at_attempts_and_the_page_stays_failed(tmp_path):
    f = Scripted("zyte", {url(1): [(Outcome.blocked, None)]})
    records = fetch(tmp_path, f, [url(1)], attempts=3)
    assert len(records) == 3 and records[-1].outcome == Outcome.blocked


def test_not_found_is_an_answer_and_is_not_retried(tmp_path):
    f = Scripted("zyte", {url(1): [(Outcome.not_found, None)]})
    assert len(fetch(tmp_path, f, [url(1)], attempts=3)) == 1


def test_an_incomplete_page_counts_as_blocked_and_is_retried(tmp_path):
    f = Scripted("zyte", {url(1): [(Outcome.ok, HALF), (Outcome.ok, GOOD)]})
    records = fetch(tmp_path, f, [url(1)], attempts=3, complete=has_product_json_ld)
    assert [r.outcome for r in records] == [Outcome.blocked, Outcome.ok]
    assert "incomplete" in records[0].error
    assert records[0].object_key is None  # only good pages are stored
    assert records[1].object_key


def test_a_high_failure_rate_stops_a_run_even_without_failures_in_a_row(tmp_path):
    # every other page blocked: never 2 failures in a row, but half the window
    script = {url(i): [(Outcome.blocked, None)] for i in range(0, 40, 2)}
    f = Scripted("chrome", script)
    pacer = Pacer(0, stop_after_failures=5, give_up_above=0.25, give_up_window=8)
    records = fetch(tmp_path, f, [url(i) for i in range(40)], pacer=pacer)
    assert pacer.stopped and "of the last 8" in pacer.reason
    assert len(records) == 8  # stopped as soon as the window filled


def test_plans_fall_back_when_the_first_gives_up(tmp_path):
    store, catalog = setup(tmp_path)
    urls = [url(i) for i in range(10)]
    # Zyte fails pages 0-3 every time: 4 of the first 5 > 25%
    zyte = Scripted("zyte", {u: [(Outcome.blocked, None)] for u in urls[:4]})
    chrome = Scripted("chrome")
    fetchers = {"zyte": zyte, "chrome": chrome}
    plans = [
        FetchPlan(
            fetcher="zyte", delay_s=0, attempts=2, give_up_above=0.25, give_up_window=5
        ),
        FetchPlan(fetcher="chrome", delay_s=0),
    ]
    records, left = run_plans(
        urls,
        plans,
        open_fetcher=lambda plan: fetchers[plan.fetcher],
        vendor="westelm",
        store=store,
        catalog=catalog,
        complete=has_product_json_ld,
        sleep=lambda s: None,
        retry_wait=lambda n: 0,
    )
    assert left == []
    # Zyte tried 5 pages (2 tries each for the 4 failing), then gave up
    assert zyte.calls == [u for u in urls[:4] for _ in (1, 2)] + [urls[4]]
    # Chrome got the 4 Zyte failed and the 5 it never tried, not the one it got
    assert chrome.calls == urls[:4] + urls[5:]
    entries = {e.url: e for e in catalog.entries("westelm")}
    assert all(entries[u].last_ok_at for u in urls)


def test_plans_stop_with_the_pages_left_when_the_last_gives_up(tmp_path):
    store, catalog = setup(tmp_path)
    urls = [url(i) for i in range(6)]
    blocked = {u: [(Outcome.blocked, None)] for u in urls}
    plans = [
        FetchPlan(fetcher="zyte", delay_s=0, give_up_above=0.5, give_up_window=2),
        FetchPlan(fetcher="chrome", delay_s=0, stop_after_failures=2),
    ]
    fetchers = {p.fetcher: Scripted(p.fetcher, blocked) for p in plans}
    records, left = run_plans(
        urls,
        plans,
        open_fetcher=lambda plan: fetchers[plan.fetcher],
        vendor="westelm",
        store=store,
        catalog=catalog,
        sleep=lambda s: None,
        retry_wait=lambda n: 0,
    )
    assert left == urls  # nothing settled; all stay due
    assert len(records) == 4  # 2 per plan before each gave up


def test_a_plan_that_finishes_ends_the_run(tmp_path):
    store, catalog = setup(tmp_path)
    zyte, chrome = Scripted("zyte"), Scripted("chrome")
    fetchers = {"zyte": zyte, "chrome": chrome}
    plans = [FetchPlan(fetcher="zyte", delay_s=0), FetchPlan(fetcher="chrome")]
    records, left = run_plans(
        [url(1), url(2)],
        plans,
        open_fetcher=lambda plan: fetchers[plan.fetcher],
        vendor="westelm",
        store=store,
        catalog=catalog,
        sleep=lambda s: None,
    )
    assert left == [] and len(records) == 2 and chrome.calls == []


def test_an_unavailable_fetcher_halts_the_run_without_falling_back(tmp_path):
    from furnace.fetchers.base import FetcherUnavailable

    class OutOfCredit(Scripted):
        def fetch(self, url):
            if len(self.calls) >= 2:
                self.calls.append(url)
                raise FetcherUnavailable("zyte 403: account suspended")
            return super().fetch(url)

    store, catalog = setup(tmp_path)
    urls = [url(i) for i in range(6)]
    zyte, chrome = OutOfCredit("zyte"), Scripted("chrome")
    fetchers = {"zyte": zyte, "chrome": chrome}
    plans = [
        FetchPlan(fetcher="zyte", delay_s=0, attempts=3, give_up_above=0.25),
        FetchPlan(fetcher="chrome", delay_s=0),
    ]
    halted = []
    records, left = run_plans(
        urls,
        plans,
        open_fetcher=lambda plan: fetchers[plan.fetcher],
        vendor="westelm",
        store=store,
        catalog=catalog,
        sleep=lambda s: None,
        retry_wait=lambda n: 0,
        on_halt=halted.append,
    )
    assert [r.outcome for r in records] == [Outcome.ok, Outcome.ok]
    assert left == urls[2:] and chrome.calls == []
    assert halted and "account suspended" in halted[0]
    assert len(zyte.calls) == 3  # no retries once it's out: one call, then halt


def test_zyte_account_errors_raise_and_rate_limits_retry():
    import httpx
    import pytest

    from furnace.fetchers.base import FetcherUnavailable
    from furnace.fetchers.zyte import ZyteFetcher

    def client(status, body):
        return httpx.Client(
            transport=httpx.MockTransport(lambda req: httpx.Response(status, json=body))
        )

    suspended = {"type": "/auth/account-suspended", "title": "Account Suspended"}
    z = ZyteFetcher("key", {"retries": 2}, client=client(403, suspended))
    with pytest.raises(FetcherUnavailable, match="Account Suspended"):
        z.fetch(url(1))

    slept = []
    limited = {"type": "/limits/over-user-limit", "title": "User Rate Limit"}
    z = ZyteFetcher(
        "key", {"retries": 2}, client=client(429, limited), sleep=slept.append
    )
    result = z.fetch(url(1))
    assert result.attempts == 3 and len(slept) == 2
    assert result.outcome == Outcome.blocked and result.billed is False
