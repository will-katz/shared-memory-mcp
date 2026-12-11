-- Multi-source provenance for semantic merges (nullable for legacy rows).
ALTER TABLE memories ADD COLUMN sources_json TEXT;
