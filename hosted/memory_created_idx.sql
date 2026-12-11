-- Speeds age-based eviction / recent corpus scans.
CREATE INDEX IF NOT EXISTS memories_workspace_created
  ON memories(workspace, created_at);
