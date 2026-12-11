CREATE TABLE IF NOT EXISTS memory_clients (
  token_hash TEXT PRIMARY KEY,
  workspace TEXT NOT NULL,
  can_write INTEGER NOT NULL CHECK(can_write IN (0,1))
);
CREATE TABLE IF NOT EXISTS memories (
  workspace TEXT NOT NULL,
  id TEXT NOT NULL,
  source TEXT NOT NULL,
  text TEXT NOT NULL,
  sources_json TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(workspace,id)
);

CREATE TABLE IF NOT EXISTS memory_embeddings (
  workspace TEXT NOT NULL,
  id TEXT NOT NULL,
  vector TEXT NOT NULL,
  PRIMARY KEY(workspace,id)
);
