#!/usr/bin/env python3
"""Runs the new image the way the server does, against a small fake website, and uses the reader as
Ye does: collect an article, read it, highlight it, restart. A merge is released only if this passes.

    integration_test.py <new version> [<version running now>]

With a second version, that one fills the library first, so the new one must cope with existing
data. Uses /data/reader, so it is for throwaway machines such as CI. Standard library only.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

COMPOSE = ["docker", "compose", "-f", str(Path(__file__).with_name("compose.yaml"))]
DATA = Path("/data/reader")
BASE = "http://127.0.0.1:8000"
SENTENCE = "Raft elects a leader by majority vote and uses terms to detect stale leaders."
PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360606060"
                    "0000000500010d0a2db40000000049454e44ae426082")


def compose(version: str, *args: str, capture: bool = False) -> str:
    done = subprocess.run([*COMPOSE, *args], check=True, text=True, stdout=subprocess.PIPE if capture else None,
                          env={**os.environ, "READER_VERSION": version})
    return done.stdout or ""


def call(path: str, body: dict | None = None, **headers: str):
    request = urllib.request.Request(BASE + path, None if body is None else json.dumps(body).encode(),
                                     {"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(request, timeout=10) as response:
        data = response.read()
        return json.loads(data) if "json" in response.headers.get("Content-Type", "") else data


def website(folder: Path, posts: list[str]) -> None:
    items = "".join(f"<item><title>{p.title()} post</title><link>http://site:8080/{p}.html</link>"
                    f"<pubDate>Tue, 0{i} Dec 2026 10:00:00 GMT</pubDate><description>About {p}</description></item>"
                    for i, p in enumerate(posts, 1))
    (folder / "feed.xml").write_text(f'<?xml version="1.0"?><rss version="2.0"><channel>{items}</channel></rss>')
    (folder / "pic.png").write_bytes(PNG)
    for p in posts:
        text = "".join(f"<p>{p.title()} part {n}. {' '.join([SENTENCE] * 5)}</p>" for n in range(6))
        (folder / f"{p}.html").write_text(
            f'<html lang="en"><head><title>{p.title()} post</title></head><body><nav><a href="/">Home</a></nav>'
            f'<article><h1>{p.title()} post</h1>{text}<figure><img src="/pic.png" width="600" height="300">'
            f"</figure></article></body></html>")


def collect(version: str) -> None:
    compose(version, "run", "--rm", "-T", "worker", "reader", "sources", "sync", "--file", "/data/test-sources.yaml")
    compose(version, "run", "--rm", "-T", "worker", "reader", "ingest", "--force")


def titles() -> set[str]:
    return {item["title"] for item in call("/api/items")["items"]}


def expect(what: str, ok: object) -> None:
    print(("ok    " if ok else "FAIL  ") + what, flush=True)
    if not ok:
        raise SystemExit(1)


def read_and_highlight(title: str) -> str:
    item = next(i for i in call("/api/items")["items"] if i["title"] == title)
    article = call(f"/api/items/{item['id']}")
    expect(f"{title}: full text, without the menu",
           article["has_full_text"] and SENTENCE in article["content_html"] and "Home" not in article["content_html"])
    expect(f"{title}: its image is served from our copy", '/api/images/' in article["content_html"])
    image = article["content_html"].split('src="')[1].split('"')[0]
    expect(f"{title}: the image is intact", call(image) == PNG)
    pid = article["content_html"].split(f">{title.split()[0]} part 0")[0].rsplit('data-pid="', 1)[1].split('"')[0]
    word = title.split()[0]
    call(f"/api/items/{item['id']}/highlights", {"paragraph_id": pid, "start": 0, "end": len(word), "text": word})
    call(f"/api/items/{item['id']}/star", {}, **{"X-Reader-Device": "mac"})
    return item["id"]


def main(new: str, running: str | None) -> None:
    site = Path(tempfile.mkdtemp())
    site.chmod(0o755)
    website(site, ["alpha"])
    (DATA / "test-sources.yaml").write_text(json.dumps({"sources": [      # JSON is YAML
        {"slug": "site", "name": "Site", "adapter": "rss", "url": "http://site:8080/feed.xml"}]}))
    first = running or new
    compose(first, "up", "-d", "--wait", "--wait-timeout", "90", "web")
    subprocess.run(["docker", "run", "-d", "--rm", "--name", "site", "--network", "reader_default", "-v", f"{site}:/site:ro",
                    "python:3.12-slim", "python", "-m", "http.server", "8080", "-d", "/site"], check=True,
                   stdout=subprocess.DEVNULL)
    time.sleep(2)
    collect(first)
    print(f"--- library made with {'the running version' if running else 'the new version'}")
    alpha = read_and_highlight("Alpha post")

    website(site, ["alpha", "beta"])
    compose(new, "up", "-d", "--wait", "--wait-timeout", "90")
    print("--- new version on that library")
    collect(new)
    expect("collects the new article, and the old one only once", titles() == {"Alpha post", "Beta post"})
    read_and_highlight("Beta post")
    old = call(f"/api/items/{alpha}")
    expect("the earlier highlight and star are still there", len(old["highlights"]) == 1 and old["starred"])
    expect("search finds the text", len(call("/api/search?q=stale+leaders")["items"]) == 2)
    expect("the page itself loads", b'id="root"' in call("/"))
    try:
        call("/api/counts", Host="elsewhere.example")
        refused = False
    except urllib.error.HTTPError as e:
        refused = e.code == 403
    expect("other host names are refused", refused)

    compose(new, "restart")
    compose(new, "up", "-d", "--wait", "--wait-timeout", "90")
    expect("everything survives a restart", titles() == {"Alpha post", "Beta post"}
           and len(call(f"/api/items/{alpha}")["highlights"]) == 1)
    states = [json.loads(line) for line in compose(new, "ps", "--format", "json", capture=True).splitlines()]
    expect("both programs keep running", {s["Service"]: s["State"] for s in states} == {"web": "running", "worker": "running"})
    # What the server sends to CloudWatch every 5 minutes, without sending it.
    seen = json.loads(subprocess.run(["sudo", "python3", str(Path(__file__).with_name("server_watch.py")), "--dry-run"],
                                     check=True, text=True, stdout=subprocess.PIPE).stdout.splitlines()[-1])
    expect(f"monitoring sees it running, and its logs: {seen}", seen["healthy"] and set(seen["lines"]) == {"web", "worker"})


if __name__ == "__main__":
    version, before = sys.argv[1], (sys.argv[2:] or [""])[0] or None
    try:
        main(version, before)
    except BaseException:
        compose(version, "logs", "--tail", "60")
        raise
    finally:
        subprocess.run(["docker", "rm", "-f", "site"], capture_output=True)
        compose(version, "down")
