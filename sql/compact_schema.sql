-- Compact v2 schema: source identity is stored once, review rows keep query fields and locators.
BEGIN;
CREATE TABLE schema_version (
  version text PRIMARY KEY,
  installed_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO schema_version(version) VALUES ('compact-003');

CREATE TABLE source_file_version (
  source_file_id smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  source_name text NOT NULL,
  source_url text,
  local_path text NOT NULL,
  sha256 char(64) NOT NULL UNIQUE CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  size_bytes bigint NOT NULL CHECK(size_bytes>=0),
  downloaded_at timestamptz,
  parser_version text NOT NULL
);

CREATE TABLE etl_run (
  run_id uuid PRIMARY KEY,
  job_name text NOT NULL,
  rule_version text NOT NULL,
  started_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  status text NOT NULL CHECK(status IN ('running','success','failed','interrupted')),
  counters jsonb NOT NULL DEFAULT '{}'
);

CREATE TABLE raw_review (
  source_file_id smallint NOT NULL REFERENCES source_file_version,
  record_no integer NOT NULL CHECK(record_no>0),
  line_start integer NOT NULL CHECK(line_start>0),
  line_end integer NOT NULL CHECK(line_end>=line_start),
  asin char(10),
  reviewer_id text,
  profile_name text,
  helpful_votes integer,
  total_votes integer,
  score numeric(2,1),
  review_time_unix bigint,
  review_time_utc timestamptz,
  summary text,
  review_text text,
  text_encoding text NOT NULL CHECK(text_encoding IN ('utf-8','latin-1-fallback')),
  validation_errors text[] NOT NULL DEFAULT '{}',
  raw_sha256 bytea NOT NULL,
  PRIMARY KEY(source_file_id,record_no),
  CHECK(helpful_votes IS NULL OR helpful_votes>=0),
  CHECK(total_votes IS NULL OR total_votes>=0),
  CHECK(helpful_votes IS NULL OR total_votes IS NULL OR helpful_votes<=total_votes),
  CHECK(score IS NULL OR score BETWEEN 1 AND 5)
);
CREATE INDEX raw_review_asin_idx ON raw_review(asin);
CREATE INDEX raw_review_reviewer_idx ON raw_review(reviewer_id) WHERE reviewer_id IS NOT NULL;
CREATE INDEX raw_review_quarantine_idx ON raw_review(record_no) WHERE cardinality(validation_errors)>0;

CREATE VIEW source_review AS
SELECT 'src:' || f.sha256 || ':' || r.record_no AS source_review_id, r.*
FROM raw_review r JOIN source_file_version f USING(source_file_id);

CREATE TABLE load_checkpoint (
  source_file_id smallint NOT NULL REFERENCES source_file_version,
  parser_version text NOT NULL,
  last_record integer NOT NULL CHECK(last_record>=0),
  run_id uuid NOT NULL REFERENCES etl_run,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(source_file_id,parser_version)
);

CREATE TABLE product_edition (
  product_id char(10) PRIMARY KEY,
  title_raw text,
  classification text NOT NULL DEFAULT 'pending' CHECK(classification IN
    ('movie','non_movie','boxset','series','concert','other','pending')),
  classification_evidence jsonb,
  media_format text,
  languages text[], subtitles text[], region_code text,
  cut_name text, publisher text, product_release_date date,
  product_release_precision text CHECK(product_release_precision IN ('day','month','year','unknown')),
  missing_reason text
);

CREATE TABLE crawl_manifest (
  asin char(10) PRIMARY KEY REFERENCES product_edition(product_id),
  original_url text NOT NULL,
  final_url text,
  status text NOT NULL DEFAULT 'pending' CHECK(status IN
    ('pending','fetching','success','not_found','access_denied','timeout','parse_failed','not_crawled')),
  http_status integer,
  attempts smallint NOT NULL DEFAULT 0 CHECK(attempts>=0),
  fetched_at timestamptz,
  snapshot_path text,
  content_hash char(64),
  crawl_mode text CHECK(crawl_mode IN ('live','authorized_snapshot','third_party')),
  reason text,
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE source_record (
  source_record_id uuid PRIMARY KEY,
  source_type text NOT NULL,
  source_file_id smallint REFERENCES source_file_version,
  locator jsonb NOT NULL,
  raw_hash char(64) NOT NULL,
  acquired_at timestamptz,
  snapshot_path text
);

CREATE TABLE crawl_attempt (
  attempt_id uuid PRIMARY KEY,
  asin char(10) NOT NULL REFERENCES crawl_manifest,
  attempt_no smallint NOT NULL,
  source_record_id uuid REFERENCES source_record,
  original_url text NOT NULL, final_url text,
  status text NOT NULL, http_status integer,
  requested_at timestamptz NOT NULL,
  reason text, redirect_chain jsonb NOT NULL DEFAULT '[]',
  UNIQUE(asin,attempt_no)
);

CREATE TABLE external_work_candidate (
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
CREATE INDEX external_work_candidate_external_idx ON external_work_candidate(external_source,external_id);

CREATE TABLE external_person_candidate (
  external_source text NOT NULL,
  external_id text NOT NULL,
  source_record_id uuid NOT NULL REFERENCES source_record,
  primary_name text NOT NULL,
  birth_year integer, death_year integer,
  professions text[], evidence jsonb NOT NULL,
  PRIMARY KEY(external_source,external_id)
);

CREATE TABLE external_candidate_credit (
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

CREATE TABLE movie (
  movie_id uuid PRIMARY KEY,
  canonical_title text,
  status text NOT NULL CHECK(status IN ('active','merged','needs_review'))
);
CREATE TABLE product_movie (
  product_id char(10) REFERENCES product_edition,
  movie_id uuid REFERENCES movie,
  relation_type text NOT NULL CHECK(relation_type IN ('edition_of','contains')),
  confidence numeric CHECK(confidence BETWEEN 0 AND 1),
  evidence jsonb NOT NULL,
  rule_version text NOT NULL,
  PRIMARY KEY(product_id,movie_id)
);
CREATE TABLE person (
  person_id uuid PRIMARY KEY,
  canonical_name text,
  status text NOT NULL CHECK(status IN ('active','merged','needs_review'))
);
CREATE TABLE person_alias (
  alias_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  person_id uuid NOT NULL REFERENCES person,
  raw_name text NOT NULL,
  normalized_candidate text,
  language_code text,
  source_record_id uuid NOT NULL REFERENCES source_record
);
CREATE TABLE movie_person (
  credit_id uuid PRIMARY KEY,
  movie_id uuid NOT NULL REFERENCES movie,
  person_id uuid NOT NULL REFERENCES person,
  role text NOT NULL CHECK(role IN ('director','starring','cast')),
  raw_credit text NOT NULL,
  billing_order integer,
  source_record_id uuid NOT NULL REFERENCES source_record,
  starring_basis text,
  CHECK(role<>'starring' OR starring_basis IS NOT NULL)
);

CREATE TABLE field_assertion (
  assertion_id uuid PRIMARY KEY,
  entity_type text NOT NULL,
  entity_id text NOT NULL,
  field_name text NOT NULL,
  member_key text NOT NULL DEFAULT '',
  raw_value jsonb NOT NULL,
  normalized_value jsonb NOT NULL,
  source_record_id uuid REFERENCES source_record,
  source_review_record_no integer,
  rule_version text NOT NULL,
  confidence numeric CHECK(confidence BETWEEN 0 AND 1),
  quality_status text NOT NULL
);
CREATE INDEX field_assertion_lookup_idx ON field_assertion(entity_type,entity_id,field_name);
CREATE TABLE assertion_dependency (
  parent_assertion_id uuid REFERENCES field_assertion,
  child_assertion_id uuid REFERENCES field_assertion,
  operation_type text NOT NULL,
  rule_version text NOT NULL,
  PRIMARY KEY(parent_assertion_id,child_assertion_id)
);
CREATE TABLE field_selection (
  selection_id uuid PRIMARY KEY,
  entity_type text NOT NULL,
  entity_id text NOT NULL,
  field_name text NOT NULL,
  final_value jsonb,
  rationale text NOT NULL,
  rule_version text NOT NULL,
  valid_from timestamptz NOT NULL,
  valid_to timestamptz
);
CREATE UNIQUE INDEX field_selection_current_idx
  ON field_selection(entity_type,entity_id,field_name) WHERE valid_to IS NULL;
CREATE TABLE field_selection_member (
  selection_id uuid REFERENCES field_selection,
  assertion_id uuid REFERENCES field_assertion,
  disposition text NOT NULL CHECK(disposition IN ('selected','rejected','pending')),
  reason text NOT NULL,
  PRIMARY KEY(selection_id,assertion_id)
);
CREATE TABLE merge_decision (
  decision_id uuid PRIMARY KEY,
  entity_type text NOT NULL CHECK(entity_type IN ('movie','person')),
  entity_a uuid NOT NULL, entity_b uuid NOT NULL,
  decision text NOT NULL CHECK(decision IN ('merge','no_merge','needs_review')),
  confidence numeric CHECK(confidence BETWEEN 0 AND 1),
  evidence jsonb NOT NULL,
  rule_version text NOT NULL,
  decided_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE evaluation_pair (
  pair_id uuid PRIMARY KEY,
  entity_type text NOT NULL CHECK(entity_type IN ('movie','person')),
  entity_a text NOT NULL, entity_b text NOT NULL,
  label boolean NOT NULL,
  split text NOT NULL CHECK(split IN ('dev','eval')),
  evidence jsonb NOT NULL,
  annotated_by text NOT NULL,
  UNIQUE(entity_type,entity_a,entity_b)
);
COMMIT;
