-- Every table: UUID primary key, updated_at and soft delete (deleted_at), so the
-- phase-2 native apps can sync by updated_at. events is append-only.

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS sources (
  id                  TEXT PRIMARY KEY,
  slug                TEXT NOT NULL UNIQUE,
  name                TEXT NOT NULL,
  adapter             TEXT NOT NULL,          -- rss | category_page | manual
  tier                TEXT NOT NULL,          -- blog | paper | manual
  url                 TEXT,
  config_json         TEXT NOT NULL DEFAULT '{}',
  enabled             INTEGER NOT NULL DEFAULT 1,
  fetch_interval_min  INTEGER NOT NULL DEFAULT 120,
  last_fetched_at     TEXT,
  last_ok_at          TEXT,
  fail_count          INTEGER NOT NULL DEFAULT 0,
  last_error          TEXT,
  created_at          TEXT NOT NULL,
  updated_at          TEXT NOT NULL,
  deleted_at          TEXT
);

CREATE TABLE IF NOT EXISTS items (
  id                  TEXT PRIMARY KEY,
  source_id           TEXT NOT NULL REFERENCES sources(id),
  url                 TEXT NOT NULL,           -- URL as discovered
  canonical_url       TEXT NOT NULL UNIQUE,    -- after redirects + rel=canonical; dedupe key
  external_id         TEXT,                    -- arXiv ID / DOI when known
  title               TEXT NOT NULL,
  author              TEXT,
  summary             TEXT,                    -- the feed's own summary, kept for validation and fallback
  published_at        TEXT,
  discovered_at       TEXT NOT NULL,
  fetched_at          TEXT,
  content_html        TEXT,                    -- normalized; every block carries data-pid
  content_text        TEXT,
  raw_blob_key        TEXT,                    -- original HTML in the BlobStore, for re-extraction
  content_source      TEXT NOT NULL,           -- extracted | feed | summary_only
  extraction_method   TEXT,                    -- trafilatura | readability | selector | feed
  extraction_status   TEXT NOT NULL,           -- ok | too_short | ... | failed
  extractor_version   TEXT NOT NULL,
  word_count          INTEGER NOT NULL DEFAULT 0,
  lang                TEXT,
  meta_json           TEXT NOT NULL DEFAULT '{}',
  state               TEXT NOT NULL DEFAULT 'inbox',   -- inbox | later | read | archived
  starred             INTEGER NOT NULL DEFAULT 0,
  created_at          TEXT NOT NULL,
  updated_at          TEXT NOT NULL,
  deleted_at          TEXT
);
CREATE INDEX IF NOT EXISTS items_inbox ON items(state, published_at DESC) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS items_source ON items(source_id, discovered_at DESC);
CREATE INDEX IF NOT EXISTS items_updated ON items(updated_at);

-- One row per block of normalized content. pid = "p<index>-<content hash>" stays
-- stable across re-extraction while the block's text is unchanged (N-1).
CREATE TABLE IF NOT EXISTS paragraphs (
  item_id   TEXT NOT NULL REFERENCES items(id),
  pid       TEXT NOT NULL,
  idx       INTEGER NOT NULL,
  kind      TEXT NOT NULL,                   -- p | h2 | pre | li | blockquote | ...
  text      TEXT NOT NULL,
  PRIMARY KEY (item_id, pid)
);

-- Images used in articles, downloaded so posts stay readable when the site goes away (A-3).
-- content_html keeps the original address; the local copy is used when status = 'ok'.
CREATE TABLE IF NOT EXISTS images (
  id            TEXT PRIMARY KEY,
  url           TEXT NOT NULL UNIQUE,
  status        TEXT NOT NULL DEFAULT 'pending',   -- pending | ok | failed
  blob_key      TEXT,
  content_type  TEXT,
  bytes         INTEGER,
  attempts      INTEGER NOT NULL DEFAULT 0,
  error         TEXT,
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL,
  deleted_at    TEXT
);
CREATE INDEX IF NOT EXISTS images_pending ON images(status) WHERE status = 'pending';

CREATE TABLE IF NOT EXISTS highlights (
  id            TEXT PRIMARY KEY,
  item_id       TEXT NOT NULL REFERENCES items(id),
  paragraph_id  TEXT NOT NULL,
  start_offset  INTEGER NOT NULL,            -- character offsets inside the paragraph text
  end_offset    INTEGER NOT NULL,
  text          TEXT NOT NULL,               -- quoted text, used to re-anchor if the paragraph changes
  note          TEXT,
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL,
  deleted_at    TEXT
);
CREATE INDEX IF NOT EXISTS highlights_item ON highlights(item_id) WHERE deleted_at IS NULL;

-- Questions to the model about a passage, with its answers.
CREATE TABLE IF NOT EXISTS chats (
  id          TEXT PRIMARY KEY,
  item_id     TEXT NOT NULL REFERENCES items(id),
  parts_json  TEXT NOT NULL,                 -- [{paragraph_id, start, end, text}], as in highlights
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL,
  deleted_at  TEXT
);
CREATE INDEX IF NOT EXISTS chats_item ON chats(item_id) WHERE deleted_at IS NULL;

CREATE TABLE IF NOT EXISTS chat_messages (
  id          TEXT PRIMARY KEY,
  chat_id     TEXT NOT NULL REFERENCES chats(id),
  idx         INTEGER NOT NULL,
  role        TEXT NOT NULL,                 -- user | assistant
  text        TEXT NOT NULL,
  model       TEXT,                          -- who wrote it, for answers
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL,
  deleted_at  TEXT,
  UNIQUE (chat_id, idx)
);

-- Chinese for a paragraph. Can be made again, like paragraphs; the pid holds a hash of the English.
CREATE TABLE IF NOT EXISTS translations (
  item_id     TEXT NOT NULL REFERENCES items(id),
  pid         TEXT NOT NULL,
  html        TEXT NOT NULL,                 -- empty: the model left it out twice
  model       TEXT NOT NULL,
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL,
  PRIMARY KEY (item_id, pid)
);

CREATE TABLE IF NOT EXISTS events (
  id          TEXT PRIMARY KEY,
  item_id     TEXT REFERENCES items(id),
  type        TEXT NOT NULL,                 -- impression | open | read_tick | finished | archive | star | highlight | open_original ...
  value_json  TEXT NOT NULL DEFAULT '{}',
  device      TEXT,
  ts          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_item ON events(item_id, ts);

-- Every URL a source has ever shown us, ingested or not. Lets the first run skip
-- old posts (F-6) without them reappearing later as "new".
CREATE TABLE IF NOT EXISTS seen_urls (
  source_id   TEXT NOT NULL REFERENCES sources(id),
  url         TEXT NOT NULL,
  status      TEXT NOT NULL,                 -- ingested | skipped_first_run | duplicate
  first_seen  TEXT NOT NULL,
  PRIMARY KEY (source_id, url)
);

-- Conditional GET (F-8): remember ETag / Last-Modified per URL.
CREATE TABLE IF NOT EXISTS http_cache (
  url            TEXT PRIMARY KEY,
  etag           TEXT,
  last_modified  TEXT,
  fetched_at     TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(
  item_id UNINDEXED, title, content_text, tokenize = 'porter unicode61'
);
