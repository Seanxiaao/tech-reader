"""Chinese below the English: formatting survives, results are stored, and nothing is paid for twice."""
import json
import re
import threading
import time

import pytest
import requests
import uvicorn
from fastapi.testclient import TestClient

from reader import translate
from reader.api import create_app
from reader.chatgpt import LLMError

from conftest import add_source, article_html, rss


def one(html):
    [block] = translate.blocks(html)
    return block


# ---------- marks ----------

def test_tags_become_marks_and_come_back():
    b = one('<p data-pid="p1">Use <a href="https://x.test/?a=1&amp;b=2">the <code>fsync()</code> call</a>, not <strong>a &lt; b</strong>.</p>')
    assert b.text == "Use ⟦1⟧the ⟦2⟧`fsync()`⟦/2⟧ call⟦/1⟧, not ⟦3⟧a < b⟦/3⟧."
    # Chinese often needs another order.
    assert translate.rebuild("不要用 ⟦3⟧a < b⟦/3⟧，用 ⟦1⟧⟦2⟧`fsync()`⟦/2⟧ 调用⟦/1⟧。", b) == (
        '不要用 <strong>a &lt; b</strong>，用 <a href="https://x.test/?a=1&amp;b=2"><code>fsync()</code> 调用</a>。')


def test_code_and_formulas_are_the_originals_whatever_the_model_writes():
    b = one('<p data-pid="p1">Cost is <span data-math="inline">O(n^2)</span> in <code>f</code></p>')
    assert translate.rebuild("⟦2⟧`g`⟦/2⟧ 的代价是 ⟦1⟧O(n)⟦/1⟧", b) == '<code>f</code> 的代价是 <span data-math="inline">O(n^2)</span>'


@pytest.mark.parametrize("answer", [
    "用 ⟦1⟧它", "用 它⟦/1⟧", "用 ⟦9⟧它⟦/9⟧", "⟦1⟧甲⟦/1⟧⟦1⟧乙⟦/1⟧ ⟦2⟧`x`⟦/2⟧", "⟦1⟧甲⟦2⟧`x`⟦/1⟧⟦/2⟧", "没有代码 ⟦1⟧它⟦/1⟧"])
def test_lost_marks_give_plain_text(answer):
    b = one('<p data-pid="p1">Use <a href="/a">it</a> and <code>x</code></p>')
    assert "<" not in translate.rebuild(answer, b) and "⟦" not in translate.rebuild(answer, b)


def test_the_model_cannot_write_html():
    b = one('<p data-pid="p1">Hello <em>there</em></p>')
    assert translate.rebuild("<script>x</script>⟦1⟧<img src=x>⟦/1⟧", b) == "&lt;script&gt;x&lt;/script&gt;<em>&lt;img src=x&gt;</em>"


def test_what_is_translated():
    html = ('<h2 data-pid="h">Why Raft</h2><pre data-pid="a"><code>def f(): pass</code></pre><p data-pid="b"><code>only.code</code></p>'
            '<table data-pid="c"><tr><td>cell</td></tr></table><figure data-pid="d"><img src="/i.png" alt="x"><figcaption>A box</figcaption></figure>'
            '<figure data-pid="e"><img src="/i.png"></figure><p data-pid="f">已经是中文，提到 Raft 协议</p><p data-pid="g">2024</p>')
    assert [(b.pid, b.text) for b in translate.blocks(html)] == [("h", "Why Raft"), ("d", "A box")]


# ---------- the whole way ----------

class Translator:
    ready = True

    def __init__(self):
        self.requests, self.skip, self.fail_after = [], set(), None

    def model(self):
        return "other"

    def answer(self, instructions, messages, *, model="", effort=""):
        self.requests.append((model, messages[0]["content"]))
        for i, (n, text) in enumerate(re.findall(r"^(\d+)\| (.*)$", messages[0]["content"], re.M)):
            if i == self.fail_after:
                raise LLMError("limit", "used up")
            if text not in self.skip:
                yield f"{n}| 译"                              # lines arrive in pieces
                yield f"文 {n}\n"


@pytest.fixture
def llm():
    return Translator()


@pytest.fixture
def client(settings, pipeline, conn, net, llm):
    add_source(conn, "s", "https://x.test/feed")
    net.routes["https://x.test/feed"] = rss([{"title": "Post", "link": "https://x.test/1"}])
    net.routes["https://x.test/1"] = article_html("Post")
    pipeline.run()
    with TestClient(create_app(settings, transport=net, sleep=lambda s: None, model=llm),
                    base_url="http://127.0.0.1:8000", headers={"content-type": "application/json"}) as c:
        yield c


@pytest.fixture
def item(client):
    return client.get("/api/items").json()["items"][0]["id"]


def go(client, item):
    r = client.post(f"/api/items/{item}/translate", json={})
    assert r.status_code == 200
    return [json.loads(x) for x in r.text.splitlines()]


def test_an_article_is_translated_once(client, item, llm):
    before = client.get(f"/api/items/{item}").json()
    assert before["translations"] == {} and before["untranslated"] > 5
    got = go(client, item)
    assert got[0] == {"pid": got[0]["pid"], "html": "译文 1"}
    assert got[-1]["done"] and got[-1]["untranslated"] == 0
    after = client.get(f"/api/items/{item}").json()
    assert len(after["translations"]) == before["untranslated"] == len(got) - 1
    assert after["content_html"] == before["content_html"]
    assert [m for m, _ in llm.requests] == ["gpt-6.1-terra"]
    go(client, item)
    assert len(llm.requests) == 1
    assert client.post("/api/items/none/translate", json={}).status_code == 404


def test_a_break_keeps_what_is_done(client, item, llm):
    llm.fail_after = 3
    got = go(client, item)
    assert got[-1] == {"error": "limit", "detail": "used up"}
    assert len(client.get(f"/api/items/{item}").json()["translations"]) == 3
    llm.fail_after = None
    assert go(client, item)[-1]["untranslated"] == 0
    assert len(re.findall(r"^\d+\|", llm.requests[1][1], re.M)) == len(re.findall(r"^\d+\|", llm.requests[0][1], re.M)) - 3


def test_blocks_the_model_leaves_out_are_asked_for_once_more(client, item, llm):
    llm.skip = {"Implementation"}
    assert go(client, item)[-1]["untranslated"] == 0
    assert len(llm.requests) == 2 and llm.requests[1][1].endswith("1| Implementation")
    go(client, item)
    assert len(llm.requests) == 2


def test_long_articles_go_in_several_requests(client, item, llm, monkeypatch):
    monkeypatch.setattr(translate, "BATCH", 1000)
    assert go(client, item)[-1]["untranslated"] == 0
    assert len(llm.requests) > 2


def test_leaving_stops_the_work_and_frees_the_next(client, item, llm, settings):
    """On a real server: the test client reads every answer to its end."""
    closed = threading.Event()
    quick = llm.answer

    def slow(*args, **kwargs):
        try:
            for piece in quick(*args, **kwargs):
                time.sleep(0.05)
                yield piece
        finally:
            closed.set()

    llm.answer = slow
    server = uvicorn.Server(uvicorn.Config(create_app(settings, model=llm), port=0, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        url = f"http://127.0.0.1:{port}/api/items/{item}/translate"
        with requests.post(url, json={}, stream=True, timeout=5) as r:
            next(r.iter_lines(chunk_size=1))
        assert closed.wait(3)
        assert json.loads(requests.post(url, json={}, timeout=10).text.splitlines()[-1])["done"]
    finally:
        server.should_exit = True
