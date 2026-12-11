CREATE TABLE IF NOT EXISTS grok_runs (
  workspace TEXT NOT NULL,
  id TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('running','complete','failed')),
  started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (workspace,id)
);
CREATE INDEX IF NOT EXISTS grok_runs_started_at ON grok_runs(started_at);
