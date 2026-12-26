"""Images, math, lists and the text rule: what the reading view and highlights rely on."""
from bs4 import BeautifulSoup

from reader import db
from reader.ingest import extract as ex
from reader.ingest.normalize import image_urls, normalize

from conftest import add_source, article_html, paragraph, rss

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 50
URL = "https://x.test/blog/a"


def blocks_of(extra_body, head=""):
    page = article_html("Post", extra_body=extra_body).replace("</head>", head + "</head>")
    r = ex.extract(page, URL)
    assert r.ok
    return normalize(r.html, URL)[2]


# ---------- text rule ----------

def test_text_is_exactly_what_the_browser_shows():
    html = """<p>See <a href="https://r.test">Raft</a>. Use  <code>x</code>,\n then <b>stop</b> .</p>
      <p>one<br>two &#128512; \u4e2d\u6587<em>\u5f3a\u8c03</em>\u3002 </p>
      <blockquote><p>First.</p><p>Second.</p></blockquote>
      <table><tr><th>k</th><th><span data-math="inline">N</span></th></tr> <tr><td>a</td><td>1</td></tr></table>
      <figure><img src="/i.png"><figcaption> Cap <i>tion</i></figcaption></figure>
      <ul><li><p>a</p><p>b</p></li></ul><pre>x = 1\n  y</pre>"""
    _, _, blocks = normalize(html, URL)
    assert [b.text for b in blocks] == [
        "See Raft. Use x, then stop .", "one two \U0001F600 \u4e2d\u6587\u5f3a\u8c03\u3002", "First. Second.",
        "k N a 1", "Cap tion", "a b", "x = 1\n  y"]
    for b in blocks:
        assert BeautifulSoup(b.html, "html.parser").get_text() == b.text
    assert '<span data-math="inline">N</span>' in blocks[3].html      # added spaces stay out of math


def test_only_safe_html_is_kept():
    html = """<p onclick="x()" style="color:red">Hi <a href="javascript:alert(1)">bad</a>
      <a href="/docs" target="_blank">good</a><script>alert(1)</script><iframe src="//e.test"></iframe>
      <img src="data:image/png;base64,AA" onerror="x()"><font>kept</font></p>"""
    [b] = normalize(html, URL)[2]
    assert b.text == "Hi bad good kept"
    for bad in ("onclick", "style", "javascript", "script", "iframe", "onerror", "<img", "target", "font"):
        assert bad not in b.html
    assert 'href="https://x.test/docs"' in b.html


def test_heading_permalinks_are_removed():
    [b] = normalize('<h2>Basics <a href="#basics">#</a></h2>', URL)[2]
    assert b.text == "Basics" and "<a" not in b.html


# ---------- lists ----------

def test_lists_keep_kind_number_and_level():
    html = """<ol start="3"><li>three<ul><li>inner</li></ul>after</li><li><p>four</p><pre>a\n b</pre></li></ol>"""
    blocks = normalize(html)[2]
    got = [(b.kind, b.text, *(BeautifulSoup(b.html, "lxml").find(b.kind).get(a)
                              for a in ("data-list", "data-n", "data-level"))) for b in blocks]
    assert got == [("li", "three", "ol", "3", "1"), ("li", "inner", "ul", "1", "2"),
                   ("li", "after", "ol", None, "1"), ("li", "four", "ol", "4", "1"),
                   ("pre", "a\n b", None, None, "1")]


def test_numbering_continues_after_an_interruption():
    # Steps with code between them: each step is its own <ol start="n">.
    blocks = blocks_of('<ol><li>Install it</li></ol><pre>pip install x</pre><ol start="2"><li>Run <b>it</b></li><li>Stop</li></ol>')
    got = {b.text: b.html for b in blocks if b.kind == "li"}
    assert 'data-n="1"' in got["Install it"] and 'data-n="2"' in got["Run it"] and 'data-n="3"' in got["Stop"]


# ---------- images ----------

def test_images_survive_extraction():
    # Discord: <figure><div><img>. OpenAI: <picture>. Medium: address only in <source srcset>.
    blocks = blocks_of(f"""
      <figure><div><img src="/one.png" loading="lazy"></div><figcaption>First <b>figure</b></figcaption></figure>
      <p>{paragraph(1)}</p><div><div><picture><source srcset="/x.webp"><img src="/two.png?w=9&q=1"></picture></div></div>
      <p>{paragraph(2)}</p><figure><picture><source srcset="https://m.test/a,b/640/3.png 640w, https://m.test/a,b/1400/3.png 1400w">
      <img alt=""></picture></figure><p>{paragraph(3)}</p>
      <a href="/full.png"><img src="data:image/gif;base64,R0" data-src="/four.png"></a>
      <noscript><img src="/four.png"></noscript><p>{paragraph(4)}</p>
      <p>Text with <img src="/five.png" alt="inline"> inside it.</p>
      <img src="/pixel.gif" width="1" height="1"><img src="/avatars/me.png"><p>{paragraph(5)}</p>""")
    html = "".join(b.html for b in blocks)
    assert image_urls(html) == ["https://x.test/one.png", "https://x.test/two.png?w=9&q=1",
                                "https://m.test/a,b/1400/3.png", "https://x.test/four.png", "https://x.test/five.png"]
    assert html.count("four.png") == 1
    fig = next(b for b in blocks if "one.png" in b.html)
    assert fig.kind == "figure" and fig.text == "First figure" and "<figcaption>First <b>figure</b>" in fig.html
    assert "zqimg" not in html


def test_srcset_beats_a_thumbnail_src_without_taking_the_biggest():
    # DeepMind: src is 200 px wide. OpenAI: srcset goes up to 3840 px.
    [b] = [b for b in blocks_of("""<figure><img src="/200.webp" srcset="/800.webp 800w, /1600.webp 1600w,
      /3840.webp 3840w"></figure>""") if b.kind == "figure"]
    assert image_urls(b.html) == ["https://x.test/1600.webp"]


# ---------- math ----------

def test_math_is_kept_as_latex():
    blocks = blocks_of(r"""<p>Energy is $E = mc^2$ and costs $5 or $10.</p><p>$$\sum_{i=1}^n x_i \\ y$$</p>
      <p>Rendered <span class="katex"><span class="katex-mathml"><math><semantics><mi>x</mi>
      <annotation encoding="application/x-tex">\hat{x} &lt; 1</annotation></semantics></math></span>
      <span class="katex-html">x</span></span>.</p><p>Shell <code>$HOME/$USER</code> stays.</p>""",
                       head='<script src="/katex.min.js"></script>')
    text = {b.text: b.html for b in blocks}
    assert '<span data-math="inline">E = mc^2</span>' in text["Energy is E = mc^2 and costs $5 or $10."]
    assert 'data-math="display"' in text[r"\sum_{i=1}^n x_i \\ y"]
    assert r'<span data-math="inline">\hat{x} &lt; 1</span>' in text[r"Rendered \hat{x} < 1."]
    assert "Shell $HOME/$USER stays." in text


def test_display_math_outside_paragraphs_is_kept():
    # Lilian Weng: <div>$$..$$</div>. Eugene Yan: rendered KaTeX directly in the article's <div>.
    blocks = blocks_of(r"""<p>First:</p><div>
      $$ a = b $$
      </div><p>Then:</p><span class="katex"><math display="block"><semantics><mi>c</mi>
      <annotation encoding="application/x-tex">c = d</annotation></semantics></math></span><p>End.</p>""",
                       head='<script src="/katex.min.js"></script>')
    texts = [b.text for b in blocks]
    at = texts.index("First:")
    assert texts[at:at + 5] == ["First:", "a = b", "Then:", "c = d", "End."]
    assert 'data-math="display"' in blocks[at + 1].html


def test_dollars_are_money_without_a_math_library():
    assert any(b.text == "From $a to b$ each." for b in blocks_of("<p>From $a to b$ each.</p>"))


# ---------- downloading ----------

def serve(net, conn, body):
    add_source(conn, "s", "https://x.test/feed")
    net.routes["https://x.test/feed"] = rss([{"title": "Post", "link": URL}])
    net.routes[URL] = article_html("Post", extra_body=body)


def test_images_are_downloaded_and_failures_do_not_hurt_the_article(pipeline, conn, net):
    serve(net, conn, "".join(f'<figure><img src="/{n}"></figure><p>{paragraph(i)}</p>'
                             for i, n in enumerate(["ok.png", "gone.png", "page.png"])))
    net.routes["https://x.test/ok.png"] = (200, PNG, {"content-type": "binary/octet-stream"})
    net.routes["https://x.test/page.png"] = (200, "<html>blocked</html>", {"content-type": "image/png"})
    [report] = pipeline.run()
    assert report.added == 1 and report.failed == 0
    rows = {r["url"].rsplit("/")[-1]: r for r in conn.execute("SELECT * FROM images")}
    assert rows["ok.png"]["status"] == "ok" and rows["ok.png"]["content_type"] == "image/png"
    assert pipeline.blobs.get(rows["ok.png"]["blob_key"]) == PNG
    assert rows["gone.png"]["status"] == rows["page.png"]["status"] == "failed"
    pipeline.download_images()                               # settled ones are not fetched again
    assert net.fetched("https://x.test/ok.png") == net.fetched("https://x.test/gone.png") == 1


def test_image_outage_is_retried_on_later_runs_then_given_up(pipeline, conn, net):
    db.add_images(conn, ["https://x.test/i.png", "https://x.test/i.png"])
    net.routes["https://x.test/i.png"] = (503, "", {})
    assert [pipeline.download_images() for _ in range(4)] == [
        {"pending": 1}, {"pending": 1}, {"failed": 1}, {}]


def test_image_downloads_alternate_between_hosts(pipeline, conn, net, sleeps):
    urls = [f"https://{h}.test/{i}.png" for h in "ab" for i in range(2)]
    db.add_images(conn, urls)
    net.routes.update({u: (200, PNG, {}) for u in urls})
    pipeline.download_images()
    assert [u for u, _ in net.calls if u.endswith(".png")] == [
        "https://a.test/0.png", "https://b.test/0.png", "https://a.test/1.png", "https://b.test/1.png"]


def test_reextract_queues_images_without_network(pipeline, conn, net):
    serve(net, conn, f'<figure><img src="/new.png"></figure><p>{paragraph(1)}</p>')
    pipeline.run()
    conn.execute("DELETE FROM images")
    net.calls.clear()
    pipeline.reextract()
    assert [r["url"] for r in db.pending_images(conn)] == ["https://x.test/new.png"] and net.calls == []
