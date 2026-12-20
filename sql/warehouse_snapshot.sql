-- Run inside a newly created snapshot schema. The compact ETL tables remain in public.
CREATE TABLE movie AS
SELECT m.movie_id::text AS movie_id, coalesce(m.canonical_title, '') AS title,
       lower(coalesce(m.canonical_title, '') COLLATE "C") AS title_key,
       (y.final_value #>> '{}')::integer AS release_year,
       extract(year FROM d.release_date)::integer AS us_release_year,
       extract(month FROM d.release_date)::integer AS us_release_month,
       extract(quarter FROM d.release_date)::integer AS us_release_quarter,
       extract(isodow FROM d.release_date)::integer AS us_release_weekday
FROM public.movie m
LEFT JOIN public.field_selection y ON y.entity_type = 'movie' AND y.entity_id = m.movie_id::text
  AND y.field_name = 'start_year' AND y.valid_to IS NULL
LEFT JOIN LATERAL (
    SELECT (r.final_value #>> '{}')::date AS release_date FROM public.field_selection r
    WHERE r.entity_type='movie' AND r.entity_id=m.movie_id::text AND r.field_name='release_date_us_wide'
      AND r.valid_to IS NULL
) d ON true
WHERE m.status = 'active' AND EXISTS (
    SELECT 1 FROM public.product_movie pm JOIN public.product_edition p USING(product_id)
    WHERE pm.movie_id = m.movie_id AND pm.relation_type = 'edition_of' AND p.classification = 'movie'
);
ALTER TABLE movie ADD PRIMARY KEY (movie_id);

CREATE TABLE edition AS
SELECT p.product_id::text AS product_id, m.movie_id, p.title_raw AS title,
       lower(coalesce(p.title_raw, '') COLLATE "C") AS title_key, p.classification,
       p.classification_evidence->>'reviewed_source_url' AS evidence_url,
       p.media_format, p.product_release_date::text AS publication_date,
       p.product_release_precision AS publication_precision,
       CASE WHEN p.product_release_precision IN ('day','month','year')
            THEN extract(year FROM p.product_release_date)::integer END AS publication_year,
       CASE WHEN p.product_release_precision IN ('day','month')
            THEN extract(month FROM p.product_release_date)::integer END AS publication_month,
       CASE WHEN p.product_release_precision IN ('day','month')
            THEN extract(quarter FROM p.product_release_date)::integer END AS publication_quarter,
       CASE WHEN p.product_release_precision = 'day'
            THEN extract(isodow FROM p.product_release_date)::integer END AS publication_weekday,
       coalesce(c.status, 'not_crawled') AS crawl_status
FROM public.product_edition p
LEFT JOIN (public.product_movie pm JOIN movie m ON pm.movie_id::text = m.movie_id
           AND pm.relation_type = 'edition_of') ON pm.product_id = p.product_id AND p.classification = 'movie'
LEFT JOIN public.crawl_manifest c ON c.asin = p.product_id;
-- Reject competing active film links for the same movie ASIN.
ALTER TABLE edition ADD PRIMARY KEY (product_id), ADD FOREIGN KEY (movie_id) REFERENCES movie;
CREATE INDEX edition_movie_idx ON edition(movie_id) WHERE movie_id IS NOT NULL;

CREATE TABLE page AS
SELECT DISTINCT p.product_id::text AS product_id, rtrim(split_part(split_part(p.url, '?', 1), '#', 1), '/') AS page_url
FROM (
    SELECT asin AS product_id, coalesce(nullif(final_url, ''), original_url) AS url
    FROM public.crawl_manifest WHERE status = 'success' AND crawl_mode IN ('live','authorized_snapshot')
) p JOIN edition e ON e.product_id = p.product_id::text
WHERE p.url LIKE 'https://www.amazon.com/%' OR p.url LIKE 'http://www.amazon.com/%';
INSERT INTO page
SELECT DISTINCT a.entity_id, rtrim(split_part(split_part(s.locator->>'original_url', '?', 1), '#', 1), '/')
FROM public.source_record s JOIN public.field_assertion a USING(source_record_id)
JOIN edition e ON e.product_id = a.entity_id
WHERE a.entity_type = 'product' AND s.source_type = 'reference_product_page'
  AND s.locator->>'original_url' LIKE 'https://www.amazon.com/%'
EXCEPT SELECT product_id, page_url FROM page;
INSERT INTO page
SELECT DISTINCT a.entity_id, 'https://www.amazon.com/dp/' || e.product_id
FROM public.source_record s JOIN public.field_assertion a USING(source_record_id)
JOIN edition e ON e.product_id=a.entity_id
WHERE a.entity_type='product' AND s.source_type='amazon_product_page_archive'
  AND s.locator->>'observed_amazon_url' IS NOT NULL
EXCEPT SELECT product_id, page_url FROM page;
ALTER TABLE page ADD PRIMARY KEY (product_id, page_url), ADD FOREIGN KEY (product_id) REFERENCES edition;

CREATE TABLE credit AS
SELECT DISTINCT m.movie_id, p.person_id::text AS person_id, p.canonical_name AS person_name, mp.role
FROM public.movie_person mp JOIN movie m ON m.movie_id = mp.movie_id::text
JOIN public.person p USING(person_id)
WHERE p.status IN ('active','needs_review') AND p.canonical_name IS NOT NULL;
ALTER TABLE credit ADD PRIMARY KEY (movie_id, person_id, role), ADD FOREIGN KEY (movie_id) REFERENCES movie;
CREATE INDEX credit_name_idx ON credit(person_name, role, movie_id);

CREATE TABLE genre AS
SELECT DISTINCT m.movie_id, g.value AS genre
FROM movie m JOIN public.field_selection s ON s.entity_type = 'movie' AND s.entity_id = m.movie_id
  AND s.field_name = 'genres' AND s.valid_to IS NULL
CROSS JOIN LATERAL jsonb_array_elements_text(
  CASE WHEN jsonb_typeof(s.final_value) = 'array' THEN s.final_value ELSE '[]'::jsonb END) g
WHERE g.value IS NOT NULL AND g.value <> '';
ALTER TABLE genre ADD PRIMARY KEY (movie_id, genre), ADD FOREIGN KEY (movie_id) REFERENCES movie;
CREATE INDEX genre_name_idx ON genre(genre, movie_id);

DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM edition e JOIN public.raw_review r ON r.asin = e.product_id::char(10)
               LEFT JOIN public.review_mapping rm USING(source_file_id, record_no)
               WHERE e.movie_id IS NOT NULL AND cardinality(r.validation_errors) = 0
                 AND rm.logical_review_id IS NULL) THEN
        RAISE EXCEPTION 'Valid movie reviews lack mappings. Run etl.dedupe_reviews and the quality gate.';
    END IF;
END $$;

CREATE TABLE review AS
SELECT rm.logical_review_id::text AS review_id, e.movie_id, e.product_id,
       r.source_file_id::integer, r.record_no, r.reviewer_id, r.profile_name, r.helpful_votes,
       r.total_votes, (r.score * 10)::integer AS score_tenths,
       r.review_time_unix, r.summary, r.review_text, s.label AS body_sentiment
FROM edition e JOIN public.raw_review r ON r.asin = e.product_id::char(10)
JOIN public.review_mapping rm USING(source_file_id, record_no)
LEFT JOIN pg_temp.warehouse_body_sentiment s USING(source_file_id, record_no)
WHERE e.movie_id IS NOT NULL AND rm.is_primary AND cardinality(r.validation_errors) = 0;
ALTER TABLE review ADD PRIMARY KEY (review_id), ADD FOREIGN KEY (movie_id) REFERENCES movie,
    ADD FOREIGN KEY (product_id) REFERENCES edition;
CREATE INDEX review_movie_idx ON review(movie_id);

CREATE TABLE movie_stats AS
SELECT m.movie_id, count(r.review_id) AS review_count, count(r.score_tenths) AS scored_count,
       coalesce(sum(r.score_tenths), 0) AS score_sum,
       sum(CASE WHEN r.score_tenths >= 40 THEN 1 ELSE 0 END) AS positive_count,
       count(r.body_sentiment) AS body_scored_count,
       sum(CASE WHEN r.body_sentiment='positive' THEN 1 ELSE 0 END) AS body_positive_count
FROM movie m LEFT JOIN review r USING(movie_id) GROUP BY m.movie_id;
ALTER TABLE movie_stats ADD PRIMARY KEY (movie_id), ADD FOREIGN KEY (movie_id) REFERENCES movie;

CREATE TABLE classification AS
WITH raw_counts AS (SELECT asin, count(*) AS raw_review_count FROM public.raw_review GROUP BY asin)
SELECT coalesce(e.classification, 'unassigned') AS classification,
       count(e.product_id) AS product_count, coalesce(sum(r.raw_review_count), 0)::bigint AS raw_review_count
FROM edition e FULL JOIN raw_counts r ON r.asin = e.product_id::char(10)
GROUP BY coalesce(e.classification, 'unassigned');
ALTER TABLE classification ADD PRIMARY KEY (classification);

ANALYZE movie;
ANALYZE edition;
ANALYZE page;
ANALYZE credit;
ANALYZE genre;
ANALYZE review;
ANALYZE movie_stats;
ANALYZE classification;
