-- Counts are measured, never rewritten to equal official statistics.
SELECT count(*) AS read_records,
       count(*) FILTER (WHERE parse_status='valid') AS valid_records,
       count(*) FILTER (WHERE parse_status='quarantined') AS quarantined_records,
       count(DISTINCT normalized->>'asin') FILTER
         (WHERE normalized->>'asin' ~ '^[A-Z0-9]{10}$') AS products,
       count(DISTINCT nullif(fields->>'review/userId','')) AS nonempty_users
FROM raw_review;

SELECT status,count(*) FROM crawl_manifest GROUP BY status ORDER BY status;
SELECT count(*) AS products_without_manifest
FROM product_edition p LEFT JOIN crawl_manifest c ON p.product_id=c.asin WHERE c.asin IS NULL;

-- Every raw review has a source record, enforced by FK; quarantine correspondence:
SELECT count(*) AS quarantine_mismatches
FROM raw_review r LEFT JOIN quarantine_record q USING(source_review_id)
WHERE (r.parse_status='quarantined') <> (q.source_review_id IS NOT NULL);

-- Baseline checks for the later integration stage (must each return zero).
SELECT count(*) AS assertions_without_evidence
FROM field_assertion a WHERE source_record_id IS NULL AND NOT EXISTS
  (SELECT 1 FROM assertion_dependency d WHERE d.child_assertion_id=a.assertion_id);
SELECT count(*) AS selections_without_selected_assertions
FROM field_selection s WHERE NOT EXISTS
  (SELECT 1 FROM field_selection_member m WHERE m.selection_id=s.selection_id AND disposition='selected');
