"""End to end through the pipeline with a fake network."""
import json
from datetime import datetime, timedelta, timezone

from reader import db, sources
from reader.cli import DEFAULT_SOURCES
from reader.ingest.fetch import Response

from conftest import SENTENCES, add_source, article_html, rss, teaser_html

FEED = "https://blog.test/feed"


def posts(n, start=0):
    return [{"title": f"Post {i}", "link": f"https://blog.test/p{i}"} for i in range(start, start + n)]


def serve_articles(net, items):
    for it in items:
        net.routes[it["link"]] = article_html(it["title"])


def items(conn):
    return conn.execute("SELECT * FROM items ORDER BY published_at DESC").fetchall()


def test_first_run_takes_ten_newest_and_remembers_the_rest(pipeline, conn, net):
    feed_items = posts(12)
    net.routes[FEED] = rss(feed_items)
    serve_articles(net, feed_items)
    add_source(conn, "blog", FEED)

    [report] = pipeline.run(force=True)
    assert report.ok and report.added == 10 and report.skipped_first_run == 2
    rows = items(conn)
    assert [r["title"] for r in rows][:2] == ["Post 0", "Post 1"]
    assert all(r["content_source"] == "extracted" and r["extraction_status"] == "ok" for r in rows)

    # Next run: one new post on top; the two skipped ones must not come back.
    net.routes[FEED] = rss(posts(1, start=99) + feed_items)
    serve_articles(net, posts(1, start=99))
    [report] = pipeline.run(force=True)
    assert report.added == 1 and report.skipped_first_run == 0
    assert len(items(conn)) == 11


def test_item_is_complete_and_paragraphs_are_searchable(pipeline, conn, net):
    net.routes[FEED] = rss(posts(1))
    serve_articles(net, posts(1))
    add_source(conn, "blog", FEED)
    pipeline.run(force=True)

    [row] = items(conn)
    assert row["word_count"] > 150 and row["lang"] == "en" and row["state"] == "inbox"
    assert pipeline.blobs.exists(row["raw_blob_key"])        # A-3: original HTML archived
    paras = conn.execute("SELECT * FROM paragraphs WHERE item_id = ? ORDER BY idx", (row["id"],)).fetchall()
    assert paras and all(f'data-pid="{p["pid"]}"' in row["content_html"] for p in paras)
    assert any(p["kind"] == "pre" for p in paras)
    hits = conn.execute("SELECT item_id FROM items_fts WHERE items_fts MATCH 'fsync'").fetchall()
    assert [h["item_id"] for h in hits] == [row["id"]]


def test_redirect_and_canonical_dedupe_across_sources(pipeline, conn, net):
    # Same article reachable from two feeds under different URLs (e.g. DeepMind -> blog.google).
    net.routes["https://a.test/feed"] = rss([{"title": "X", "link": "https://a.test/x"}])
    net.routes["https://b.test/feed"] = rss([{"title": "X", "link": "https://b.test/x?utm_source=rss"}])
    net.redirects["https://a.test/x"] = "https://final.test/x"
    net.routes["https://final.test/x"] = article_html("X", canonical="https://final.test/x")
    net.routes["https://b.test/x?utm_source=rss"] = article_html("X", canonical="https://final.test/x/")
    add_source(conn, "a", "https://a.test/feed")
    add_source(conn, "b", "https://b.test/feed")

    reports = {r.slug: r for r in pipeline.run(force=True)}
    assert reports["a"].added == 1 and reports["b"].duplicates == 1
    [row] = items(conn)
    assert row["canonical_url"] == "https://final.test/x"


def test_teaser_page_falls_back_to_feed_content_then_summary(pipeline, conn, net):
    full = "".join(f"<p>{s} {s} {s}</p>" for s in SENTENCES * 3)
    net.routes[FEED] = rss([{"title": "Has feed body", "link": "https://blog.test/a", "content": full},
                            {"title": "Teaser only", "link": "https://blog.test/b"}])
    net.routes["https://blog.test/a"] = teaser_html("A")
    net.routes["https://blog.test/b"] = teaser_html("B")
    add_source(conn, "blog", FEED)
    pipeline.run(force=True)

    by_title = {r["title"]: r for r in items(conn)}
    assert by_title["Has feed body"]["content_source"] == "feed"
    assert by_title["Has feed body"]["extraction_status"].startswith("feed_fallback:")
    assert by_title["Teaser only"]["content_source"] == "summary_only"
    assert by_title["Teaser only"]["summary"] == SENTENCES[0]


def test_one_broken_source_does_not_stop_the_others(pipeline, conn, net):
    net.routes[FEED] = rss(posts(1))
    serve_articles(net, posts(1))
    net.routes["https://down.test/feed"] = (500, "oops")
    add_source(conn, "blog", FEED)
    add_source(conn, "down", "https://down.test/feed")

    reports = {r.slug: r for r in pipeline.run(force=True)}
    assert reports["blog"].added == 1 and not reports["down"].ok
    down = db.source_by_slug(conn, "down")
    assert down["fail_count"] == 1 and "500" in down["last_error"]


def test_failed_article_is_retried_next_run(pipeline, conn, net):
    net.routes[FEED] = rss(posts(1))
    add_source(conn, "blog", FEED)
    net.routes["https://blog.test/p0"] = (500, "flaky")
    [r] = pipeline.run(force=True)
    assert r.failed == 1 and not items(conn)

    net.routes["https://blog.test/p0"] = article_html("Post 0")
    [r] = pipeline.run(force=True)
    assert r.added == 1


def test_not_modified_feed_is_cheap(pipeline, conn, net):
    def feed(url, headers):
        if headers.get("If-None-Match") == '"v1"':
            return Response(url, 304, b"", {})
        return Response(url, 200, rss(posts(1)).encode(), {"etag": '"v1"'})
    net.routes[FEED] = feed
    serve_articles(net, posts(1))
    add_source(conn, "blog", FEED)
    pipeline.run(force=True)
    [r] = pipeline.run(force=True)
    assert r.not_modified and r.added == 0


def test_failed_article_is_retried_even_if_the_feed_is_unchanged(pipeline, conn, net):
    def feed(url, headers):
        if headers.get("If-None-Match") == '"v1"':
            return Response(url, 304, b"", {})
        return Response(url, 200, rss(posts(1)).encode(), {"etag": '"v1"'})
    net.routes[FEED] = feed
    net.routes["https://blog.test/p0"] = (500, "flaky")
    add_source(conn, "blog", FEED)
    [r] = pipeline.run(force=True)
    assert r.failed == 1

    serve_articles(net, posts(1))
    [r] = pipeline.run(force=True)
    assert not r.not_modified and r.added == 1
    [r] = pipeline.run(force=True)
    assert r.not_modified                                    # all stored: now 304 is fine


def test_posts_over_the_per_run_cap_are_not_lost_to_a_304(pipeline, conn, net):
    current = {"items": posts(1), "etag": '"v1"'}

    def feed(url, headers):
        if headers.get("If-None-Match") == current["etag"]:
            return Response(url, 304, b"", {})
        return Response(url, 200, rss(current["items"]).encode(), {"etag": current["etag"]})
    net.routes[FEED] = feed
    serve_articles(net, posts(26))
    add_source(conn, "blog", FEED)
    pipeline.run(force=True)
    current.update(items=posts(26), etag='"v2"')
    assert [pipeline.run(force=True)[0].added for _ in range(2)] == [20, 5]


def test_summary_holding_the_whole_post_is_not_a_length_check(pipeline, conn, net):
    # Simon Willison, Marc Brooker, Hamel Husain: <description> carries the full article.
    whole = " ".join(SENTENCES * 5)
    net.routes[FEED] = rss([{"title": "Page ok", "link": "https://blog.test/a", "summary": whole},
                            {"title": "Page is a teaser", "link": "https://blog.test/b", "summary": whole}])
    net.routes["https://blog.test/a"] = article_html("A")
    net.routes["https://blog.test/b"] = teaser_html("B")
    add_source(conn, "blog", FEED)
    pipeline.run(force=True)
    by_title = {r["title"]: r for r in items(conn)}
    assert by_title["Page ok"]["content_source"] == "extracted"
    assert by_title["Page ok"]["summary"] == SENTENCES[0]     # the page's description, not the whole post
    assert by_title["Page is a teaser"]["content_source"] == "feed"


def test_category_page_uses_the_articles_own_title(pipeline, conn, net):
    # Discord and Stripe link text: "Engineering & Developers <title>", "2026.12.15 <title>".
    net.routes["https://site.test/eng"] = '<a href="/blog/x"><span>2026.12.15</span> Mirroring</a>'
    net.routes["https://site.test/blog/x"] = article_html("Mirroring")
    add_source(conn, "cat", "https://site.test/eng", adapter="category_page",
               config={"link_pattern": r"^https://site\.test/blog/.+$"})
    pipeline.run(force=True)
    assert [r["title"] for r in items(conn)] == ["Mirroring"]


def _downgrade(conn):
    """Make every item look like one the old validator rejected."""
    with db.tx(conn):
        conn.execute("""UPDATE items SET content_html=NULL, content_text=NULL, word_count=0,
                        content_source='summary_only', extraction_status='summary_not_found'""")
        conn.execute("DELETE FROM paragraphs")
        conn.execute("DELETE FROM items_fts")


def test_reextract_repairs_items_from_archived_html_without_network(pipeline, conn, net):
    net.routes[FEED] = rss(posts(1))
    serve_articles(net, posts(1))
    add_source(conn, "blog", FEED)
    pipeline.run(force=True)
    [before] = items(conn)
    pids = [r["pid"] for r in conn.execute("SELECT pid FROM paragraphs ORDER BY idx")]
    _downgrade(conn)
    n_calls = len(net.calls)

    assert pipeline.reextract() == {"blog": {"extracted": 1}}
    [after] = items(conn)
    assert len(net.calls) == n_calls
    assert after["id"] == before["id"] and after["content_html"] == before["content_html"]
    assert [r["pid"] for r in conn.execute("SELECT pid FROM paragraphs ORDER BY idx")] == pids
    assert len(conn.execute("SELECT 1 FROM items_fts WHERE items_fts MATCH 'fsync'").fetchall()) == 1


def test_reextract_never_replaces_content_with_worse_or_breaks_highlights(pipeline, conn, net):
    full = "".join(f"<p>{s} {s} {s}</p>" for s in SENTENCES * 3)
    net.routes[FEED] = rss([{"title": "Feed body", "link": "https://blog.test/a", "content": full},
                            {"title": "Highlighted", "link": "https://blog.test/p0"}])
    net.routes["https://blog.test/a"] = teaser_html("A")
    net.routes["https://blog.test/p0"] = article_html("Highlighted")
    add_source(conn, "blog", FEED)
    pipeline.run(force=True)
    before = {r["title"]: dict(r) for r in items(conn)}
    hid = before["Highlighted"]["id"]
    conn.execute("INSERT INTO highlights VALUES ('h1', ?, 'p1-x', 0, 4, 'Raft', NULL, '', '', NULL)", (hid,))

    assert pipeline.reextract() == {"blog": {"kept_better_content": 1, "kept_has_highlights": 1}}
    assert {r["title"]: dict(r) for r in items(conn)} == before


def test_category_page_source_and_follow_link(pipeline, conn, net):
    net.routes["https://site.test/category/eng"] = (
        '<a href="/blog/deep-dive">Deep dive</a><a href="/about">About</a>')
    net.routes["https://site.test/blog/deep-dive"] = (
        teaser_html("Deep dive") + '<a href="https://site.test/analyses/full-report">Full analysis</a>')
    net.routes["https://site.test/analyses/full-report"] = article_html("Full report")
    add_source(conn, "cat", "https://site.test/category/eng", adapter="category_page",
               config={"link_pattern": r"^https://site\.test/blog/[a-z0-9-]+$",
                       "fetch": {"follow_link": r"/analyses/"}})
    [r] = pipeline.run(force=True)
    assert r.added == 1
    [row] = items(conn)
    assert row["title"] == "Deep dive" and row["content_source"] == "extracted"
    assert json.loads(row["meta_json"])["content_url"] == "https://site.test/analyses/full-report"


def test_category_page_with_no_matching_links_marks_source_failed(pipeline, conn, net):
    net.routes["https://site.test/category/eng"] = "<html><body>Access denied</body></html>"
    add_source(conn, "cat", "https://site.test/category/eng", adapter="category_page",
               config={"link_pattern": r"^https://site\.test/blog/.+$"})
    [r] = pipeline.run(force=True)
    assert not r.ok and "no article links" in r.error


def test_manual_import_lands_in_later(pipeline, conn, net):
    net.routes["https://elsewhere.test/great-post"] = article_html("Great post")
    status, item_id = pipeline.import_url("https://elsewhere.test/great-post")
    assert status == "ok" and item_id
    row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    assert row["state"] == "later"


def test_sources_yaml_in_repo_is_valid():
    from pathlib import Path
    cfg = Path(__file__).resolve().parents[2] / "config" / "sources.yaml"
    loaded = sources.load(cfg)
    assert len(loaded) >= 20 and len({s["slug"] for s in loaded}) == len(loaded)


def test_sync_disables_removed_sources(conn):
    sources.sync(conn, [{"slug": "a", "name": "A", "adapter": "rss", "tier": "blog", "url": "https://a/f"},
                        {"slug": "b", "name": "B", "adapter": "rss", "tier": "blog", "url": "https://b/f"}])
    result = sources.sync(conn, [{"slug": "a", "name": "A", "adapter": "rss", "tier": "blog", "url": "https://a/f"}])
    assert result == {"synced": 1, "disabled": 1}
    assert [s["slug"] for s in db.list_sources(conn)] == ["a"]


def test_same_title_from_another_source_is_a_duplicate(pipeline, conn, net):
    title = "Rapidly scaling storage"
    def add(slug, title, date):
        url = f"https://{slug}.test/p"
        add_source(conn, slug, f"https://{slug}.test/feed")
        net.routes[f"https://{slug}.test/feed"] = rss([{"title": title, "link": url, "date": date}])
        net.routes[url] = article_html(title)
        return pipeline.run([slug])[0]
    day = datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert add("first", title, day).added == 1
    assert add("mirror", "Rapidly Scaling: Storage!", day + timedelta(days=3)).duplicates == 1
    assert add("part-two", title + " (Part II)", day).added == 1       # similar is not the same
    assert add("later", title, day + timedelta(days=30)).added == 1    # a yearly series, say
    net.routes["https://mine.test/p"] = article_html(title)
    assert pipeline.import_url("https://mine.test/p")[0] == "ok"       # imports are deliberate


def test_opml_export_reads_back(tmp_path):
    listed = sources.load(DEFAULT_SOURCES)
    xml, skipped = sources.to_opml(listed)
    back = {s["url"] for s in sources.from_opml(xml)["sources"]}
    assert back == {u for s in listed if s["adapter"] == "rss" for u in (s.get("config") or {}).get("feed_urls") or [s["url"]]}
    assert set(skipped) == {s["name"] for s in listed if s["adapter"] == "category_page"}


def test_refused_page_uses_the_full_text_in_the_feed(pipeline, conn, net):
    add_source(conn, "blog", FEED)
    whole = "".join(f"<p>Part {i}. {' '.join(SENTENCES)}</p>" for i in range(4)) + '<img src="https://blog.test/a.png">'
    net.routes[FEED] = rss([{"title": "Whole post", "link": "https://blog.test/whole?source=rss", "content": whole},
                            {"title": "Teaser only", "link": "https://blog.test/teaser"}])
    net.routes["https://blog.test/whole?source=rss"] = net.routes["https://blog.test/teaser"] = (403, "", {})
    report = pipeline.run(["blog"])[0]
    assert (report.added, report.failed) == (1, 1)                     # a teaser is no article; tried again later
    item = conn.execute("SELECT * FROM items").fetchone()
    assert (item["content_source"], item["canonical_url"]) == ("feed", "https://blog.test/whole")
    assert item["raw_blob_key"] is None and SENTENCES[0] in item["content_text"]
    assert conn.execute("SELECT COUNT(*) FROM images").fetchone()[0] == 1
    assert pipeline.reextract() == {}
    assert pipeline.run(["blog"])[0].added == 0
