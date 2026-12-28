# tech-reader

A personal tech reader: a small, curated set of engineering blogs and papers, fetched as full text, read in one clean place, with highlights and reading events recorded from day one. Built for one user.

The product spec lives in the PRD (Google Doc). This repo follows its milestones:

| Milestone | Scope | Status |
|---|---|---|
| M1 weekend 1 | Ingestion core: sources, adapters, polite fetching, full-text extraction + validation, paragraph ids, dedupe | ✅ |
| M1 weekend 2 | FastAPI + React reader: inbox, reading view, highlights, read events, search, manual import | ✅ |
| M1 weekend 3 | AWS deploy: CDK (EC2 + IAM role + SSM), Docker, Tailscale, snapshots | next |

## Layout

```
backend/reader/
  db/            schema.sql (UUID keys, updated_at, soft delete) + queries
  ingest/
    adapters/    rss (with category / URL filters), category_page (sections without a feed)
    fetch.py     politeness: 2 s per host, robots.txt, ETag / If-Modified-Since, retries
    extract.py   trafilatura -> readability -> CSS selector, each result validated
    normalize.py blocks with stable ids: p<index>-<sha1 of text>
    pipeline.py  discover -> fetch original -> archive raw HTML -> extract -> store
  blobstore.py   raw HTML / PDFs (local folder now, S3 later)
  sources.py     config/sources.yaml <-> database, OPML import
  ask.py         questions about a passage: prompt, conversations
  translate.py   Chinese below the English, stored per paragraph
  chatgpt.py     answers from the user's ChatGPT plan (sign-in, tokens, streaming)
  service.py     what the reader can do: list, file, highlight, search, log events
  api/           FastAPI routes and request safety; also serves web/dist
  cli.py         `reader` command
web/             React + Vite + TypeScript reader
config/sources.yaml   the sources, with per-source fetch settings
```

## How ingestion works

1. **Discover.** An adapter lists new article URLs. Feeds are only a list of links: 11 of the original 23 feeds carry just a summary, so the feed body is never trusted as the article.
2. **Fetch the original page**, following redirects and reading `<link rel="canonical">`. The canonical URL is the dedupe key, so the same post reached from two feeds (or with tracking parameters) is stored once.
3. **Archive the raw HTML** in the blob store, so extraction can be re-run later without hitting the site again.
4. **Extract and validate.** Try trafilatura, then readability, then the source's CSS selector. A result passes only if it has at least 150 words, is clearly longer than the feed summary, and is not mostly links. If nothing passes, fall back to the feed's own full content, else keep the summary and mark the item `summary_only`.
5. **Normalize** into blocks (`p`, `h2`, `pre`, `li` ...) with ids that stay the same while a block's text is unchanged. Highlights point at these ids.

A new source brings in only its 10 newest posts; older ones are remembered so they never show up later as "new". One failing source or article never stops the rest; a failed article is retried on the next run.

## Run it

```bash
cd backend
pip install -e ".[dev]"
python -m pytest -q

export READER_DATA_DIR=~/.tech-reader/data          # database + blobs go here
reader sources sync                     # load config/sources.yaml
reader ingest --force                   # fetch every source once
reader stats                            # what came in, by source and extraction status
reader import https://example.com/post  # manual import (lands in "later")
reader worker                           # keep running, fetching sources when due
```

## Install it like an app

Needs https (or localhost). iPhone: Safari, Share, Add to Home Screen. Mac: Chrome, ⋮, Cast, save and share, Install; or Safari, File, Add to Dock. It opens where you left it; each device remembers its own place. There is no offline mode.

## Ask about a passage

Select text in an article and press `a`. The answer comes from an OpenAI model and counts against your own ChatGPT Plus or Pro plan ([Sign in with ChatGPT](https://developers.openai.com/siwc/token-sharing-open-source)); there is no API key.

```bash
reader chatgpt sign-in     # once, in the browser on this computer
reader chatgpt models      # what your account offers; choose one with READER_CHATGPT_MODEL
reader chatgpt sign-out
```

Each question sends the article's text, the passage and the conversation to OpenAI. The sign-in is stored in `~/.config/tech-reader/chatgpt.json`, readable only by you. Until you sign in, the button is not shown.

## Chinese below the English

Press `t` in an article, or 中英对照 at the top. Each paragraph gets its Chinese translation below it, from the top down; code and tables stay as they are. This uses the same ChatGPT sign-in: the article's text is sent to OpenAI the first time you open it with the switch on, and the translation is stored, so it is made only once. The default model is `gpt-6.1-terra`; choose another with `READER_TRANSLATE_MODEL`.

## License

[MIT](LICENSE). It covers this code, not the articles it fetches.
