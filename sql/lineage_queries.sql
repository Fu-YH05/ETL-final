-- Required lineage demonstrations (任务9) and the five business queries (提交要求).
-- Usage: psql -h 127.0.0.1 -p 55432 -U etl -d etl -v movie_id='...' -v field_name='start_year' -f lineage_queries.sql
-- Or run etl/lineage_report.py, which substitutes values and writes data/lineage/lineage_demo.json.

-- 血缘查询 1：movie_id + 字段名 -> 最终值、采用/未采用候选、原始证据与选择理由
SELECT s.field_name, s.final_value, s.rationale, s.rule_version,
       m.disposition, m.reason,
       a.raw_value, a.normalized_value, a.confidence, a.quality_status, a.rule_version AS assertion_rule,
       a.source_record_id, sr.source_type, sr.locator, sr.raw_hash, sr.acquired_at, sr.snapshot_path,
       a.source_review_record_no
FROM field_selection s
JOIN field_selection_member m ON m.selection_id = s.selection_id
JOIN field_assertion a ON a.assertion_id = m.assertion_id
LEFT JOIN source_record sr ON sr.source_record_id = a.source_record_id
WHERE s.entity_type = 'movie' AND s.entity_id = :movie_id AND s.field_name = :field_name
  AND s.valid_to IS NULL
ORDER BY m.disposition, a.assertion_id;

-- 血缘查询 2：ASIN（或原始评论记录号）-> 对应版本、作品及匹配状态
SELECT pe.product_id, pe.title_raw, pe.media_format, pe.product_release_date,
       pe.product_release_precision, pe.classification,
       pm.movie_id, mv.canonical_title, pm.relation_type, pm.confidence, pm.rule_version,
       cm.status AS crawl_status, cm.reason AS crawl_reason,
       c.external_id, c.score, c.decision_status
FROM product_edition pe
LEFT JOIN crawl_manifest cm ON cm.asin = pe.product_id
LEFT JOIN product_movie pm ON pm.product_id = pe.product_id
LEFT JOIN movie mv ON mv.movie_id = pm.movie_id
LEFT JOIN external_work_candidate c ON c.product_id = pe.product_id
   AND c.external_source = 'imdb'
   AND c.score = (SELECT max(c2.score) FROM external_work_candidate c2
                  WHERE c2.product_id = pe.product_id AND c2.external_source = 'imdb')
WHERE pe.product_id = :asin;

-- 血缘查询 3：原始页面或第三方源记录 ID -> 受影响的最终实体与字段
SELECT a.entity_type, a.entity_id, a.field_name, s.field_name AS final_field,
       s.final_value, s.valid_from, s.valid_to,
       a.quality_status, a.rule_version, m.disposition, m.reason
FROM field_assertion a
LEFT JOIN field_selection_member m ON m.assertion_id = a.assertion_id
LEFT JOIN field_selection s ON s.selection_id = m.selection_id AND s.valid_to IS NULL
WHERE a.source_record_id = :source_record_id
ORDER BY a.entity_type, a.entity_id, a.field_name;

-- 血缘查询 4：person_id -> 原始署名、别名归并过程和参与作品
SELECT p.person_id, p.canonical_name, p.status,
       pa.raw_name, pa.normalized_candidate, pa.language_code, sr.source_type, sr.locator,
       md.decision, md.confidence, md.rule_version, md.decided_at,
       mp.movie_id, mv.canonical_title, mp.role, mp.raw_credit, mp.billing_order, mp.starring_basis
FROM person p
LEFT JOIN person_alias pa ON pa.person_id = p.person_id
LEFT JOIN source_record sr ON sr.source_record_id = pa.source_record_id
LEFT JOIN merge_decision md ON md.entity_type = 'person'
   AND (md.entity_a = p.person_id OR md.entity_b = p.person_id)
LEFT JOIN movie_person mp ON mp.person_id = p.person_id
LEFT JOIN movie mv ON mv.movie_id = mp.movie_id
WHERE p.person_id = :person_id
ORDER BY pa.alias_id, md.decided_at, mv.canonical_title;

-- 业务查询 1：某作品的全部商品版本
SELECT mv.movie_id, mv.canonical_title, pe.product_id, pe.title_raw, pe.media_format,
       pe.product_release_date, pe.product_release_precision, pe.publisher,
       pm.relation_type, pm.confidence, cm.status AS crawl_status
FROM movie mv
JOIN product_movie pm ON pm.movie_id = mv.movie_id
JOIN product_edition pe ON pe.product_id = pm.product_id
LEFT JOIN crawl_manifest cm ON cm.asin = pe.product_id
WHERE mv.movie_id = :movie_id
ORDER BY pe.product_id;

-- 业务查询 2：某导演的作品及来源
SELECT DISTINCT mv.movie_id, mv.canonical_title, mp.raw_credit, mp.role,
       sr.source_type, sr.locator
FROM person p
JOIN movie_person mp ON mp.person_id = p.person_id
JOIN movie mv ON mv.movie_id = mp.movie_id
JOIN source_record sr ON sr.source_record_id = mp.source_record_id
WHERE p.person_id = :person_id AND mp.role = 'director'
ORDER BY mv.canonical_title;

-- 业务查询 3：缺失与推断上映信息
-- 口径：start_year 只取权威来源；start_year 缺失时才允许用最早评论时间生成条件上界
-- inferred_release_bound，且评论早于已知发售日时按预订处理、不生成推断。
-- 3a 全库分布（含非 active，避免结果为 0 行）
SELECT mv.status,
       count(*) AS movies,
       count(s.final_value) AS verified_start_year,
       count(fs.final_value) AS inferred_bound
FROM movie mv
LEFT JOIN field_selection s ON s.entity_type = 'movie' AND s.entity_id = mv.movie_id::text
   AND s.field_name = 'start_year' AND s.valid_to IS NULL
LEFT JOIN field_selection fs ON fs.entity_type = 'movie' AND fs.entity_id = mv.movie_id::text
   AND fs.field_name = 'inferred_release_bound' AND fs.valid_to IS NULL
GROUP BY mv.status
ORDER BY movies DESC;

-- 3b 缺少 start_year 的电影：有推断值标 inferred，否则标 missing，不编造年份
SELECT mv.movie_id, mv.canonical_title, mv.status AS movie_status,
       fs.final_value AS inferred_release_bound,
       fe.final_value AS earliest_review_time,
       CASE WHEN fs.final_value IS NOT NULL THEN 'inferred' ELSE 'missing' END AS release_status
FROM movie mv
LEFT JOIN field_selection s ON s.entity_type = 'movie' AND s.entity_id = mv.movie_id::text
   AND s.field_name = 'start_year' AND s.valid_to IS NULL AND s.final_value IS NOT NULL
LEFT JOIN field_selection fs ON fs.entity_type = 'movie' AND fs.entity_id = mv.movie_id::text
   AND fs.field_name = 'inferred_release_bound' AND fs.valid_to IS NULL
LEFT JOIN field_selection fe ON fe.entity_type = 'movie' AND fe.entity_id = mv.movie_id::text
   AND fe.field_name = 'earliest_review_time' AND fe.valid_to IS NULL
WHERE s.selection_id IS NULL
ORDER BY mv.status, mv.canonical_title
LIMIT 20;

-- 3c 推断类断言的实际生成情况：0 行表示当前数据无需推断，不代表规则缺失
SELECT field_name, quality_status, count(*) AS assertions
FROM field_assertion
WHERE quality_status = 'inferred'
GROUP BY 1, 2;

-- 业务查询 4：字段冲突与选择理由
-- 口径：每个最终值都记录候选数、采用/拒绝/待定数量与来源；多来源分歧时走
-- 多数票、平局置空或并集三条分支，单来源时记 single_candidate_value_adopted。
-- 4a 每个字段的候选与裁决概况（不依赖是否真的出现冲突，结果稳定非空）
SELECT s.entity_id, mv.canonical_title, s.field_name, s.final_value, s.rationale,
       count(*) AS candidates,
       count(*) FILTER (WHERE m.disposition = 'selected') AS selected,
       count(*) FILTER (WHERE m.disposition = 'rejected') AS rejected,
       count(*) FILTER (WHERE m.disposition = 'pending')  AS pending,
       string_agg(DISTINCT sr.source_type, ',') AS sources
FROM field_selection s
JOIN field_selection_member m ON m.selection_id = s.selection_id
JOIN field_assertion a ON a.assertion_id = m.assertion_id
LEFT JOIN source_record sr ON sr.source_record_id = a.source_record_id
LEFT JOIN movie mv ON mv.movie_id::text = s.entity_id
WHERE s.valid_to IS NULL
GROUP BY s.entity_id, mv.canonical_title, s.field_name, s.final_value, s.rationale
ORDER BY candidates DESC, s.entity_id, s.field_name
LIMIT 40;

-- 4b 选择理由分布：看清每条最终值的裁决依据
SELECT s.rationale, count(*) AS selections
FROM field_selection s
WHERE s.valid_to IS NULL
GROUP BY s.rationale
ORDER BY selections DESC;

-- 4c 被拒与待定候选的汇总：为 0 说明当前数据同字段只有一个来源，无真实分歧
SELECT count(*) FILTER (WHERE m.disposition = 'rejected') AS rejected_members,
       count(*) FILTER (WHERE m.disposition = 'pending')  AS pending_members
FROM field_selection_member m
JOIN field_selection s ON s.selection_id = m.selection_id
WHERE s.valid_to IS NULL;

-- 业务查询 5：按产品或作品统计评论数量与评分
-- 口径：原始评论全部保留；按产品统计直接用 raw_review；按作品统计为版本并集且不跨作品重复计数，
-- 合集（relation_type='contains'）的评论单独列出，不并入作品统计。
-- 先看关系类型分布：当前数据只有 edition_of 时，合集查询必然为空，这是数据事实而非漏实现。
SELECT relation_type, count(*) AS links, count(DISTINCT movie_id) AS movies
FROM product_movie GROUP BY relation_type ORDER BY links DESC;
SELECT r.asin, count(*) AS review_count,
       round(avg(r.score), 2) AS avg_score,
       min(r.review_time_utc) AS earliest_review, max(r.review_time_utc) AS latest_review
FROM raw_review r GROUP BY r.asin ORDER BY r.asin;

SELECT mv.movie_id, mv.canonical_title, count(*) AS review_count,
       round(avg(r.score), 2) AS avg_score
FROM movie mv
JOIN product_movie pm ON pm.movie_id = mv.movie_id AND pm.relation_type = 'edition_of'
JOIN raw_review r ON r.asin = pm.product_id
GROUP BY mv.movie_id, mv.canonical_title
ORDER BY mv.movie_id;
