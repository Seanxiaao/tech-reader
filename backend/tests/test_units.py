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


def test_loose_text_in_containers_becomes_paragraphs():
    _, _, blocks = normalize("<div>Bare text with <a href='/x'>a link</a> and more.<!-- no --><p>Block.</p>"
                             "Tail <span>text</span>.</div>")
    assert [(b.kind, b.text) for b in blocks] == [
        ("p", "Bare text with a link and more."), ("p", "Block."), ("p", "Tail text .")]


# ---------- validate / extract ----------

def test_inline_code_does_not_cut_paragraphs():
    # OpenAI "Inside the Codex sandbox" lost 36% of its words: everything after inline code.
    body = ("<p>Commands may write to <code>~/Pictures</code> while network access stays blocked by default.</p>"
            "<ul><li>Use <code>git status</code> before every commit you make.</li></ul>")
    r = ex.extract(article_html("Sandbox", extra_body=body), "https://x.test/a")
    assert r.method == "trafilatura"
    _, _, blocks = normalize(r.html)
    texts = {b.text: b for b in blocks}
    p = texts["Commands may write to ~/Pictures while network access stays blocked by default."]
    assert p.kind == "p" and "<code>~/Pictures</code>" in p.html
    assert "Use git status before every commit you make." in texts
    [pre] = [b for b in blocks if b.kind == "pre"]           # the real code block is still one
    assert pre.text == "def elect(term):\n    return majority(term)"


def test_full_article_extracts_ok_and_drops_navigation():
    r = ex.extract(article_html("Raft at scale"), "https://x.test/a", summary=SENTENCES[0])
    assert r.ok and r.method == "trafilatura"
    assert "Careers" not in r.html and "Privacy" not in r.html


def test_teaser_page_fails_validation():
    r = ex.extract(teaser_html("Teaser"), "https://x.test/t", summary=SENTENCES[0])
    assert not r.ok and r.status == "too_short"


def test_summary_missing_from_text_is_a_warning_not_a_rejection():
    # Eugene Yan, OpenAI, Cloudflare, ...: the feed summary is a blurb written separately.
    blurb = "How benchmarks are built, the bugs they have, and hot takes on what should change."
    r = ex.extract(article_html("Evals"), "https://x.test/a", summary=blurb)
    assert r.ok and r.status == "ok" and r.warning == "summary_not_found"
    assert ex.extract(article_html("Evals"), "https://x.test/a", summary=SENTENCES[0]).warning is None


def test_much_longer_candidate_replaces_a_truncated_one(monkeypatch):
    # Discord "Cost Attribution": trafilatura found 693 words, readability 2684.
    def body(n):
        return "".join(f"<p>{paragraph(i)}</p>" for i in range(n))
    monkeypatch.setattr(ex, "_trafilatura", lambda h, u: body(4))
    monkeypatch.setattr(ex, "_readability", lambda h, u: body(12))
    assert ex.extract("<html></html>", "https://x.test/a").method == "readability"
    monkeypatch.setattr(ex, "_readability", lambda h, u: body(5))        # slightly longer: keep the first
    assert ex.extract("<html></html>", "https://x.test/a").method == "trafilatura"


def test_page_meta_reads_date_from_json_ld():
    # Stripe: no meta tag, only JSON-LD.
    page = """<html><head><script type="application/ld+json">{"@context": "https://schema.org", "@graph": [
        {"@type": "WebSite", "datePublished": "2001-01-01"},
        {"@type": "BlogPosting", "datePublished": "2026-07-16"}]}</script></head><body><h1>T</h1></body></html>"""
    assert ex.page_meta(page).published_at == "2026-07-16"
    assert ex.page_meta('<script type="application/ld+json">{oops</script><h1>T</h1>').published_at is None


def test_page_meta_reads_visible_date_next_to_title():
    # Discord: a bare <div> after the title. Dates inside sentences or related posts don't count.
    page = "<h1>Voice</h1><div>David Chen</div><div>June 9, 2026</div><p>Text</p><h3>May 1, 2020</h3>"
    assert ex.page_meta(page).published_at == "2026-06-09"
    json_ld = '<script type="application/ld+json">{"@type": "BlogPosting", "datePublished": "Jun 10, 2026"}</script>'
    assert ex.page_meta(json_ld + page).published_at == "2026-06-09"     # unusable JSON-LD date is skipped
    assert ex.page_meta("<h1>Voice</h1><p>On June 9, 2026 we shipped.</p>").published_at is None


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
