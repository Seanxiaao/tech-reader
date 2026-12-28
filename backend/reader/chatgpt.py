"""Answers from an OpenAI model, paid for by the user's ChatGPT plan ("Sign in with ChatGPT").

Follows https://developers.openai.com/siwc/token-sharing-open-source for open-source apps: OAuth
with PKCE and a callback on this computer, then the public Responses API with the user's token.
There is no API key and no other way to pay: when the plan's limit is reached, requests fail.

The credential file is private to the user (0600), lives outside the repo and the data folder, and
its content is never logged.
"""
from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import json
import logging
import os
import secrets
import tempfile
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Callable, Iterator
from urllib.parse import parse_qs, urlencode, urlsplit

import jwt
import requests

log = logging.getLogger(__name__)

ISSUER = "https://auth.openai.com"
AUTHORIZE = f"{ISSUER}/api/accounts/authorize"
TOKEN = f"{ISSUER}/api/accounts/oauth/token"
DISCOVERY = f"{ISSUER}/.well-known/openid-configuration"
API = "https://api.openai.com/v1"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPES = f"openid profile email offline_access resource.invoke {PLAN_SCOPE}"
APP_NAME = "Tech Reader"
PORT, CALLBACK = 1455, "/auth/callback"
SIGN_IN_SECONDS = 300
# Refresh errors after which only a new sign-in helps.
DEAD_TOKEN = {"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
              "refresh_token_invalidated", "refresh_token_reused"}


class LLMError(Exception):
    """`code` is for the reader's interface: signed_out | limit | refused | unavailable."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class ChatGPT:
    def __init__(self, path: Path, model: str = "", http: requests.Session | None = None) -> None:
        self.path = path
        self._model = model
        self._http = http or requests.Session()

    # ---------- answering ----------

    @property
    def ready(self) -> bool:
        return bool(self._load().get("refresh_token"))

    def models(self) -> list[str]:
        r = self._call("GET", f"{API}/models", headers=self._auth(), timeout=30)
        if r.status_code != 200:
            raise _failure(r)
        return [m["slug"] for m in r.json().get("models", []) if m.get("visibility") == "list"]

    def model(self) -> str:
        """The configured model, or else the first one that OpenAI offers this account."""
        if not self._model:
            offered = self.models()
            if not offered:
                raise LLMError("refused", "no model is available to this ChatGPT account")
            self._model = offered[0]
        return self._model

    def answer(self, instructions: str, messages: list[dict], *, model: str = "", effort: str = "") -> Iterator[str]:
        """Pieces of the answer as they are written. Only an answer that ends without an exception
        is complete."""
        body = {"model": model or self.model(), "instructions": instructions, "input": messages, "store": False, "stream": True}
        if effort:
            body["reasoning"] = {"effort": effort}
        with self._call("POST", f"{API}/responses", headers=self._auth(), json=body, stream=True, timeout=(15, 180)) as r:
            if r.status_code != 200:
                raise _failure(r)
            try:
                for event in _events(r):
                    kind = event.get("type")
                    if kind == "response.output_text.delta":
                        yield event["delta"]
                    elif kind == "response.completed":
                        used = (event.get("response") or {}).get("usage") or {}
                        log.info("%s: %s tokens in, %s out", body["model"], used.get("input_tokens"), used.get("output_tokens"))
                        return
                    elif kind in ("response.failed", "response.incomplete", "error"):
                        detail = event.get("response") or event
                        error = detail.get("error") or detail.get("incomplete_details") or {}
                        raise _error(error.get("code") or error.get("reason") or event.get("code") or kind)
            except (requests.RequestException, ValueError) as e:
                raise LLMError("unavailable", f"the connection broke: {type(e).__name__}") from e
        raise LLMError("unavailable", "the answer stopped before its end")

    # ---------- signing in ----------

    def sign_in(self, open_browser: Callable[[str], object]) -> str:
        """Sign in through the browser on this computer. Returns the account's email address."""
        known = self._load()
        host = known.get("ext_agent_host_id") or f"urn:uuid:{uuid.uuid4()}"
        self._save({**known, "ext_agent_host_id": host})     # must be the same if this attempt fails
        state, nonce, verifier = (secrets.token_urlsafe(48) for _ in range(3))
        server = _listen()
        redirect = f"http://127.0.0.1:{server.server_port}{CALLBACK}"
        client = known.get("client_id")
        params = {
            "client_id": client or "dynamic_agent_client", "ext_agent_host_id": host,
            "response_type": "code", "redirect_uri": redirect, "scope": SCOPES, "resource": API,
            "state": state, "nonce": nonce, "code_challenge_method": "S256",
            "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode(),
        }
        if not client:
            params["agent_name_hint"] = APP_NAME
        elif known.get("id_token"):
            params["id_token_hint"] = known["id_token"]
        try:
            open_browser(f"{AUTHORIZE}?{urlencode(params)}")
            got = _wait(server, state)
        finally:
            server.server_close()

        if got.get("error"):
            raise LLMError("signed_out", f"sign-in was not completed: {got['error']}")
        issued = got.get("client_id") or client
        if not issued or issued == "dynamic_agent_client" or (client and issued != client):
            raise LLMError("signed_out", "OpenAI did not return a matching registration")
        r = self._call("POST", TOKEN, timeout=30, data={
            "grant_type": "authorization_code", "client_id": issued, "code": got.get("code", ""),
            "code_verifier": verifier, "redirect_uri": redirect, "resource": API})
        if r.status_code != 200:
            raise LLMError("signed_out", f"OpenAI refused the sign-in: {_code(r)}")
        tokens = r.json()
        who = self._identity(tokens["id_token"], issued, nonce)
        if known.get("subject") and known["subject"] != who["sub"]:
            raise LLMError("signed_out", "this is another ChatGPT account than before; sign out first")
        if PLAN_SCOPE not in tokens.get("scope", "").split():
            raise LLMError("signed_out", "permission to use the ChatGPT plan was not given")
        self._store({"client_id": issued, "ext_agent_host_id": host, "issuer": ISSUER, "subject": who["sub"],
                     "email": who.get("email", "")}, tokens)
        return who.get("email", "")

    def sign_out(self) -> bool:
        """Forget the tokens. False if OpenAI could not be told; then disconnect it in ChatGPT's settings."""
        with self._lock():
            known = self._load()
            told = True
            if known.get("refresh_token"):
                try:
                    where = self._call("GET", DISCOVERY, timeout=30).json()["revocation_endpoint"]
                    told = self._call("POST", where, timeout=30, data={
                        "token": known["refresh_token"], "token_type_hint": "refresh_token",
                        "client_id": known["client_id"]}).status_code == 200
                except (LLMError, KeyError, ValueError):
                    told = False
            # Only this computer's id stays, so that another account can sign in.
            self._save({k: known[k] for k in ("ext_agent_host_id",) if k in known})
        return told

    def _identity(self, id_token: str, client: str, nonce: str) -> dict:
        try:
            keys = self._call("GET", self._call("GET", DISCOVERY, timeout=30).json()["jwks_uri"], timeout=30).json()
            key = jwt.PyJWKSet.from_dict(keys)[jwt.get_unverified_header(id_token)["kid"]]
            who = jwt.decode(id_token, key.key, algorithms=[key.algorithm_name], audience=client, issuer=ISSUER,
                             leeway=60, options={"require": ["exp", "iss", "aud", "sub"]})
        except (jwt.PyJWTError, KeyError, ValueError) as e:
            raise LLMError("signed_out", f"the identity from OpenAI is not valid: {type(e).__name__}") from e
        if not secrets.compare_digest(str(who.get("nonce", "")), nonce):
            raise LLMError("signed_out", "the identity from OpenAI belongs to another sign-in")
        return who

    # ---------- tokens ----------

    def _auth(self) -> dict:
        with self._lock():                                   # a refresh token works once
            known = self._load()
            if not known.get("refresh_token"):
                raise LLMError("signed_out", "not signed in to ChatGPT")
            if known["expires_at"] - 120 < time.time():
                r = self._call("POST", TOKEN, timeout=30, data={
                    "grant_type": "refresh_token", "client_id": known["client_id"],
                    "refresh_token": known["refresh_token"], "resource": API})
                if r.status_code != 200:
                    code = _code(r)
                    if code not in DEAD_TOKEN:
                        raise LLMError("unavailable", f"could not renew the ChatGPT sign-in: {code}")
                    self._save({k: v for k, v in known.items() if k not in ("access_token", "refresh_token")})
                    raise LLMError("signed_out", "the ChatGPT sign-in has ended")
                known = self._store(known, r.json())
            return {"Authorization": f"Bearer {known['access_token']}"}

    def _store(self, known: dict, tokens: dict) -> dict:
        new = {**known, "expires_at": time.time() + int(tokens.get("expires_in", 3600))}
        new |= {k: tokens[k] for k in ("access_token", "refresh_token", "id_token", "scope") if tokens.get(k)}
        self._save(new)
        return new

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            raise LLMError("signed_out", f"can't read {self.path.name}: {type(e).__name__}") from e

    def _save(self, known: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent)     # mkstemp files are 0600
        with os.fdopen(fd, "w") as f:
            json.dump(known, f, indent=2)
        os.replace(tmp, self.path)

    @contextlib.contextmanager
    def _lock(self) -> Iterator[None]:
        """One refresh at a time, also between `reader serve` and the command line."""
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(self.path.with_suffix(".lock"), "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            yield

    def _call(self, method: str, url: str, **kwargs) -> requests.Response:
        try:
            return self._http.request(method, url, allow_redirects=False, **kwargs)
        except requests.RequestException as e:               # its text can hold the request
            raise LLMError("unavailable", f"could not reach OpenAI: {type(e).__name__}") from None


def _events(r: requests.Response) -> Iterator[dict]:
    """Server-sent events; OpenAI puts one JSON object in each."""
    data: list[bytes] = []
    for line in r.iter_lines(chunk_size=None):
        if line.startswith(b"data:"):
            data.append(line[5:].strip())
        elif not line and data:
            text, data = b"\n".join(data), []
            if text != b"[DONE]":
                yield json.loads(text)
    if data and data != [b"[DONE]"]:
        yield json.loads(b"\n".join(data))


def _code(r: requests.Response) -> str:
    """OpenAI's name for what went wrong. Never the whole body: it is not ours to show or log."""
    try:
        error = r.json().get("error")
    except (ValueError, AttributeError):
        error = None
    code = error.get("code") or error.get("type") if isinstance(error, dict) else error
    return str(code or f"HTTP {r.status_code}")[:80]


def _failure(r: requests.Response) -> LLMError:
    code = _code(r)
    if code.startswith("HTTP"):
        kind = {401: "signed_out", 403: "refused", 429: "limit"}.get(r.status_code, "unavailable" if r.status_code >= 500 else "refused")
        return LLMError(kind, f"OpenAI answered {code}")
    return _error(code)


def _error(code: str) -> LLMError:
    kind = "refused"
    if code in ("subscription_sharing_usage_limit_exceeded", "rate_limit_exceeded"):
        kind = "limit"
    elif code == "subscription_sharing_invalid_user":
        kind = "signed_out"
    elif code.endswith("unavailable") or code in ("server_error", "error", "response.failed"):
        kind = "unavailable"
    return LLMError(kind, f"OpenAI answered {code}")


# ---------- the browser's way back ----------

def _listen() -> HTTPServer:
    class Callback(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parts = urlsplit(self.path)
            got = {k: v[0] for k, v in parse_qs(parts.query).items()}
            ours = parts.path == CALLBACK and secrets.compare_digest(got.get("state", ""), self.server.state)
            if ours:
                self.server.got = got
            self.send_response(200 if ours else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            if ours:
                self.wfile.write("<p>完成，可以关掉这个页面，回到终端。</p>".encode())

        def log_message(self, *_) -> None:                   # the address holds the code
            pass

    try:
        server = HTTPServer(("127.0.0.1", PORT), Callback)
    except OSError:                                          # in use, for example by Codex
        server = HTTPServer(("127.0.0.1", 0), Callback)
    server.state, server.got = "", None
    return server


def _wait(server: HTTPServer, state: str) -> dict:
    server.state = state
    server.timeout = 1
    end = time.monotonic() + SIGN_IN_SECONDS
    while server.got is None:
        if time.monotonic() > end:
            raise LLMError("signed_out", "nobody finished the sign-in in the browser")
        server.handle_request()
    return server.got
