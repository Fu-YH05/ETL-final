-- Synthetic analysis fixture for an empty compact-006 test database.
INSERT INTO source_file_version(source_name, local_path, sha256, size_bytes, parser_version)
VALUES ('warehouse-fixture', 'fixture', repeat('1', 64), 0, 'fixture');
INSERT INTO source_record(source_record_id, source_type, locator, raw_hash)
VALUES ('00000000-0000-0000-0000-000000000099', 'reference_product_page',
        '{"original_url":"https://www.amazon.com/dp/FILM000002?ref=fixture"}', repeat('0',64));
INSERT INTO source_record(source_record_id, source_type, locator, raw_hash)
VALUES ('00000000-0000-0000-0000-000000000097', 'amazon_product_page_archive',
        '{"observed_amazon_url":"http://www.amazon.com/exec/obidos/ASIN/FILM000001"}', repeat('0',64));

INSERT INTO movie(movie_id, canonical_title, status) VALUES
 ('00000000-0000-0000-0000-000000000001', 'Harry Potter and the Sorcerer''s Stone', 'active'),
 ('00000000-0000-0000-0000-000000000002', 'Harry Potter and the Chamber of Secrets', 'active'),
 ('00000000-0000-0000-0000-000000000003', 'Other Film', 'active');
INSERT INTO product_edition(product_id, title_raw, classification, product_release_date, product_release_precision) VALUES
 ('FILM000001', 'Harry Potter 1 DVD', 'movie', '2002-05-28', 'day'),
 ('FILM000002', 'Harry Potter 1 Blu-Ray', 'movie', '2002-05-01', 'month'),
 ('FILM000003', 'Harry Potter 2 DVD', 'movie', '2003-01-01', 'year'),
 ('FILM000004', 'Other Film', 'movie', NULL, NULL),
 ('SHOW000001', 'Example TV Series', 'series', NULL, NULL),
 ('MAYB000001', 'Harry Potter Candidate', 'pending', NULL, NULL),
 ('PACK000001', 'Harry Potter Collection', 'boxset', NULL, NULL);
INSERT INTO product_movie(product_id, movie_id, relation_type, evidence, rule_version)
SELECT edition, ('00000000-0000-0000-0000-00000000000' || work)::uuid, relation, '{}', 'fixture'
FROM (VALUES ('FILM000001','1','edition_of'), ('FILM000002','1','edition_of'), ('FILM000003','2','edition_of'),
             ('FILM000004','3','edition_of'), ('PACK000001','1','contains'), ('PACK000001','2','contains')) t(edition,work,relation);
INSERT INTO crawl_manifest(asin, original_url, final_url, status, crawl_mode) VALUES
 ('FILM000001','https://www.amazon.com/dp/FILM000001', 'https://www.amazon.com/dp/FILM000001/', 'success', 'live'),
 ('FILM000002','https://www.amazon.com/dp/FILM000002', NULL, 'access_denied', 'live');
INSERT INTO field_assertion(assertion_id, entity_type, entity_id, field_name, raw_value, normalized_value,
                            source_record_id, rule_version, quality_status)
VALUES ('00000000-0000-0000-0000-000000000098','product','FILM000002','title','"DVD"','"DVD"',
        '00000000-0000-0000-0000-000000000099','fixture','observed'),
       ('00000000-0000-0000-0000-000000000096','product','FILM000001','amazon_product_page',
        '"http://www.amazon.com/exec/obidos/ASIN/FILM000001"','"http://www.amazon.com/exec/obidos/ASIN/FILM000001"',
        '00000000-0000-0000-0000-000000000097','fixture','observed');
UPDATE product_edition SET classification_evidence='{"reviewed_source_url":"https://example.com/fixture"}'
WHERE product_id='FILM000001';
INSERT INTO field_selection(selection_id, entity_type, entity_id, field_name, final_value, rationale, rule_version, valid_from)
SELECT md5(movie_id::text || field)::uuid, 'movie', movie_id::text, field, value::jsonb, 'fixture', 'fixture', now()
FROM movie JOIN (VALUES ('1','start_year','2001'), ('2','start_year','2002'), ('1','genres','["Adventure","Family"]'),
                        ('2','genres','["Adventure"]'), ('3','genres','["Drama"]')) t(work,field,value)
ON right(movie_id::text,1)=work;
INSERT INTO person(person_id, canonical_name, status)
SELECT ('00000000-0000-0000-0000-00000000001' || id)::uuid, name, 'active'
FROM (VALUES ('1','Alex'),('2','Blair'),('3','Casey'),('4','Dana'),('5','Alex')) t(id,name);
INSERT INTO movie_person(credit_id, movie_id, person_id, role, raw_credit, source_record_id, starring_basis)
SELECT md5(work || person || role || occurrence)::uuid, m.movie_id, p.person_id, role, p.canonical_name,
       '00000000-0000-0000-0000-000000000099', CASE WHEN role='starring' THEN 'fixture' END
FROM (VALUES ('1','1','cast','1'), ('1','1','cast','2'), ('1','1','starring','1'), ('1','2','cast','1'),
             ('1','3','cast','1'), ('1','4','director','1'), ('2','1','cast','1'), ('2','2','cast','1'),
             ('2','4','director','1'), ('3','5','cast','1')) t(work,person,role,occurrence)
JOIN movie m ON right(m.movie_id::text,1)=work JOIN person p ON right(p.person_id::text,1)=person;

INSERT INTO raw_review(source_file_id, record_no, line_start, line_end, asin, reviewer_id, score,
                       review_time_unix, summary, review_text, text_encoding, raw_sha256, validation_errors)
SELECT 1, n, n, n, product, 'U', score, 1030000000, 'Fixture', E'Line one\nLine two', 'utf-8', decode(repeat('ab',32),'hex'),
       CASE WHEN n=7 THEN ARRAY['invalid_score'] ELSE ARRAY[]::text[] END
FROM (VALUES (1,'FILM000001',5.0), (2,'FILM000001',5.0), (3,'FILM000002',4.0), (4,'FILM000003',3.0),
             (5,'SHOW000001',5.0), (6,'PACK000001',5.0),(7,'FILM000002',NULL),(8,NULL,4.0)) t(n,product,score);
INSERT INTO review_mapping(logical_review_id,source_file_id,record_no,is_primary,reason,rule_version)
SELECT md5(CASE WHEN record_no=2 THEN '1' ELSE record_no::text END)::uuid, source_file_id, record_no, record_no<>2,
       'fixture','fixture' FROM raw_review;

INSERT INTO field_selection(selection_id, entity_type, entity_id, field_name, final_value, rationale, rule_version, valid_from)
VALUES ('00000000-0000-0000-0000-000000000088','movie','00000000-0000-0000-0000-000000000001',
        'release_date_us_wide','"2001-11-16"','fixture','fixture',now());
CREATE TABLE review_body_sentiment (
    source_file_id smallint, record_no integer, model text, compound integer, label text,
    PRIMARY KEY(source_file_id,record_no)
);
INSERT INTO review_body_sentiment VALUES (1,1,'vaderSentiment-3.3.2',9000,'positive'),
                                         (1,3,'vaderSentiment-3.3.2',-6000,'negative');
