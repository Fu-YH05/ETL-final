-- Separate repeatable, additive migration for raw external staging.
BEGIN;
CREATE TABLE IF NOT EXISTS external_title (
  tconst text PRIMARY KEY, title_type text NOT NULL, primary_title text NOT NULL,
  original_title text NOT NULL, start_year integer, runtime_minutes integer,
  genres text[], directors text[],
  source_record_id text NOT NULL REFERENCES source_record,
  crew_source_record_id text REFERENCES source_record
);
CREATE INDEX IF NOT EXISTS external_title_match_idx ON external_title(start_year,lower(original_title));
CREATE TABLE IF NOT EXISTS external_person (
  nconst text PRIMARY KEY, primary_name text NOT NULL, birth_year integer, death_year integer,
  professions text[], known_for_titles text[], source_record_id text NOT NULL REFERENCES source_record
);
CREATE TABLE IF NOT EXISTS external_credit (
  tconst text REFERENCES external_title, ordering integer, nconst text NOT NULL,
  category text NOT NULL, job text, characters jsonb,
  source_record_id text NOT NULL REFERENCES source_record,
  PRIMARY KEY(tconst,ordering)
);
CREATE TABLE IF NOT EXISTS external_title_alias (
  tconst text REFERENCES external_title, ordering integer, title text NOT NULL,
  region text, language text, types text[], attributes text[], is_original boolean,
  source_record_id text NOT NULL REFERENCES source_record,
  PRIMARY KEY(tconst,ordering)
);
CREATE TABLE IF NOT EXISTS external_checkpoint (
  file_sha256 text REFERENCES source_file_version, importer_version text,
  last_line bigint NOT NULL, run_id uuid NOT NULL REFERENCES etl_run,
  PRIMARY KEY(file_sha256,importer_version)
);
INSERT INTO schema_version(version) VALUES ('002-external') ON CONFLICT DO NOTHING;
COMMIT;
