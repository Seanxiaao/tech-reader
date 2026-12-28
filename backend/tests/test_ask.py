"""Questions about a passage: what is sent, what is stored, and signing in to ChatGPT, all on a fake OpenAI."""
import json
import stat
import threading
import time
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from reader import chatgpt
from reader.api import create_app
from reader.chatgpt import ChatGPT, LLMError

from conftest import add_source, article_html, rss

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


# ---------- conversations ----------

class FakeModel:
    ready = True

    def __init__(self):
        self.sent, self.fail = [], None

    def model(self):
        return "fake-1"

    def answer(self, instructions, messages, *, model="", effort=""):
        self.sent.append(messages)
        yield "因为"
        if self.fail:
            raise self.fail
        yield f"第 {len(self.sent)} 次"


@pytest.fixture
def model():
    return FakeModel()


@pytest.fixture
def client(settings, pipeline, conn, net, model):
    add_source(conn, "s", "https://x.test/feed")
    net.routes["https://x.test/feed"] = rss([{"title": "Post", "link": "https://x.test/1"}])
    net.routes["https://x.test/1"] = article_html("Post")
    pipeline.run()
    with TestClient(create_app(settings, transport=net, sleep=lambda s: None, model=model),
                    base_url="http://127.0.0.1:8000", headers={"content-type": "application/json"}) as c:
        yield c


@pytest.fixture
def passage(client, conn):
    row = conn.execute("SELECT item_id, pid, text FROM paragraphs WHERE kind = 'p' ORDER BY idx LIMIT 1").fetchone()
    return row["item_id"], {"paragraph_id": row["pid"], "start": 5, "end": 11, "text": row["text"][5:11]}


def lines(response):
    assert response.status_code == 200, response.text
    return [json.loads(x) for x in response.text.splitlines()]


def test_ask_then_ask_more(client, passage, model, conn):
    item, part = passage
    got = lines(client.post(f"/api/items/{item}/ask", json={"parts": [part], "question": "为什么？"},
                            headers={"x-reader-device": "mac"}))
    assert [x.get("delta") for x in got[:-1]] == ["因为", "第 1 次"]
    chat = got[-1]["chat"]
    assert chat["parts"] == [part]
    about, question = model.sent[0]
    assert "Batching log entries" in about["content"]                 # the whole article goes along
    assert f"⟦{part['text']}⟧" in about["content"]
    assert question == {"role": "user", "content": "为什么？"}

    chat = lines(client.post(f"/api/chats/{chat['id']}/ask", json={"question": "再说说"}))[-1]["chat"]
    assert [m["text"] for m in chat["messages"]] == ["为什么？", "因为第 1 次", "再说说", "因为第 2 次"]
    assert [m["content"] for m in model.sent[1][1:]] == ["为什么？", "因为第 1 次", "再说说"]
    assert client.get(f"/api/items/{item}").json()["chats"] == [chat]
    assert conn.execute("SELECT device FROM events WHERE type = 'ask' ORDER BY ts LIMIT 1").fetchone()[0] == "mac"
    assert conn.execute("SELECT DISTINCT model FROM chat_messages WHERE role = 'assistant'").fetchone()[0] == "fake-1"

    assert client.post(f"/api/chats/{chat['id']}/delete", json={}).status_code == 204
    assert client.get(f"/api/items/{item}").json()["chats"] == []
    assert client.post(f"/api/chats/{chat['id']}/ask", json={"question": "还在吗"}).status_code == 404


def test_half_an_answer_is_not_stored(client, passage, model, conn):
    item, part = passage
    model.fail = LLMError("limit", "used up")
    got = lines(client.post(f"/api/items/{item}/ask", json={"parts": [part], "question": "?"}))
    assert got[-1] == {"error": "limit", "detail": "used up"}
    assert conn.execute("SELECT COUNT(*) FROM chats").fetchone()[0] == 0


def test_a_passage_must_match_the_article(client, passage, model):
    item, part = passage
    wrong = {**part, "text": "nope!!"}
    assert client.post(f"/api/items/{item}/ask", json={"parts": [wrong], "question": "?"}).status_code == 422
    assert client.post("/api/items/none/ask", json={"parts": [part], "question": "?"}).status_code == 404
    assert client.post(f"/api/items/{item}/ask", json={"parts": [], "question": "?"}).status_code == 422
    assert model.sent == []


def test_reextract_leaves_an_article_with_a_conversation_alone(client, passage, pipeline):
    item, part = passage
    lines(client.post(f"/api/items/{item}/ask", json={"parts": [part], "question": "?"}))
    assert pipeline.reextract() == {"s": {"kept_has_highlights": 1}}


# ---------- ChatGPT ----------

class Reply:
    def __init__(self, status, body):
        self.status_code, self.body = status, body

    def json(self):
        return json.loads(self.body)

    def iter_lines(self, chunk_size=None):
        yield from self.body.split(b"\n")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass


def sse(*events):
    return b"".join(b"event: x\ndata: " + json.dumps(e, ensure_ascii=False).encode() + b"\n\n" for e in events)


class FakeOpenAI:
    """Stands in for requests.Session, and for the user in the browser."""

    def __init__(self):
        self.calls, self.scope, self.nonce, self.subject = [], chatgpt.SCOPES, None, "user-1"
        self.stream = sse({"type": "response.output_text.delta", "delta": "你好"}, {"type": "response.completed"})
        self.answers = {}
        self.refreshes = 0

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        if url in self.answers:
            return self.answers[url]
        if url == chatgpt.DISCOVERY:
            return self._ok({"jwks_uri": "https://auth.test/jwks", "revocation_endpoint": "https://auth.test/revoke"})
        if url == "https://auth.test/jwks":
            return self._ok({"keys": [{**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key())), "kid": "k", "alg": "RS256"}]})
        if url == "https://auth.test/revoke":
            return self._ok({})
        if url == chatgpt.TOKEN:
            form = kw["data"]
            if form["grant_type"] == "refresh_token":
                self.refreshes += 1
                return self._ok({"access_token": f"access-{self.refreshes}", "refresh_token": f"refresh-{self.refreshes}", "expires_in": 3600})
            who = {"iss": chatgpt.ISSUER, "aud": form["client_id"], "sub": self.subject, "email": "me@example.com",
                   "nonce": self.nonce, "exp": time.time() + 60}
            return self._ok({"access_token": "access-0", "refresh_token": "refresh-0", "expires_in": 3600, "scope": self.scope,
                             "id_token": jwt.encode(who, KEY, algorithm="RS256", headers={"kid": "k"})})
        if url == f"{chatgpt.API}/models":
            return self._ok({"models": [{"slug": "hidden", "visibility": "hide"}, {"slug": "gpt-a", "visibility": "list"}]})
        if url == f"{chatgpt.API}/responses":
            return Reply(200, self.stream)
        raise AssertionError(url)

    def browser(self, address):
        q = {k: v[0] for k, v in parse_qs(urlsplit(address).query).items()}
        self.asked = q
        self.nonce = self.nonce or q["nonce"]
        issued = "&client_id=oaiapp_1" if q["client_id"] == "dynamic_agent_client" else ""
        back = f"{q['redirect_uri']}?code=c&state={q['state']}{issued}"
        threading.Thread(target=lambda: urlopen(back).read(), daemon=True).start()

    def _ok(self, body):
        return Reply(200, json.dumps(body).encode())


@pytest.fixture
def openai():
    return FakeOpenAI()


@pytest.fixture
def gpt(tmp_path, openai, monkeypatch):
    monkeypatch.setattr(chatgpt, "PORT", 0)                           # any free port
    return ChatGPT(tmp_path / "private" / "chatgpt.json", http=openai)


def test_sign_in_and_answer(gpt, openai):
    assert not gpt.ready
    assert gpt.sign_in(openai.browser) == "me@example.com"
    assert gpt.ready
    assert stat.S_IMODE(gpt.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(gpt.path.parent.stat().st_mode) == 0o700
    host = openai.asked["ext_agent_host_id"]
    assert openai.asked["agent_name_hint"] == "Tech Reader"

    assert list(gpt.answer("be brief", [{"role": "user", "content": "hi"}])) == ["你好"]
    method, url, kw = openai.calls[-1]
    assert (method, url) == ("POST", "https://api.openai.com/v1/responses")
    assert kw["headers"] == {"Authorization": "Bearer access-0"}
    assert kw["json"] == {"model": "gpt-a", "instructions": "be brief", "input": [{"role": "user", "content": "hi"}],
                          "store": False, "stream": True}

    openai.nonce = None
    gpt.sign_in(openai.browser)                                       # again: the same registration and computer
    assert openai.asked["client_id"] == "oaiapp_1" and openai.asked["ext_agent_host_id"] == host
    assert "agent_name_hint" not in openai.asked


def test_sign_in_checks_who_answers(gpt, openai):
    openai.nonce = "from another attempt"
    with pytest.raises(LLMError, match="another sign-in"):
        gpt.sign_in(openai.browser)
    openai.nonce, openai.scope = None, "openid profile email"
    with pytest.raises(LLMError, match="permission"):
        gpt.sign_in(openai.browser)
    assert not gpt.ready


def test_an_old_token_is_renewed_once_and_replaced(gpt, openai):
    gpt.sign_in(openai.browser)
    known = json.loads(gpt.path.read_text())
    gpt.path.write_text(json.dumps({**known, "expires_at": time.time() + 10}))
    threads = [threading.Thread(target=gpt._auth) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert openai.refreshes == 1
    assert json.loads(gpt.path.read_text())["refresh_token"] == "refresh-1"


@pytest.mark.parametrize("status, error, code, still_ready", [
    (400, "invalid_grant", "signed_out", False),
    (500, "server_error", "unavailable", True)])
def test_a_failed_renewal_only_signs_out_when_the_token_is_dead(gpt, openai, status, error, code, still_ready):
    gpt.sign_in(openai.browser)
    known = json.loads(gpt.path.read_text())
    gpt.path.write_text(json.dumps({**known, "expires_at": 0}))
    openai.answers[chatgpt.TOKEN] = Reply(status, json.dumps({"error": error}).encode())
    with pytest.raises(LLMError) as e:
        gpt._auth()
    assert (e.value.code, gpt.ready) == (code, still_ready)


@pytest.mark.parametrize("reply, code", [
    (Reply(429, b'{"error": {"code": "subscription_sharing_usage_limit_exceeded"}}'), "limit"),
    (Reply(403, b'{"detail": "not in this region"}'), "refused"),
    (Reply(503, b"<html>"), "unavailable"),
    (Reply(200, sse({"type": "response.failed", "response": {"error": {"code": "subscription_sharing_usage_limit_exceeded"}}})), "limit"),
    (Reply(200, sse({"type": "response.incomplete", "response": {"incomplete_details": {"reason": "content_filter"}}})), "refused"),
    (Reply(200, sse({"type": "response.output_text.delta", "delta": "half"})), "unavailable")])
def test_failures_have_a_code_for_the_reader(gpt, openai, reply, code):
    gpt.sign_in(openai.browser)
    openai.answers[f"{chatgpt.API}/responses"] = reply
    with pytest.raises(LLMError) as e:
        list(gpt.answer("", []))
    assert e.value.code == code


def test_sign_out_revokes_and_forgets(gpt, openai):
    gpt.sign_in(openai.browser)
    assert gpt.sign_out()
    assert openai.calls[-1][2]["data"]["token"] == "refresh-0"
    assert not gpt.ready
    assert "refresh-0" not in gpt.path.read_text()
