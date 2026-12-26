"""The HTTP API: every action, the finished rule, highlight checks and request safety."""
import json
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from reader import db
from reader.api import create_app

from conftest import add_source, article_html, paragraph, rss

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 50


@pytest.fixture
def client(settings, conn, net):
    with TestClient(create_app(settings, transport=net, sleep=lambda s: None), base_url="http://127.0.0.1:8000",
                    headers={"content-type": "application/json"}) as c:
        yield c


@pytest.fixture
def stocked(pipeline, conn, net, client):
    """Five posts, newest first: Post 0 .. Post 4."""
    add_source(conn, "s", "https://x.test/feed")
    net.routes["https://x.test/feed"] = rss([{"title": f"Post {i}", "link": f"https://x.test/{i}"} for i in range(5)])
    for i in range(5):
        body = (f'<figure><img src="/i.png?a=1&amp;b=2"></figure><p>{paragraph(1)}</p><figure><img src="/gone.png"></figure>'
                f"<p>Emoji \U0001F600 then <a href='/r'>Raft</a>. Marker{i} 100%_done c++</p>")
        net.routes[f"https://x.test/{i}"] = article_html(f"Post {i}", extra_body=body)
    net.routes["https://x.test/i.png?a=1&b=2"] = (200, PNG, {})
    pipeline.run()
    return client


def ids(client, **params):
    r = client.get("/api/items", params=params)
    assert r.status_code == 200, r.text
    return [i["id"] for i in r.json()["items"]]


def ticks(client, item_id, *, n, scroll, ms=5000, at=None):
    at = at or datetime.now(timezone.utc)
    r = client.post("/api/events", json={"events": [
        {"id": str(uuid.uuid4()), "item_id": item_id, "type": "read_tick", "ts": at.isoformat(),
         "value": {"active_ms": ms, "scroll": scroll}} for _ in range(n)]})
    assert r.json() == {"added": n}


# ---------- lists ----------

def test_list_is_newest_first_and_pages_without_gaps(stocked):
    first = stocked.get("/api/items", params={"limit": 2}).json()
    assert [i["title"] for i in first["items"]] == ["Post 0", "Post 1"]
    second = stocked.get("/api/items", params={"limit": 2, "cursor": first["next_cursor"]}).json()
    third = stocked.get("/api/items", params={"limit": 2, "cursor": second["next_cursor"]}).json()
    assert [i["title"] for i in second["items"] + third["items"]] == ["Post 2", "Post 3", "Post 4"]
    assert third["next_cursor"] is None
    item = first["items"][0]
    assert item["source"] == {"slug": "s", "name": "s"} and item["minutes"] >= 1 and item["has_full_text"]
    assert stocked.get("/api/items", params={"cursor": "junk"}).status_code == 422


def test_filters_and_counts(stocked):
    a, b, *_ = ids(stocked)
    stocked.post(f"/api/items/{a}/star")
    stocked.post(f"/api/items/{b}/later")
    assert ids(stocked, starred=True) == [a] and ids(stocked, state="later") == [b]
    assert len(ids(stocked, source="s", lang="en", tier="blog")) == 5 and ids(stocked, source="other") == []
    assert stocked.get("/api/counts").json() == {"inbox": 4, "later": 1, "read": 0, "archived": 0, "starred": 1}
    assert stocked.get("/api/sources").json() == [{"slug": "s", "name": "s", "tier": "blog", "enabled": True, "items": 5}]


# ---------- one item ----------

def test_item_uses_local_images_and_falls_back_to_the_original(stocked):
    html = stocked.get(f"/api/items/{ids(stocked)[0]}").json()["content_html"]
    assert 'src="https://x.test/gone.png"' in html and "i.png" not in html
    path = html.split('src="/api/images/')[1].split('"')[0]
    image = stocked.get(f"/api/images/{path}")
    assert image.content == PNG and image.headers["content-type"] == "image/png"
    assert "sandbox" in image.headers["content-security-policy"]


def test_actions_change_state_once_and_are_logged(stocked, conn):
    a = ids(stocked)[0]
    for action, state in [("archive", "archived"), ("archive", "archived"), ("inbox", "inbox"),
                          ("later", "later"), ("mark-read", "read")]:
        assert stocked.post(f"/api/items/{a}/{action}").json()["state"] == state
    assert stocked.post(f"/api/items/{a}/star").json()["starred"] is True
    assert stocked.post(f"/api/items/{a}/unstar").json()["starred"] is False
    log = [r["type"] for r in conn.execute("SELECT type FROM events WHERE item_id = ? ORDER BY rowid", (a,))]
    assert log == ["archive", "inbox", "later", "finished", "star", "unstar"]
    stocked.post(f"/api/items/{a}/star", headers={"X-Reader-Device": "iphone"})
    assert conn.execute("SELECT device FROM events ORDER BY rowid DESC").fetchone()[0] == "iphone"
    assert stocked.post(f"/api/items/{a}/explode").status_code == 422
    assert stocked.post("/api/items/nope/archive").status_code == 404
    assert stocked.get("/api/items/nope").status_code == 404


# ---------- finished ----------

def test_finished_needs_both_scroll_and_time(stocked):
    a, b, c, *_ = ids(stocked)
    ticks(stocked, a, n=12, scroll=0.95)                     # a minute, to the end
    ticks(stocked, b, n=50, scroll=0.5)                      # long, but only half way
    ticks(stocked, c, n=2, scroll=1.0)                       # jumped to the end
    assert ids(stocked, state="read") == [a] and len(ids(stocked, state="inbox")) == 4
    assert stocked.get(f"/api/items/{b}").json()["progress"] == 0.5


def test_finished_time_grows_with_length_and_papers_need_less_scroll(stocked, conn):
    a, b, *_ = ids(stocked)
    conn.execute("UPDATE items SET word_count = 4600 WHERE id = ?", (a,))      # 20 min: 6 min needed
    ticks(stocked, a, n=71, scroll=1.0)
    assert ids(stocked, state="read") == []
    ticks(stocked, a, n=1, scroll=1.0)
    assert ids(stocked, state="read") == [a]
    conn.execute("UPDATE items SET external_id = 'arXiv:2305.20050' WHERE id = ?", (b,))
    ticks(stocked, b, n=12, scroll=0.85)
    assert ids(stocked, state="read") == [a, b]


def test_moving_a_finished_item_back_to_the_inbox_sticks(stocked):
    a = ids(stocked)[0]
    ticks(stocked, a, n=12, scroll=1.0)
    assert stocked.post(f"/api/items/{a}/inbox").json()["state"] == "inbox"
    ticks(stocked, a, n=12, scroll=1.0, at=datetime.now(timezone.utc) + timedelta(seconds=1))
    assert ids(stocked, state="read") == [a]


# ---------- events ----------

def test_events_are_deduplicated_clamped_and_never_fail_the_batch(stocked, conn):
    a = ids(stocked)[0]
    e = {"id": str(uuid.uuid4()), "item_id": a, "type": "read_tick", "ts": "2026-12-25T10:00:00+08:00",
         "value": {"active_ms": 9_999_999, "scroll": 7}}
    batch = {"device": "mac", "events": [e, {**e, "id": str(uuid.uuid4()), "item_id": "deleted"}]}
    assert stocked.post("/api/events", json=batch).json() == {"added": 1}
    assert stocked.post("/api/events", json=batch).json() == {"added": 0}
    row = conn.execute("SELECT * FROM events WHERE id = ?", (e["id"],)).fetchone()
    assert json.loads(row["value_json"]) == {"active_ms": 60000, "scroll": 1.0}
    assert row["ts"] == "2026-12-25T02:00:00.000+00:00" and row["device"] == "mac"
    assert stocked.post("/api/events", json={"events": [{**e, "type": "archive"}]}).status_code == 422


# ---------- highlights ----------

def mark(client, conn, item_id, needle, **extra):
    p = conn.execute("SELECT * FROM paragraphs WHERE item_id = ? AND text LIKE '%Marker%'", (item_id,)).fetchone()
    start = p["text"].index(needle)
    return client.post(f"/api/items/{item_id}/highlights", json={
        "paragraph_id": p["pid"], "start": start, "end": start + len(needle), "text": needle, **extra})


def test_highlight_life_cycle(stocked, conn):
    a = ids(stocked)[0]
    r = mark(stocked, conn, a, "Raft. Marker0", note="compare")     # after an emoji, across a link
    assert r.status_code == 201
    h = r.json()
    assert stocked.get(f"/api/items/{a}").json()["highlights"] == [h] and h["note"] == "compare"
    assert stocked.post(f"/api/highlights/{h['id']}/edit-note", json={"note": "new"}).json()["note"] == "new"
    assert stocked.post(f"/api/highlights/{h['id']}/delete").status_code == 204
    assert stocked.get(f"/api/items/{a}").json()["highlights"] == []
    assert conn.execute("SELECT deleted_at FROM highlights").fetchone()[0]          # soft delete
    assert stocked.post(f"/api/highlights/{h['id']}/delete").status_code == 404


def test_highlight_with_wrong_offsets_is_refused(stocked, conn):
    a = ids(stocked)[0]
    p = conn.execute("SELECT * FROM paragraphs WHERE item_id = ? AND text LIKE '%Marker%'", (a,)).fetchone()
    at = p["text"].index("Raft")
    good = {"paragraph_id": p["pid"], "start": at, "end": at + 4, "text": "Raft"}
    for bad in ({"start": at + 1, "end": at + 5}, {"end": at}, {"end": 99999}, {"text": "raft"}):   # +1: UTF-16 offsets
        assert stocked.post(f"/api/items/{a}/highlights", json={**good, **bad}).status_code == 422
    assert stocked.post(f"/api/items/{a}/highlights", json={**good, "paragraph_id": "p0-0"}).status_code == 404


# ---------- search ----------

def test_search_articles_and_highlights(stocked, conn):
    a = ids(stocked)[0]
    mark(stocked, conn, a, "Marker0", note="关于一致性的笔记")

    def find(q):
        r = stocked.get("/api/search", params={"q": q})
        assert r.status_code == 200, r.text
        return r.json()

    hit = find("marker0")
    assert [i["id"] for i in hit["items"]] == [a] and "\x02Marker0\x03" in hit["items"][0]["snippet"]
    assert [h["text"] for h in hit["highlights"]] == ["Marker0"] and hit["highlights"][0]["title"] == "Post 0"
    assert len(find("mark")["items"]) == 5                   # the last word may be unfinished
    assert find("一致性")["highlights"][0]["item_id"] == a
    for odd in ('c++', '"', "p99:", "AND", "(", "*", "   ", "a-b NEAR/2"):
        find(odd)
    assert len(find("100%_done")["highlights"]) == 0


def test_chinese_import_is_full_text_and_searchable(client, net):
    text = "分布式系统需要在网络分区时保持一致性，因此写入必须经过多数派确认。"
    net.routes["https://zh.test/a"] = article_html("中文文章", 0, lang="zh", extra_body=f"<p>{text}</p>" * 1
                                                   + "".join(f"<p>第{i}段。{text * 3}</p>" for i in range(5)))
    r = client.post("/api/import", json={"url": "https://zh.test/a"}).json()
    assert r["item"]["has_full_text"] and r["item"]["lang"] == "zh" and r["item"]["minutes"] == 1
    [hit] = client.get("/api/search", params={"q": "多数派"}).json()["items"]
    assert "\x02多数派\x03" in hit["snippet"]


# ---------- import ----------

def test_import_lands_in_later_and_finds_duplicates_behind_redirects(stocked, net):
    net.routes["https://y.test/p"] = article_html("Imported")
    r = stocked.post("/api/import", json={"url": "https://y.test/p"}).json()
    assert r["status"] == "ok" and r["item"]["state"] == "later" and r["item"]["title"] == "Imported"
    net.redirects["https://short.test/x"] = "https://y.test/p"
    again = stocked.post("/api/import", json={"url": "https://short.test/x"}).json()
    assert again["status"] == "duplicate" and again["item"]["id"] == r["item"]["id"]
    assert stocked.post("/api/import", json={"url": "https://y.test/404"}).status_code == 502
    for bad in ({}, {"url": "ftp://x"}, {"url": "javascript:1"}, {"arxiv_id": "abc"},
                {"url": "https://y.test/p", "arxiv_id": "2305.20050"}):
        assert stocked.post("/api/import", json=bad).status_code == 422


ABS = """<head><meta name="citation_title" content="Attention"><meta name="citation_author" content="Vaswani, Ashish">
<meta name="citation_author" content="Shazeer, Noam"><meta name="citation_date" content="2017/06/12">
<meta name="citation_abstract" content="We propose a new architecture. """ + "It is simple. " * 80 + """"></head>"""


def test_import_arxiv_uses_the_html_version(client, conn, net):
    net.routes["https://arxiv.org/abs/1706.03762"] = ABS
    net.routes["https://arxiv.org/html/1706.03762"] = article_html(
        "ignored", 12, extra_body=f'<figure><img src="1706.03762v7/f.png"></figure><p>{paragraph(1)}</p>')
    net.routes["https://arxiv.org/html/1706.03762v7/f.png"] = (200, PNG, {})
    item = client.post("/api/import", json={"arxiv_id": "arXiv:1706.03762v7"}).json()["item"]
    assert (item["title"], item["author"]) == ("Attention", "Ashish Vaswani, Noam Shazeer")
    assert item["summary"].startswith("We propose")          # though it is long enough to be a post
    assert item["published_at"].startswith("2017-06-12") and item["external_id"] == "arXiv:1706.03762"
    assert "/api/images/" in client.get(f"/api/items/{item['id']}").json()["content_html"]
    again = client.post("/api/import", json={"url": "https://arxiv.org/pdf/1706.03762v2.pdf"}).json()
    assert again["status"] == "duplicate" and again["item"]["id"] == item["id"]


def test_import_arxiv_without_html_keeps_the_abstract(client, net):
    net.routes["https://arxiv.org/abs/1706.03762"] = ABS
    r = client.post("/api/import", json={"arxiv_id": "1706.03762"}).json()
    assert r["status"] == "summary_only" and r["item"]["summary"].startswith("We propose")
    assert not r["item"]["has_full_text"]
    assert not any("/pdf/" in u for u, _ in net.calls)


# ---------- request safety ----------

def test_other_websites_cannot_use_the_api(stocked):
    a = ids(stocked)[0]
    url = f"/api/items/{a}/archive"
    assert stocked.get("/api/items", headers={"host": "evil.test"}).status_code == 403      # DNS rebinding
    assert stocked.post(url, headers={"origin": "https://evil.test"}).status_code == 403
    assert stocked.post(url, headers={"origin": "null"}).status_code == 403
    assert stocked.post(url, headers={"content-type": "text/plain"}).status_code == 403
    assert stocked.get(f"/api/items/{a}").json()["state"] == "inbox"
    ok = stocked.post(url, headers={"origin": "http://127.0.0.1:8000"})
    assert ok.status_code == 200 and "default-src 'self'" in ok.headers["content-security-policy"]
    assert "access-control-allow-origin" not in ok.headers


def test_web_reader_is_served_next_to_the_api(settings, conn, net, tmp_path):
    web = tmp_path / "dist"
    unbuilt = TestClient(create_app(replace(settings, web_dir=web)), base_url="http://localhost")
    assert unbuilt.get("/").status_code == 503
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text("<p>app</p>")
    (web / "assets" / "a-1.js").write_text("1")
    c = TestClient(create_app(replace(settings, web_dir=web)), base_url="http://localhost")
    page = c.get("/?view=later")
    assert page.text == "<p>app</p>" and page.headers["cache-control"] == "no-cache"
    assert "immutable" in c.get("/assets/a-1.js").headers["cache-control"]
    assert c.get("/api/counts").status_code == 200 and c.get("/api/nope").status_code == 404
    assert c.get("/../reader.db").status_code == 404
