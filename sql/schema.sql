-- PostgreSQL 16. Initial schema v1; no destructive reset statements.
BEGIN;
CREATE TABLE schema_version (version text PRIMARY KEY, installed_at timestamptz NOT NULL DEFAULT now());
INSERT INTO schema_version(version) VALUES ('001');

CREATE TABLE source_file_version (
  sha256 text PRIMARY KEY CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  source_url text, local_path text NOT NULL, size_bytes bigint NOT NULL CHECK(size_bytes >= 0),
  downloaded_at timestamptz, observed_at timestamptz NOT NULL, parser_version text NOT NULL
);
CREATE TABLE etl_run (
  run_id uuid PRIMARY KEY, job_name text NOT NULL, rule_version text NOT NULL,
  started_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz,
  status text NOT NULL CHECK(status IN ('running','success','failed','interrupted')),
  parameters jsonb NOT NULL DEFAULT '{}', counters jsonb NOT NULL DEFAULT '{}'
);
CREATE TABLE source_record (
  source_record_id text PRIMARY KEY, source_type text NOT NULL,
  file_sha256 text REFERENCES source_file_version(sha256),
  locator jsonb NOT NULL, raw_sha256 text NOT NULL CHECK(raw_sha256 ~ '^[0-9a-f]{64}$'),
  snapshot_path text, acquired_at timestamptz, run_id uuid REFERENCES etl_run
);
CREATE TABLE raw_review (
  source_review_id text PRIMARY KEY REFERENCES source_record,
  file_sha256 text NOT NULL REFERENCES source_file_version(sha256), record_no bigint NOT NULL CHECK(record_no>0),
  line_start bigint NOT NULL, line_end bigint NOT NULL CHECK(line_end>=line_start),
  raw_bytes bytea NOT NULL, fields jsonb NOT NULL, normalized jsonb NOT NULL,
  parse_status text NOT NULL CHECK(parse_status IN ('valid','quarantined')),
  errors jsonb NOT NULL, UNIQUE(file_sha256,record_no)
);
CREATE INDEX raw_review_asin_idx ON raw_review ((normalized->>'asin'));
CREATE TABLE quarantine_record (
  source_review_id text PRIMARY KEY REFERENCES raw_review,
  reasons jsonb NOT NULL, resolution text, resolved_at timestamptz
);
CREATE TABLE batch_checkpoint (
  file_sha256 text REFERENCES source_file_version(sha256), parser_version text NOT NULL,
  batch_no bigint NOT NULL, last_record bigint NOT NULL, batch_hash text NOT NULL,
  run_id uuid NOT NULL REFERENCES etl_run, committed_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(file_sha256,parser_version,batch_no)
);
CREATE TABLE quality_issue (
  issue_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  run_id uuid REFERENCES etl_run, source_record_id text REFERENCES source_record,
  entity_type text, entity_id text, rule_id text NOT NULL,
  severity text NOT NULL CHECK(severity IN ('info','warning','error')), details jsonb NOT NULL
);

CREATE TABLE product_edition (
  product_id text PRIMARY KEY CHECK(product_id ~ '^[A-Z0-9]{10}$'), original_title text,
  classification text NOT NULL DEFAULT 'pending' CHECK(classification IN
    ('movie','non_movie','boxset','series','concert','other','pending')),
  classification_evidence jsonb, media_format text, region_code text,
  cut_name text, publisher text, product_release_date date
);
CREATE TABLE edition_language (
  product_id text REFERENCES product_edition, language_code text,
  kind text CHECK(kind IN ('audio','subtitle')), PRIMARY KEY(product_id,language_code,kind)
);
CREATE TABLE crawl_manifest (
  asin text PRIMARY KEY REFERENCES product_edition(product_id), original_url text NOT NULL,
  status text NOT NULL DEFAULT 'pending' CHECK(status IN
    ('pending','fetching','success','not_found','access_denied','timeout','parse_failed','not_crawled')),
  reason text, updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE crawl_attempt (
  attempt_id uuid PRIMARY KEY, asin text NOT NULL REFERENCES crawl_manifest,
  attempt_no integer NOT NULL CHECK(attempt_no>0), final_url text, http_status integer,
  fetched_at timestamptz NOT NULL, mode text NOT NULL CHECK(mode IN ('live','offline_snapshot','third_party')),
  status text NOT NULL, reason text, redirect_chain jsonb NOT NULL DEFAULT '[]',
  source_record_id text REFERENCES source_record, UNIQUE(asin,attempt_no)
);
CREATE TABLE movie (
  movie_id uuid PRIMARY KEY, canonical_title text,
  status text NOT NULL DEFAULT 'needs_review' CHECK(status IN ('active','merged','needs_review'))
);
CREATE TABLE movie_alias (
  alias_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  movie_id uuid NOT NULL REFERENCES movie, title text NOT NULL, language_code text,
  kind text NOT NULL, source_record_id text NOT NULL REFERENCES source_record
);
CREATE TABLE movie_release (
  release_id uuid PRIMARY KEY, movie_id uuid NOT NULL REFERENCES movie,
  date_value date, year_value integer CHECK(year_value BETWEEN 1 AND 9999),
  precision text NOT NULL CHECK(precision IN ('day','month','year','unknown')),
  region text, release_type text NOT NULL,
  status text NOT NULL CHECK(status IN ('verified','inferred','missing','conflict')),
  inferred_release_bound timestamptz, earliest_review_time timestamptz,
  CHECK ((precision='year' AND date_value IS NULL AND year_value IS NOT NULL)
    OR (precision IN ('day','month') AND date_value IS NOT NULL AND year_value IS NOT NULL
        AND extract(year FROM date_value)=year_value)
    OR (precision='unknown' AND date_value IS NULL AND year_value IS NULL)),
  CHECK(status <> 'inferred' OR (date_value IS NULL AND year_value IS NULL))
);
CREATE TABLE genre (genre_id text PRIMARY KEY, label text UNIQUE NOT NULL);
CREATE TABLE movie_genre (movie_id uuid REFERENCES movie, genre_id text REFERENCES genre,
  PRIMARY KEY(movie_id,genre_id));
CREATE TABLE product_movie (
  product_id text REFERENCES product_edition, movie_id uuid REFERENCES movie,
  relation_type text NOT NULL CHECK(relation_type IN ('edition_of','contains')),
  evidence jsonb NOT NULL, rule_version text NOT NULL,
  PRIMARY KEY(product_id,movie_id)
);
CREATE TABLE person (person_id uuid PRIMARY KEY, canonical_name text,
  status text NOT NULL CHECK(status IN ('active','merged','needs_review')));
CREATE TABLE person_alias (
  alias_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  person_id uuid NOT NULL REFERENCES person, raw_name text NOT NULL, language_code text,
  source_record_id text NOT NULL REFERENCES source_record
);
CREATE TABLE external_identity (
  identity_id uuid PRIMARY KEY, namespace text NOT NULL, external_id text NOT NULL,
  movie_id uuid REFERENCES movie, person_id uuid REFERENCES person,
  source_record_id text NOT NULL REFERENCES source_record,
  CHECK ((movie_id IS NULL) <> (person_id IS NULL)), UNIQUE(namespace,external_id)
);
CREATE TABLE movie_person (
  credit_id uuid PRIMARY KEY, movie_id uuid NOT NULL REFERENCES movie,
  person_id uuid NOT NULL REFERENCES person, role text NOT NULL CHECK(role IN ('director','starring','cast')),
  raw_credit text NOT NULL, billing_order integer CHECK(billing_order>0),
  character_name text, source_record_id text NOT NULL REFERENCES source_record,
  starring_basis text, CHECK(role<>'starring' OR starring_basis IS NOT NULL)
);
CREATE TABLE reviewer (reviewer_id text PRIMARY KEY);
CREATE TABLE reviewer_name_observation (
  source_review_id text PRIMARY KEY REFERENCES raw_review,
  reviewer_id text NOT NULL REFERENCES reviewer, profile_name text
);
CREATE TABLE review (
  review_id uuid PRIMARY KEY, dedup_key text UNIQUE NOT NULL,
  product_id text NOT NULL REFERENCES product_edition,
  reviewer_id text REFERENCES reviewer, score numeric NOT NULL CHECK(score BETWEEN 1 AND 5),
  review_time_unix bigint NOT NULL, review_time_utc timestamptz NOT NULL,
  helpful_votes bigint NOT NULL CHECK(helpful_votes>=0), total_votes bigint NOT NULL CHECK(total_votes>=helpful_votes),
  summary text NOT NULL, review_text text NOT NULL,
  CHECK(extract(epoch FROM review_time_utc)=review_time_unix)
);
CREATE TABLE review_mapping (
  source_review_id text PRIMARY KEY REFERENCES raw_review,
  review_id uuid NOT NULL REFERENCES review, rule_version text NOT NULL, evidence jsonb NOT NULL
);
CREATE INDEX review_product_idx ON review(product_id);
CREATE INDEX product_movie_movie_idx ON product_movie(movie_id);
CREATE INDEX movie_person_person_idx ON movie_person(person_id);

CREATE TABLE merge_decision (
  decision_id uuid PRIMARY KEY, entity_type text NOT NULL CHECK(entity_type IN ('movie','person')),
  entity_a uuid NOT NULL, entity_b uuid NOT NULL,
  decision text NOT NULL CHECK(decision IN ('merge','no_merge','needs_review')),
  evidence jsonb NOT NULL, confidence numeric CHECK(confidence BETWEEN 0 AND 1),
  rule_version text NOT NULL, run_id uuid NOT NULL REFERENCES etl_run,
  decided_at timestamptz NOT NULL DEFAULT now(), CHECK(entity_a<>entity_b)
);
CREATE TABLE entity_mapping_history (
  mapping_id uuid PRIMARY KEY, entity_type text NOT NULL, old_id uuid NOT NULL,
  canonical_id uuid NOT NULL, decision_id uuid NOT NULL REFERENCES merge_decision,
  valid_from timestamptz NOT NULL, valid_to timestamptz,
  CHECK(valid_to IS NULL OR valid_to>valid_from)
);
CREATE TABLE field_assertion (
  assertion_id uuid PRIMARY KEY, entity_type text NOT NULL, entity_id text NOT NULL,
  field_name text NOT NULL, member_key text NOT NULL DEFAULT '',
  raw_value jsonb NOT NULL, normalized_value jsonb NOT NULL,
  source_record_id text REFERENCES source_record, field_locator jsonb NOT NULL,
  rule_version text NOT NULL, run_id uuid NOT NULL REFERENCES etl_run,
  confidence numeric CHECK(confidence BETWEEN 0 AND 1), quality_status text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX assertion_field_idx ON field_assertion(entity_type,entity_id,field_name);
CREATE INDEX assertion_source_idx ON field_assertion(source_record_id);
CREATE TABLE assertion_dependency (
  parent_assertion_id uuid REFERENCES field_assertion, child_assertion_id uuid REFERENCES field_assertion,
  operation_type text NOT NULL, rule_version text NOT NULL, run_id uuid NOT NULL REFERENCES etl_run,
  applied_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(parent_assertion_id,child_assertion_id), CHECK(parent_assertion_id<>child_assertion_id)
);
CREATE TABLE field_selection (
  selection_id uuid PRIMARY KEY, entity_type text NOT NULL, entity_id text NOT NULL,
  field_name text NOT NULL, final_value jsonb NOT NULL, rationale text NOT NULL,
  rule_version text NOT NULL, run_id uuid NOT NULL REFERENCES etl_run,
  valid_from timestamptz NOT NULL, valid_to timestamptz,
  CHECK(valid_to IS NULL OR valid_to>valid_from)
);
CREATE UNIQUE INDEX selection_current_idx ON field_selection(entity_type,entity_id,field_name) WHERE valid_to IS NULL;
CREATE TABLE field_selection_member (
  selection_id uuid REFERENCES field_selection, assertion_id uuid REFERENCES field_assertion,
  disposition text NOT NULL CHECK(disposition IN ('selected','rejected','pending')),
  reason text NOT NULL, PRIMARY KEY(selection_id,assertion_id)
);
CREATE TABLE evaluation_pair (
  pair_id uuid PRIMARY KEY, entity_type text NOT NULL CHECK(entity_type IN ('movie','person')),
  entity_a text NOT NULL, entity_b text NOT NULL, label boolean NOT NULL,
  split text NOT NULL CHECK(split IN ('dev','eval')), evidence jsonb NOT NULL,
  annotated_by text NOT NULL, UNIQUE(entity_type,entity_a,entity_b), CHECK(entity_a<entity_b)
);
COMMIT;
