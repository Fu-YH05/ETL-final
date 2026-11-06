BEGIN;
CREATE TABLE IF NOT EXISTS merge_mapping (
  mapping_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  entity_type text NOT NULL CHECK(entity_type IN ('movie','person')),
  from_entity uuid NOT NULL,
  to_entity uuid NOT NULL,
  decision_id uuid REFERENCES merge_decision,
  kind text NOT NULL CHECK(kind IN ('promotion','cross_product','undo')),
  rule_version text NOT NULL,
  active boolean NOT NULL DEFAULT true,
  recorded_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS merge_mapping_from_idx ON merge_mapping(from_entity);
CREATE INDEX IF NOT EXISTS merge_mapping_to_idx ON merge_mapping(to_entity) WHERE active;
INSERT INTO schema_version(version) VALUES ('compact-004') ON CONFLICT DO NOTHING;
COMMIT;
