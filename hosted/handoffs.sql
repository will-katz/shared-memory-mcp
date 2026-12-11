CREATE TABLE IF NOT EXISTS handoff_clients (
  token_hash TEXT PRIMARY KEY, workspace TEXT NOT NULL, agent TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS handoff_jobs (
  workspace TEXT NOT NULL, id TEXT NOT NULL, sender TEXT NOT NULL, recipient TEXT NOT NULL,
  question TEXT NOT NULL, answer TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(workspace,id)
);
CREATE INDEX IF NOT EXISTS handoff_inbox ON handoff_jobs(workspace,recipient,created_at);
