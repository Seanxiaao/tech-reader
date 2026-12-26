"""Politeness rules (F-8): robots.txt, per-host spacing, retries, conditional GET."""
import pytest

from reader.ingest.fetch import FetchError, Response


def test_robots_txt_is_respected(pipeline, net):
    net.routes["https://x.test/robots.txt"] = "User-agent: *\nDisallow: /private/"
    net.routes["https://x.test/private/a"] = "secret"
    with pytest.raises(FetchError, match="robots"):
        pipeline.fetcher.get("https://x.test/private/a")
    assert net.fetched("https://x.test/private/a") == 0


def test_requests_to_one_host_are_spaced_two_seconds(pipeline, net, sleeps):
    net.routes["https://x.test/a"] = "a"
    net.routes["https://x.test/b"] = "b"
    pipeline.fetcher.get("https://x.test/a")
    pipeline.fetcher.get("https://x.test/b")
    assert sum(sleeps) >= 4.0            # robots -> a -> b, each at least 2 s apart


def test_transient_errors_retry_with_backoff_then_succeed(pipeline, net, sleeps):
    replies = iter([Response("https://x.test/a", 503, b"", {}), Response("https://x.test/a", 200, b"ok", {})])
    net.routes["https://x.test/a"] = lambda url, h: next(replies)
    assert pipeline.fetcher.get("https://x.test/a").text == "ok"
    assert 2 in sleeps                    # first backoff step


def test_permanent_errors_do_not_retry(pipeline, net):
    net.routes["https://x.test/gone"] = (410, "gone")
    with pytest.raises(FetchError, match="410"):
        pipeline.fetcher.get("https://x.test/gone")
    assert net.fetched("https://x.test/gone") == 1


def test_conditional_get_sends_validators_and_handles_304(pipeline, net):
    calls = {"n": 0}

    def feed(url, headers):
        calls["n"] += 1
        if headers.get("If-None-Match") == '"v1"':
            return Response(url, 304, b"", {})
        return Response(url, 200, b"<rss/>", {"etag": '"v1"'})

    net.routes["https://x.test/feed"] = feed
    assert pipeline.fetcher.get("https://x.test/feed", conditional=True).status == 200
    assert not pipeline.fetcher.get("https://x.test/feed", conditional=True).not_modified   # not committed yet
    pipeline.fetcher.commit_validators()
    assert pipeline.fetcher.get("https://x.test/feed", conditional=True).not_modified


def test_crawl_delay_in_robots_txt_is_respected(pipeline, net, sleeps):
    # arXiv asks for 15 s between requests.
    net.routes["https://arxiv.test/robots.txt"] = "User-agent: *\nCrawl-delay: 15\nAllow: /"
    for n in "ab":
        net.routes[f"https://arxiv.test/{n}"] = "x"
        pipeline.fetcher.get(f"https://arxiv.test/{n}")
    assert sleeps == [15.0, 15.0]
