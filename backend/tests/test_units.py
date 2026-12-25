"""Pure functions: URL normalization, paragraph ids, validation, adapters' parsing."""
from reader.ingest import extract as ex
from reader.ingest.adapters.category_page import extract_links
from reader.ingest.adapters.rss import apply_filters, parse_feed
from reader.ingest.normalize import normalize
from reader.ingest.urls import normalize_url

from conftest import SENTENCES, article_html, paragraph, rss, teaser_html


# ---------- urls ----------

def test_normalize_url_strips_tracking_fragment_slash_and_www():
    assert normalize_url("http://WWW.Example.com/blog/post/?utm_source=x&id=7#top") == \
        "https://example.com/blog/post?id=7"


# ---------- normalize ----------

def test_paragraph_ids_are_stable_and_content_addressed():
    html = "<h2>Intro</h2><p>Alpha beta gamma.</p><pre><pre>x = 1\ny = 2</pre></pre><ul><li>one</li><li>two</li></ul>"
    _, text, blocks = normalize(html)
    assert [b.kind for b in blocks] == ["h2", "p", "pre", "li", "li"]
    assert blocks[2].text == "x = 1\ny = 2"                 # nested <pre> flattened, newlines kept
    _, _, again = normalize(html)
    assert [b.pid for b in blocks] == [b.pid for b in again]
    _, _, changed = normalize(html.replace("Alpha", "Omega"))
    assert changed[1].pid != blocks[1].pid and changed[0].pid == blocks[0].pid
    assert "Alpha beta gamma." in text


def test_normalized_html_carries_data_pid():
    content_html, _, blocks = normalize("<p>Hello world.</p>")
    assert f'data-pid="{blocks[0].pid}"' in content_html


# ---------- validate / extract ----------

def test_full_article_extracts_ok_and_drops_navigation():
    r = ex.extract(article_html("Raft at scale"), "https://x.test/a", summary=SENTENCES[0])
    assert r.ok and r.method == "trafilatura"
    assert "Careers" not in r.html and "Privacy" not in r.html


def test_teaser_page_fails_validation():
    r = ex.extract(teaser_html("Teaser"), "https://x.test/t", summary=SENTENCES[0])
    assert not r.ok and r.status == "too_short"


def test_validate_rejects_wrong_part_of_page():
    body = "<p>" + " ".join(["Unrelated cookie banner and newsletter text."] * 40) + "</p>"
    assert ex.validate(body, "Raft elects a leader by majority vote and uses terms to detect stale leaders.") \
        == "summary_not_found"


def test_validate_rejects_link_farms():
    body = "<ul>" + "".join(f"<li><a href='/p{i}'>{paragraph(i, 1)}</a></li>" for i in range(30)) + "</ul>"
    assert ex.validate(body, None) == "too_many_links"


def test_page_meta_reads_canonical_date_and_lang():
    m = ex.page_meta(article_html("T", canonical="https://x.test/canon", lang="en-US"))
    assert m.canonical_url == "https://x.test/canon"
    assert m.published_at == "2026-11-20T10:00:00Z" and m.lang == "en" and m.title == "T"


# ---------- adapters ----------

def test_rss_parsing_keeps_categories_and_full_content():
    feed = rss([{"title": "A", "link": "https://x.test/a", "categories": ["Engineering"],
                 "content": "<p>full body</p>"},
                {"title": "B", "link": "https://x.test/b", "categories": ["Product"]}])
    items = parse_feed(feed.encode())
    assert [i.title for i in items] == ["A", "B"]
    assert items[0].categories == ["Engineering"] and items[0].feed_html == "<p>full body</p>"
    assert items[0].published_at.startswith("2026-12-01")


def test_rss_filters_by_category_and_url():
    items = parse_feed(rss([
        {"title": "Eng", "link": "https://huggingface.co/blog/eng", "categories": ["Engineering"]},
        {"title": "Partner", "link": "https://huggingface.co/blog/acme/post", "categories": ["Engineering"]},
        {"title": "Launch", "link": "https://huggingface.co/blog/launch", "categories": ["Product"]},
    ]).encode())
    by_cat = apply_filters(items, {"filter": {"category_in": ["engineering"]}})
    assert [i.title for i in by_cat] == ["Eng", "Partner"]
    by_url = apply_filters(by_cat, {"filter": {"url_regex": r"^https://huggingface\.co/blog/[^/]+$"}})
    assert [i.title for i in by_url] == ["Eng"]


def test_category_page_links_real_shapes():
    html = """<nav><a href="/blog">Blog</a><a href="/category/engineering">Eng</a></nav>
      <a href="/blog/how-discord-stores-trillions-of-messages">Trillions</a>
      <a href="/blog/how-discord-stores-trillions-of-messages?utm_source=x">dup</a>
      <a href="https://stripe.dev/blog/how-stripes-document-databases-supported-99.999-uptime">DocDB</a>"""
    links = extract_links(html, "https://discord.com/category/engineering",
                          r"^https://discord\.com/blog/[a-z0-9][a-z0-9.-]*$")
    assert links == [("https://discord.com/blog/how-discord-stores-trillions-of-messages", "Trillions")]
    stripe = extract_links(html, "https://stripe.dev/blog/topic/engineering",
                           r"^https://stripe\.dev/blog/(?!topic/)[a-z0-9][a-z0-9.-]*$")
    assert "https://stripe.dev/blog/how-stripes-document-databases-supported-99.999-uptime" in [u for u, _ in stripe]
