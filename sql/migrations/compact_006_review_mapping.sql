BEGIN;

-- 任务 8：原始评论 -> 逻辑评论的映射（逻辑去重）。
-- 1) raw_review 增加持久化规范化文本哈希（幂等重跑去重的基础）；
-- 2) review_mapping 记录每条 raw_review 所属的 logical_review_id：
--    is_primary 标记代表记录，逻辑评论文本以主记录原文为准（保留原始、逻辑去重）。
ALTER TABLE raw_review ADD COLUMN IF NOT EXISTS text_norm_hash text;
COMMENT ON COLUMN raw_review.text_norm_hash IS 'md5(lower(btrim(review_text)))：逻辑去重的分组键之一';

-- 一次性回填（新库为空表时开销为零；生产库一次性计算 791 万行）。
UPDATE raw_review SET text_norm_hash = md5(lower(btrim(review_text)))
  WHERE text_norm_hash IS NULL;

CREATE INDEX IF NOT EXISTS raw_review_dedup_idx
  ON raw_review(asin, reviewer_id, text_norm_hash) WHERE asin IS NOT NULL;

CREATE TABLE review_mapping (
  mapping_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  logical_review_id uuid NOT NULL,
  source_file_id smallint NOT NULL,
  record_no integer NOT NULL,
  is_primary boolean NOT NULL,
  reason text NOT NULL,
  rule_version text NOT NULL,
  confidence numeric(3,2),
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT review_mapping_raw_fk FOREIGN KEY (source_file_id, record_no)
    REFERENCES raw_review(source_file_id, record_no),
  CONSTRAINT review_mapping_raw_unique UNIQUE (source_file_id, record_no)
);
CREATE INDEX review_mapping_logical_idx ON review_mapping(logical_review_id);
COMMENT ON TABLE review_mapping IS '原始评论到逻辑评论的映射（任务 8 逻辑去重）';
COMMENT ON COLUMN review_mapping.is_primary IS '该逻辑评论的代表原始记录';
COMMENT ON COLUMN review_mapping.reason IS 'unique / exact_duplicate（同商品同用户同规范化文本）';

INSERT INTO schema_version(version, installed_at) VALUES ('compact-006', now());

COMMIT;
