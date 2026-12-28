# AGENTS.md

Context for working on this repo. Read this first.

## What this is

A personal tech reader for one user (Ye). It ingests a small, curated set of engineering blogs and papers as **full text**, offers a clean reading view with highlights, and records reading events from day one. Recommendation and "knowledge state" features come in phase 2 and depend on the data phase 1 collects.

Full spec: `docs/PRD.md` (Chinese; exported from the master Google Doc https://docs.google.com/document/d/1IA8giC9toZzmyYtZazURENzZakZSEuKemUI3xYI3qlg/edit).
Section 16 of the PRD is the decision record; follow it.
Current status, open risks and next steps: `docs/HANDOFF.md`.

## Milestones

| | Scope | Status |
|---|---|---|
| M1 weekend 1 | Ingestion core (backend/reader/ingest) | done; live run 2026-12-24: 222 of 229 articles in full text |
| M1 weekend 2 | FastAPI API + React (Vite, TypeScript) web reader: inbox, filters, reading view, j/k/e/s shortcuts, highlights anchored to paragraph ids, read_tick events, FTS search, manual import (URL, arXiv ID) | done |
| M1 weekend 3 | Deploy: CDK (Python) for EC2 t4g.micro in us-west-2, IAM role, SSM Session Manager (no SSH), EBS snapshots, $15 budget alarm; Docker; Tailscale for access | next |

M1 = all P0 requirements in the PRD. P1 (PWA install, Obsidian export, paper channels HF/OpenReview, source health UI) is M2. Don't pull P1/P2 into M1.

## Decisions that constrain the code

- **Ingestion:** feeds only discover URLs. Always fetch the original page, archive raw HTML in the BlobStore, extract (trafilatura -> readability -> per-source CSS selector), validate, then fall back to feed content, then summary only. Never trust feed bodies as the article.
- **Politeness:** >= 2 s between requests per host, obey robots.txt, conditional GET, max 3 tries with backoff, identifiable User-Agent.
- **Dedupe key:** normalized canonical URL (after redirects and `rel=canonical`). Then: exactly the same title from another source within 7 days. Never fuzzy titles; they are mostly part 1 / part 2.
- **Paragraph ids:** `p<index>-<sha1(text)[:8]>`. Highlights point at these. Don't change the scheme without a migration plan.
- **Text rule:** a paragraph's `text` is exactly the textContent of its HTML, so highlight offsets match the browser. Whitespace is collapsed in the HTML itself (`normalize.py`).
- **Images:** downloaded into the BlobStore after the article is stored (`images` table). `content_html` keeps the original address, which is the fallback when a download fails.
- **Not in M1** (decided 2026-12-25): PDF support, editing sources in the UI, tag filter, conference and classics views.
- **API safety:** no login, so `reader/api` refuses unknown Host names, cross-site Origins and non-JSON writes. Behind Tailscale, set `READER_ALLOWED_HOSTS`. Logic lives in `reader/service.py`, not in the routes.
- **Sync-ready schema:** UUID keys, `updated_at` and `deleted_at` (soft delete) on every table; `events` is append-only. Phase 2 adds SwiftUI macOS + iOS apps that sync by `updated_at`.
- **"Finished" is computed** at query time from raw read_tick events (blog: scroll >= 90%, paper: >= 80% of body, active time >= 30% of estimate, min 30 s, or manual). Store raw signals, not the verdict.
- **API is action-shaped** (highlight paragraph, archive item, ...). Phase 3 may expose these as tools to a voice agent.
- **LLM layer (phase 2):** model-agnostic, abstracted by task (ClaimExtractor, ClaimJudge, Embedder); provider chosen in config.
- **Ask about a passage** (`ask.py`, decided 2026-12-27): any object with `ready`, `model()` and `answer()` can be the model. Today it is the user's ChatGPT plan (`chatgpt.py`), so no request may be made without the user asking a question or having 中英对照 switched on (next rule). Article text is untrusted: answers are shown as text, never as HTML, and the model gets no tools.
- **Chinese below the English** (`translate.py`, decided 2026-12-27): an article is translated when it is opened with 中英对照 on, never ahead of time, and stored per paragraph id so it is paid for once. The model sees numbered marks instead of tags and its answer is escaped, so it cannot write HTML. Translations are extra elements without `data-pid`: highlights, questions and progress keep to the English. Model: `READER_TRANSLATE_MODEL`.
- **Sources:** `config/sources.yaml` is the source of truth; `reader sources sync` applies it. English sources only for now; manual import accepts any language.
- **Public repo:** never commit secrets, tokens, `.env`, or the `data/` folder.

## Commands

```bash
cd backend && pip install -e ".[dev]"
python -m pytest -q                      # must pass before every commit
export READER_DATA_DIR=~/.tech-reader/data
reader sources sync && reader ingest --force && reader stats
reader serve                             # API and web reader on http://127.0.0.1:8000

cd web && npm ci && npm run build        # build the web reader that `reader serve` shows
npm run dev                              # or: live reload on :5173, with `reader serve` running
npm run e2e                              # browser tests on fake articles (first: npx playwright install chromium)

cd backend
reader images                            # download article images still missing (ingest does this too)
reader reextract                         # after changing extraction rules: redo from archived HTML, no network
```

## Deployment and secrets

`infra/` holds the AWS setup (design: `docs/DESIGN-M1-DEPLOY.md`, steps: `infra/README.md`). The repo is public:

- Never write account ids, resource ids, tailnet names, emails or credentials into a file git tracks, a commit message or a PR. Local settings go in `infra/.env`.
- Run once per clone: `git config core.hooksPath .githooks`. The hook and CI run `scripts/check_secrets.py`. If it stops you, remove the value; don't bypass it.
- **Monitoring stays inside CloudWatch's free allowance** (Ye, 2026-12-27): `infra/server_watch.py` is the only sender and caps itself; logs are kept for 21 days. Don't add metrics, alarms, dashboards or a trail without checking the numbers in `infra/README.md`.
- AWS is changed only through CDK, by the `deploy` job in CI. A merge to `main` is released on its own once the integration test passes; changes to AWS resources, the data disk or the pipeline wait for Ye on the `aws-changes` environment. Agents never approve it, and merge only when Ye says so. `infra/stack.sh deploy account` (roles, budget, log group, alarm topic) runs from the Mac and needs Ye's go-ahead each time.

## Immediate next step

The first live run is done (results in `docs/HANDOFF.md`). M1 weekend 2 is done too (design: `docs/DESIGN-M1-WEB.md`). M1 weekend 3 (deployment) has its code; it goes live once Ye has the AWS and Tailscale accounts. When a source later shows `summary_only`, `too_short`, `shorter_than_expected` or a failed discover, inspect the archived raw HTML, then fix it in `config/sources.yaml` (selector / link_pattern / filter) or in the extractor, and add a test that reproduces it.

## Parallel worktrees (Orca)

This repo is often worked on by several agents at once, each in its own git worktree.

- Point every worktree at one shared data folder, outside the repo: `export READER_DATA_DIR=~/.tech-reader/data`. Otherwise each worktree gets its own empty database.
- Each worktree needs its own venv (`backend/.venv`); don't share one across worktrees.
- Keep one task per worktree and per branch; merge to `main` only after `python -m pytest -q` passes.
- Live ingestion is polite (2 s per host). Don't run `reader ingest` from two worktrees at the same time against the same data folder.
