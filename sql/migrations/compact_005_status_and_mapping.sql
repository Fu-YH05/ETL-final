BEGIN;
-- Retired: a confirmed external work entity whose Amazon editions were all unlinked
-- (e.g. after undoing an under-evidenced merge). Kept for history, excluded from
-- 'active' semantics.
ALTER TABLE movie DROP CONSTRAINT IF EXISTS movie_status_check;
ALTER TABLE movie ADD CONSTRAINT movie_status_check
  CHECK(status IN ('active','merged','needs_review','retired'));
-- At most one active current mapping per source entity; earlier events stay as history.
CREATE UNIQUE INDEX IF NOT EXISTS merge_mapping_one_active_idx
  ON merge_mapping(from_entity) WHERE active;
INSERT INTO schema_version(version) VALUES ('compact-005') ON CONFLICT DO NOTHING;
COMMIT;
