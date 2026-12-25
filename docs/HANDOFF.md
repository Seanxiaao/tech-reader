# Handoff (2026-12-24)

Work so far happened in a claude.ai chat with a sandbox that could not reach the live sites. This file says where things stand, so a coding agent (Claude Code, Codex, ... usually launched from Orca) can continue.

## Done

- PRD v0.2 written and reviewed: `docs/PRD.md` (Chinese; the Google Doc is the master copy). Section 16 lists the decisions.
- **M1 weekend 1, the ingestion core** (`backend/reader/`): config, SQLite schema with FTS5, LocalBlobStore, URL normalization, a polite fetcher, RSS and category-page adapters, HTML normalization with paragraph ids, extraction and validation, the pipeline, source sync from YAML and OPML, and the CLI. 28 offline tests pass.
- `config/sources.yaml`: 23 sources, with the special cases already settled (see the comments in that file).
- Separate repo `github.com/Seanxiaao/category-feeds`: a GitHub Action that builds RSS for Discord, Stripe and OpenAI engineering. It was a stopgap for the Inoreader trial. Retire it once this app ingests those sources itself (the code here already does).

## Not verified yet

The ingestion code has **never run against the real sites**. Expect some sources to need fixes. Likely problem areas:

- Discord and Stripe category pages (`category_page` adapter): the link patterns came from page snapshots and may change.
- Sites that block or slow down non-browser clients (some return 403 to unknown User-Agents).
- Extraction validation thresholds (≥150 words, ≥2× the summary, containing the summary's first sentence, link density ≤ 0.4) could reject good articles on some sites.
- Uber Engineering has no working feed. It is not in sources.yaml; PRD 6.2 still lists it and needs updating.

## Next steps, in order

1. **Live run.** `reader sources sync && reader ingest --force && reader stats`. For each failing or `summary_only` source: look at the archived raw HTML under `$READER_DATA_DIR/blobs/raw/`, fix the config or the extractor, and add a regression test. Target: every source yields full text, or is consciously marked summary-only with a reason.
2. **Push** to a new public repo `github.com/Seanxiaao/<name>` (create it empty: no README, .gitignore or license). Ask Ye about adding an MIT LICENSE.
3. **M1 weekend 2:** FastAPI API and a React + Vite + TypeScript web reader. Scope is in CLAUDE.md and PRD section 7. Keep the API action-shaped.
4. **M1 weekend 3:** CDK deploy (see CLAUDE.md), then re-run all sources from EC2, because the server's IP may be treated differently from a home connection.

## Working agreements with Ye

- Ye reads in Chinese and English. Explanations in Chinese are welcome; code, comments and commits are in English.
- Ye prefers concrete, structured explanations with code examples over abstract ones.
- Product and scope decisions are discussed before they are built. If a fix would change the PRD (a new source, a dropped requirement, a changed threshold), raise it rather than deciding silently.
- Use personal accounts only (personal GitHub, personal AWS). Never commit secrets, tokens or `data/`.
