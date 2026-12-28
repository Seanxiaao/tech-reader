"""Command line entry point:  reader <command>

  reader sources sync                 apply config/sources.yaml to the database
  reader sources import-opml FILE     print a sources.yaml built from an OPML export
  reader sources export-opml          print the feeds as OPML for other readers
  reader sources list                 sources with health (last fetch, failures)
  reader ingest [--source SLUG] [--force]   run due sources once (or the ones named)
  reader reextract [--source SLUG]    redo extraction from archived HTML, no network
  reader images                       download article images that are still missing
  reader worker [--tick SECONDS]      loop forever, running sources when they are due
  reader import URL                   manual import of one article (or an arXiv ID)
  reader serve [--port N]             the API and web reader, on this computer only by default
  reader chatgpt sign-in|sign-out|models   answers from your ChatGPT plan, for "ask about this passage"
  reader stats                        item counts by source and extraction status
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

import yaml

from reader import db, sources
from reader.blobstore import LocalBlobStore
from reader.config import Settings
from reader.ingest.fetch import Fetcher
from reader.ingest.pipeline import Pipeline

DEFAULT_SOURCES = Path(__file__).resolve().parents[2] / "config" / "sources.yaml"


def build(settings: Settings) -> tuple[Pipeline, object]:
    conn = db.connect(settings.db_path)
    pipeline = Pipeline(settings, conn, Fetcher(settings, conn), LocalBlobStore(settings.blob_dir))
    return pipeline, conn


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="reader")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("sources")
    ssub = sp.add_subparsers(dest="action", required=True)
    s_sync = ssub.add_parser("sync")
    s_sync.add_argument("--file", type=Path, default=DEFAULT_SOURCES)
    s_opml = ssub.add_parser("import-opml")
    s_opml.add_argument("file", type=Path)
    s_out = ssub.add_parser("export-opml")
    s_out.add_argument("--file", type=Path, default=DEFAULT_SOURCES)
    ssub.add_parser("list")

    ing = sub.add_parser("ingest")
    ing.add_argument("--source", action="append", dest="slugs")
    ing.add_argument("--force", action="store_true", help="run every source, due or not")

    rex = sub.add_parser("reextract")
    rex.add_argument("--source", action="append", dest="slugs")

    sub.add_parser("images")

    wk = sub.add_parser("worker")
    wk.add_argument("--tick", type=int, default=300, help="seconds between due-source checks")

    imp = sub.add_parser("import")
    imp.add_argument("url")

    srv = sub.add_parser("serve")
    srv.add_argument("--host", default="127.0.0.1")
    srv.add_argument("--port", type=int, default=8000)

    gpt = sub.add_parser("chatgpt")
    gpt.add_argument("action", choices=["sign-in", "sign-out", "models"])

    sub.add_parser("stats")
    args = p.parse_args(argv)

    settings = Settings.from_env()

    if args.cmd == "sources" and args.action == "import-opml":
        print(yaml.safe_dump(sources.from_opml(args.file.read_text()), sort_keys=False, allow_unicode=True))
        return 0

    if args.cmd == "sources" and args.action == "export-opml":
        xml, skipped = sources.to_opml(sources.load(args.file))
        print(xml, end="")
        if skipped:
            print(f"left out, no feed: {', '.join(skipped)}", file=sys.stderr)
        return 0
    if args.cmd == "chatgpt":
        return _chatgpt(settings, args.action)
    if args.cmd == "serve":
        import uvicorn

        from reader.api import create_app
        uvicorn.run(create_app(settings), host=args.host, port=args.port)
        return 0

    pipeline, conn = build(settings)

    if args.cmd == "sources" and args.action == "sync":
        print(sources.sync(conn, sources.load(args.file), default_interval=settings.default_fetch_interval_min))
    elif args.cmd == "sources" and args.action == "list":
        for r in db.list_sources(conn, enabled_only=False):
            flag = "" if r["enabled"] else "  [disabled]"
            err = f"  last error: {r['last_error']}" if r["last_error"] else ""
            print(f"{r['slug']:28} {r['adapter']:14} last={r['last_fetched_at'] or '-':26} "
                  f"fails={r['fail_count']}{flag}{err}")
    elif args.cmd == "ingest":
        _print_reports(pipeline.run(args.slugs, force=args.force))
    elif args.cmd == "reextract":
        for slug, counts in pipeline.reextract(args.slugs).items():
            print(f"{slug:28} {counts}")
        print("run `reader images` to download new images")
    elif args.cmd == "images":
        print(pipeline.download_images())
    elif args.cmd == "worker":
        logging.info("worker started; checking every %ss", args.tick)
        while True:
            reports = pipeline.run()
            if reports:
                _print_reports(reports)
            time.sleep(args.tick)
    elif args.cmd == "import":
        status, item_id = pipeline.import_url(args.url)
        print(f"{status}: {item_id}")
        pipeline.download_images()
    elif args.cmd == "stats":
        for r in conn.execute("""SELECT s.slug, i.content_source, i.extraction_status, COUNT(*) n, AVG(i.word_count) w
                                 FROM items i JOIN sources s ON s.id = i.source_id
                                 GROUP BY 1, 2, 3 ORDER BY 1, 2"""):
            print(f"{r['slug']:28} {r['content_source']:13} {r['extraction_status']:30} n={r['n']:<4} avg_words={int(r['w'] or 0)}")
    return 0


def _chatgpt(settings: Settings, action: str) -> int:
    import webbrowser

    from reader.chatgpt import ChatGPT, LLMError
    gpt = ChatGPT(settings.chatgpt_file, settings.chatgpt_model)
    try:
        if action == "sign-in":
            print("Opening the browser. Finish signing in there; this waits for 5 minutes.")
            gpt.sign_in(webbrowser.open)
            print("Signed in. Set how much of your plan this may use: https://chatgpt.com/settings/usage")
        elif action == "sign-out":
            told = gpt.sign_out()
            print("Signed out." if told else "Signed out here, but OpenAI could not be told. "
                  "Disconnect Tech Reader in ChatGPT's settings.")
        else:
            print("\n".join(gpt.models()))
    except LLMError as e:
        print(e, file=sys.stderr)
        return 1
    return 0


def _print_reports(reports) -> None:
    for r in reports:
        if not r.ok:
            print(f"FAIL {r.slug}: {r.error}")
        elif r.not_modified:
            print(f"ok   {r.slug}: not modified")
        else:
            print(f"ok   {r.slug}: discovered={r.discovered} added={r.added} dup={r.duplicates} "
                  f"skipped_first_run={r.skipped_first_run} failed={r.failed} {r.statuses or ''}")


if __name__ == "__main__":
    sys.exit(main())
