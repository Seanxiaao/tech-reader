# Handoff (2026-12-24)

Work so far happened in a claude.ai chat with a sandbox that could not reach the live sites. This file says where things stand, so a coding agent (Claude Code, Codex, ... usually launched from Orca) can continue.

## Done

- PRD v0.2 written and reviewed: `docs/PRD.md` (Chinese; the Google Doc is the master copy). Section 16 lists the decisions.
- **M1 weekend 1, the ingestion core** (`backend/reader/`): config, SQLite schema with FTS5, LocalBlobStore, URL normalization, a polite fetcher, RSS and category-page adapters, HTML normalization with paragraph ids, extraction and validation, the pipeline, source sync from YAML and OPML, and the CLI. Offline tests pass.
- `config/sources.yaml`: 23 sources, with the special cases already settled (see the comments in that file).
- Separate repo `github.com/Seanxiaao/category-feeds`: a GitHub Action that builds RSS for Discord, Stripe and OpenAI engineering. It was a stopgap for the Inoreader trial. Retire it once this app ingests those sources itself (the code here already does).

## Live run (2026-12-24, from a home connection)

All 23 sources were reachable. 222 of 229 articles have full text extracted from the original page. The other 7 are `summary_only` on purpose: 6 short Jepsen announcements and 1 Eugene Yan talk page, all under 150 words.

Fixed, each with a regression test: summary checks that rejected good articles, truncated trafilatura output, text lost around inline code, titles and dates of Discord and Stripe, and failed articles never retried after a 304.

Still open:

- `summary_not_found` is now a warning in `items.meta_json`, not a rejection. About half of the articles carry it, so it is a hint for debugging, not an alarm.
- Uber Engineering has no working feed. It is not in sources.yaml; PRD 6.2 still lists it and needs updating.

## Next steps, in order

1. ~~**Live run.**~~ Done, see above.
2. ~~**Push**~~ to `github.com/Seanxiaao/tech-reader`: done. Ask Ye about adding an MIT LICENSE.
3. **M1 weekend 2:** FastAPI API and a React + Vite + TypeScript web reader. Design and build order: `docs/DESIGN-M1-WEB.md`. Steps 1 (images, math, lists, text rule), 2 (API) and 3 (inbox, reading view, shortcuts) are done; step 4 (highlights, events, search, import in the UI) is next.
4. **M1 weekend 3:** CDK deploy (see CLAUDE.md), then re-run all sources from EC2, because the server's IP may be treated differently from a home connection.

## Working agreements with Ye

- Ye reads in Chinese and English. Explanations in Chinese are welcome; code, comments and commits are in English.
- Ye prefers concrete, structured explanations with code examples over abstract ones.
- Product and scope decisions are discussed before they are built. If a fix would change the PRD (a new source, a dropped requirement, a changed threshold), raise it rather than deciding silently.
- Use personal accounts only (personal GitHub, personal AWS). Never commit secrets, tokens or `data/`.
