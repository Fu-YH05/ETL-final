# ER 图（compact 模式，由真实数据库目录生成）

```mermaid
erDiagram
  ASSERTION_DEPENDENCY {
    uuid child_assertion_id PK
    text operation_type
    uuid parent_assertion_id PK
    text rule_version
  }

  CRAWL_ATTEMPT {
    char asin
    uuid attempt_id PK
    smallint attempt_no
    text final_url
    integer http_status
    text original_url
    text reason
    jsonb redirect_chain
    timestamptz requested_at
    uuid source_record_id
    text status
  }

  CRAWL_MANIFEST {
    char asin PK
    smallint attempts
    char content_hash
    text crawl_mode
    timestamptz fetched_at
    text final_url
    integer http_status
    text original_url
    text reason
    text snapshot_path
    text status
    timestamptz updated_at
  }

  ETL_RUN {
    jsonb counters
    timestamptz finished_at
    text job_name
    text rule_version
    uuid run_id PK
    timestamptz started_at
    text status
  }

  EVALUATION_PAIR {
    text annotated_by
    text entity_a
    text entity_b
    text entity_type
    jsonb evidence
    boolean label
    uuid pair_id PK
    text split
  }

  EXTERNAL_CANDIDATE_CREDIT {
    integer billing_order
    text category PK
    jsonb evidence
    text external_person_id PK
    text external_source PK
    text external_work_id PK
    char product_id PK
    uuid source_record_id
  }

  EXTERNAL_PERSON_CANDIDATE {
    integer birth_year
    integer death_year
    jsonb evidence
    text external_id PK
    text external_source PK
    text primary_name
    ARRAY professions
    uuid source_record_id
  }

  EXTERNAL_WORK_CANDIDATE {
    text decision_status
    jsonb evidence
    text external_id PK
    text external_source PK
    ARRAY genres
    text original_title
    text primary_title
    char product_id PK
    text rule_version
    numeric score
    uuid source_record_id
    integer start_year
    text work_type
  }

  FIELD_ASSERTION {
    uuid assertion_id PK
    numeric confidence
    text entity_id
    text entity_type
    text field_name
    text member_key
    jsonb normalized_value
    text quality_status
    jsonb raw_value
    text rule_version
    uuid source_record_id
    integer source_review_record_no
  }

  FIELD_SELECTION {
    text entity_id
    text entity_type
    text field_name
    jsonb final_value
    text rationale
    text rule_version
    uuid selection_id PK
    timestamptz valid_from
    timestamptz valid_to
  }

  FIELD_SELECTION_MEMBER {
    uuid assertion_id PK
    text disposition
    text reason
    uuid selection_id PK
  }

  LOAD_CHECKPOINT {
    integer last_record
    text parser_version PK
    uuid run_id
    smallint source_file_id PK
    timestamptz updated_at
  }

  MERGE_DECISION {
    numeric confidence
    timestamptz decided_at
    text decision
    uuid decision_id PK
    uuid entity_a
    uuid entity_b
    text entity_type
    jsonb evidence
    text rule_version
  }

  MERGE_MAPPING {
    boolean active
    uuid decision_id
    text entity_type
    uuid from_entity
    text kind
    bigint mapping_id PK
    timestamptz recorded_at
    text rule_version
    uuid to_entity
  }

  MOVIE {
    text canonical_title
    uuid movie_id PK
    text status
  }

  MOVIE_PERSON {
    integer billing_order
    uuid credit_id PK
    uuid movie_id
    uuid person_id
    text raw_credit
    text role
    uuid source_record_id
    text starring_basis
  }

  PERSON {
    text canonical_name
    uuid person_id PK
    text status
  }

  PERSON_ALIAS {
    bigint alias_id PK
    text language_code
    text normalized_candidate
    uuid person_id
    text raw_name
    uuid source_record_id
  }

  PRODUCT_EDITION {
    text classification
    jsonb classification_evidence
    text cut_name
    ARRAY languages
    text media_format
    text missing_reason
    char product_id PK
    date product_release_date
    text product_release_precision
    text publisher
    text region_code
    ARRAY subtitles
    text title_raw
  }

  PRODUCT_MOVIE {
    numeric confidence
    jsonb evidence
    uuid movie_id PK
    char product_id PK
    text relation_type
    text rule_version
  }

  RAW_REVIEW {
    char asin
    integer helpful_votes
    integer line_end
    integer line_start
    text profile_name
    bytea raw_sha256
    integer record_no PK
    text review_text
    bigint review_time_unix
    timestamptz review_time_utc
    text reviewer_id
    numeric(2,1) score
    smallint source_file_id PK
    text summary
    text text_encoding
    text text_norm_hash
    integer total_votes
    ARRAY validation_errors
  }

  REVIEW_MAPPING {
    numeric(3,2) confidence
    timestamptz created_at
    boolean is_primary
    uuid logical_review_id
    bigint mapping_id PK
    text reason
    integer record_no
    text rule_version
    smallint source_file_id
  }

  SCHEMA_VERSION {
    timestamptz installed_at
    text version PK
  }

  SOURCE_FILE_VERSION {
    timestamptz downloaded_at
    text local_path
    text parser_version
    char sha256
    bigint size_bytes
    smallint source_file_id PK
    text source_name
    text source_url
  }

  SOURCE_RECORD {
    timestamptz acquired_at
    jsonb locator
    char raw_hash
    text snapshot_path
    smallint source_file_id
    uuid source_record_id PK
    text source_type
  }

  ASSERTION_DEPENDENCY }o--|| FIELD_ASSERTION : "child_assertion_id → assertion_id"
  ASSERTION_DEPENDENCY }o--|| FIELD_ASSERTION : "parent_assertion_id → assertion_id"
  CRAWL_ATTEMPT }o--|| CRAWL_MANIFEST : "asin → asin"
  CRAWL_ATTEMPT }o--|| SOURCE_RECORD : "source_record_id → source_record_id"
  CRAWL_MANIFEST }o--|| PRODUCT_EDITION : "asin → product_id"
  EXTERNAL_CANDIDATE_CREDIT }o--|| EXTERNAL_PERSON_CANDIDATE : "external_person_id → external_id"
  EXTERNAL_CANDIDATE_CREDIT }o--|| EXTERNAL_PERSON_CANDIDATE : "external_person_id → external_source"
  EXTERNAL_CANDIDATE_CREDIT }o--|| EXTERNAL_PERSON_CANDIDATE : "external_source → external_id"
  EXTERNAL_CANDIDATE_CREDIT }o--|| EXTERNAL_PERSON_CANDIDATE : "external_source → external_source"
  EXTERNAL_CANDIDATE_CREDIT }o--|| EXTERNAL_WORK_CANDIDATE : "external_source → external_id"
  EXTERNAL_CANDIDATE_CREDIT }o--|| EXTERNAL_WORK_CANDIDATE : "external_source → external_source"
  EXTERNAL_CANDIDATE_CREDIT }o--|| EXTERNAL_WORK_CANDIDATE : "external_source → product_id"
  EXTERNAL_CANDIDATE_CREDIT }o--|| EXTERNAL_WORK_CANDIDATE : "external_work_id → external_id"
  EXTERNAL_CANDIDATE_CREDIT }o--|| EXTERNAL_WORK_CANDIDATE : "external_work_id → external_source"
  EXTERNAL_CANDIDATE_CREDIT }o--|| EXTERNAL_WORK_CANDIDATE : "external_work_id → product_id"
  EXTERNAL_CANDIDATE_CREDIT }o--|| EXTERNAL_WORK_CANDIDATE : "product_id → external_id"
  EXTERNAL_CANDIDATE_CREDIT }o--|| EXTERNAL_WORK_CANDIDATE : "product_id → external_source"
  EXTERNAL_CANDIDATE_CREDIT }o--|| EXTERNAL_WORK_CANDIDATE : "product_id → product_id"
  EXTERNAL_CANDIDATE_CREDIT }o--|| SOURCE_RECORD : "source_record_id → source_record_id"
  EXTERNAL_PERSON_CANDIDATE }o--|| SOURCE_RECORD : "source_record_id → source_record_id"
  EXTERNAL_WORK_CANDIDATE }o--|| PRODUCT_EDITION : "product_id → product_id"
  EXTERNAL_WORK_CANDIDATE }o--|| SOURCE_RECORD : "source_record_id → source_record_id"
  FIELD_ASSERTION }o--|| SOURCE_RECORD : "source_record_id → source_record_id"
  FIELD_SELECTION_MEMBER }o--|| FIELD_ASSERTION : "assertion_id → assertion_id"
  FIELD_SELECTION_MEMBER }o--|| FIELD_SELECTION : "selection_id → selection_id"
  LOAD_CHECKPOINT }o--|| ETL_RUN : "run_id → run_id"
  LOAD_CHECKPOINT }o--|| SOURCE_FILE_VERSION : "source_file_id → source_file_id"
  MERGE_MAPPING }o--|| MERGE_DECISION : "decision_id → decision_id"
  MOVIE_PERSON }o--|| MOVIE : "movie_id → movie_id"
  MOVIE_PERSON }o--|| PERSON : "person_id → person_id"
  MOVIE_PERSON }o--|| SOURCE_RECORD : "source_record_id → source_record_id"
  PERSON_ALIAS }o--|| PERSON : "person_id → person_id"
  PERSON_ALIAS }o--|| SOURCE_RECORD : "source_record_id → source_record_id"
  PRODUCT_MOVIE }o--|| MOVIE : "movie_id → movie_id"
  PRODUCT_MOVIE }o--|| PRODUCT_EDITION : "product_id → product_id"
  RAW_REVIEW }o--|| SOURCE_FILE_VERSION : "source_file_id → source_file_id"
  REVIEW_MAPPING }o--|| RAW_REVIEW : "record_no → record_no"
  REVIEW_MAPPING }o--|| RAW_REVIEW : "record_no → source_file_id"
  REVIEW_MAPPING }o--|| RAW_REVIEW : "source_file_id → record_no"
  REVIEW_MAPPING }o--|| RAW_REVIEW : "source_file_id → source_file_id"
  SOURCE_RECORD }o--|| SOURCE_FILE_VERSION : "source_file_id → source_file_id"
```