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
  PRIMARY KEY (workspace, id)
);

CREATE INDEX IF NOT EXISTS memories_workspace_created ON memories (workspace, created_at);
CREATE INDEX IF NOT EXISTS memories_embedding_hnsw
  ON memories USING hnsw (embedding vector_cosine_ops);
