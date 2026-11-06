BEGIN;
CREATE TABLE IF NOT EXISTS external_work_candidate (
  product_id char(10) NOT NULL REFERENCES product_edition,
  external_source text NOT NULL,
  external_id text NOT NULL,
  source_record_id uuid NOT NULL REFERENCES source_record,
  work_type text, primary_title text, original_title text,
  start_year integer, genres text[],
  score numeric NOT NULL CHECK(score BETWEEN 0 AND 1),
  decision_status text NOT NULL CHECK(decision_status IN ('candidate','auto_link','needs_review','rejected')),
  evidence jsonb NOT NULL,
  rule_version text NOT NULL,
  PRIMARY KEY(product_id,external_source,external_id)
);
CREATE INDEX IF NOT EXISTS external_work_candidate_external_idx ON external_work_candidate(external_source,external_id);
CREATE TABLE IF NOT EXISTS external_person_candidate (
  external_source text NOT NULL,
  external_id text NOT NULL,
  source_record_id uuid NOT NULL REFERENCES source_record,
  primary_name text NOT NULL,
  birth_year integer, death_year integer,
  professions text[], evidence jsonb NOT NULL,
  PRIMARY KEY(external_source,external_id)
);
CREATE TABLE IF NOT EXISTS external_candidate_credit (
  product_id char(10) NOT NULL,
  external_source text NOT NULL,
  external_work_id text NOT NULL,
  external_person_id text NOT NULL,
  category text NOT NULL,
  billing_order integer,
  source_record_id uuid NOT NULL REFERENCES source_record,
  evidence jsonb NOT NULL,
  PRIMARY KEY(product_id,external_source,external_work_id,external_person_id,category),
  FOREIGN KEY(product_id,external_source,external_work_id)
    REFERENCES external_work_candidate(product_id,external_source,external_id),
  FOREIGN KEY(external_source,external_person_id)
    REFERENCES external_person_candidate(external_source,external_id)
);
INSERT INTO schema_version(version) VALUES ('compact-003') ON CONFLICT DO NOTHING;
COMMIT;
