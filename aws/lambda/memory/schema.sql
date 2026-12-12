-- Applied idempotently by Lambda ensureSchema() on cold start.
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS memory_clients (
  token_hash TEXT PRIMARY KEY,
  workspace TEXT NOT NULL,
  can_write BOOLEAN NOT NULL
);

CREATE TABLE IF NOT EXISTS memories (
  workspace TEXT NOT NULL,
  id TEXT NOT NULL,
  source TEXT NOT NULL,
  text TEXT NOT NULL,
  sources_json JSONB,
  embedding vector(1024),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  encrypted BOOLEAN NOT NULL DEFAULT FALSE,
  sync_meta JSONB,
  PRIMARY KEY (workspace, id)
);

CREATE INDEX IF NOT EXISTS memories_workspace_created ON memories (workspace, created_at);
CREATE INDEX IF NOT EXISTS memories_embedding_hnsw
  ON memories USING hnsw (embedding vector_cosine_ops);

CREATE TABLE IF NOT EXISTS sync_workspaces (
  workspace TEXT PRIMARY KEY,
  enabled BOOLEAN NOT NULL DEFAULT FALSE,
  key_fingerprint TEXT,
  key_escrow TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS sync_pairing_codes (
  code_hash TEXT PRIMARY KEY,
  workspace TEXT NOT NULL,
  source_label TEXT NOT NULL DEFAULT 'instinct',
  expires_at TIMESTAMPTZ NOT NULL,
  used_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS sync_sessions (
  session_hash TEXT PRIMARY KEY,
  workspace TEXT NOT NULL,
  connection_id TEXT NOT NULL,
  source_label TEXT NOT NULL,
  csrf_hash TEXT NOT NULL,
  expires_at TIMESTAMPTZ NOT NULL,
  revoked_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS sync_checkpoints (
  workspace TEXT NOT NULL,
  connection_id TEXT NOT NULL,
  cutoff TIMESTAMPTZ,
  last_receipt_id TEXT,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (workspace, connection_id)
);

CREATE TABLE IF NOT EXISTS sync_receipts (
  workspace TEXT NOT NULL,
  batch_id TEXT NOT NULL,
  digest TEXT NOT NULL,
  connection_id TEXT NOT NULL,
  cutoff TIMESTAMPTZ,
  counts_json JSONB NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (workspace, batch_id)
);

CREATE TABLE IF NOT EXISTS sync_rate (
  bucket_key TEXT PRIMARY KEY,
  window_start TIMESTAMPTZ NOT NULL,
  count INT NOT NULL DEFAULT 0,
  bytes BIGINT NOT NULL DEFAULT 0
);
