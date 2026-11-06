"""Read-only quality gate: invariant checks against the live database.

No writes, no module re-runs, no report files.  Used by the Airflow DAG as its
final quality task and by tests.verify_merge_select (which re-runs the chain
itself and then calls checks() here).
"""
import json

from .local_db import dsn

def checks(conn):
    """Return list[(name, ok, detail)] of the invariant checks.  conn may be any
    connection (read-only use); this function never writes."""
    results = []

    def check(name, condition, detail=''):
        results.append((name, bool(condition), detail))
    # Mapping consistency: active mappings must reflect current entity status.
    stale = conn.execute('''SELECT count(*) FROM merge_mapping mm WHERE mm.active
        AND ((mm.kind='promotion' AND (mm.from_entity IN (SELECT movie_id FROM movie WHERE status<>'merged')
             OR mm.from_entity IN (SELECT person_id FROM person WHERE status<>'merged')))
          OR (mm.kind='cross_product' AND mm.from_entity IN (SELECT movie_id FROM movie WHERE status<>'merged')))''').fetchone()[0]
    check('mapping_consistency', stale == 0, f'stale active mappings: {stale}')
    # At most one active mapping per source entity (DB-level partial unique index).
    multi = conn.execute('''SELECT count(*) FROM (SELECT from_entity FROM merge_mapping
        WHERE active GROUP BY from_entity HAVING count(*)>1) x''').fetchone()[0]
    check('one_active_mapping_per_source_entity', multi == 0, f'multi-active: {multi}')
    # Every merged entity must have exactly one active current mapping.
    missing_movie = conn.execute('''SELECT count(*) FROM movie m WHERE m.status='merged'
        AND (SELECT count(*) FROM merge_mapping mm WHERE mm.from_entity=m.movie_id AND mm.active) <> 1''').fetchone()[0]
    check('every_merged_movie_has_exactly_one_active_mapping', missing_movie == 0,
          f'missing: {missing_movie}')
    missing_person = conn.execute('''SELECT count(*) FROM person p WHERE p.status='merged'
        AND (SELECT count(*) FROM merge_mapping mm WHERE mm.from_entity=p.person_id AND mm.active) <> 1''').fetchone()[0]
    check('every_merged_person_has_exactly_one_active_mapping', missing_person == 0,
          f'missing: {missing_person}')
    # Active movies must have product links (retired covers unlinked canonicals).
    orphan = conn.execute('''SELECT count(*) FROM movie m WHERE m.status='active'
        AND NOT EXISTS (SELECT 1 FROM product_movie pm WHERE pm.movie_id=m.movie_id)''').fetchone()[0]
    check('active_movies_have_product_links', orphan == 0, f'orphan active movies: {orphan}')
    # Lineage: no duplicated assertion groups (same entity/field/value/source).
    dup = conn.execute('''SELECT count(*) FROM (SELECT entity_type,entity_id,field_name,
        normalized_value,source_record_id FROM field_assertion
        GROUP BY 1,2,3,4,5 HAVING count(*)>1) d''').fetchone()[0]
    check('no_duplicate_assertion_groups', dup == 0, f'duplicate groups: {dup}')
    # Semantic separation: no movie start_year assertion from product pages.
    violation = conn.execute('''SELECT count(*) FROM field_assertion a JOIN source_record s
        USING(source_record_id) WHERE a.entity_type='movie' AND a.field_name='start_year'
        AND s.source_type='reference_product_page' ''').fetchone()[0]
    check('semantic_separation_start_year', violation == 0)
    # Every title-bearing product has exactly one work entity link.
    links = conn.execute('''SELECT count(*) FROM product_edition pe WHERE pe.title_raw IS NOT NULL
        AND (SELECT count(*) FROM product_movie pm WHERE pm.product_id=pe.product_id) <> 1''').fetchone()[0]
    check('one_work_link_per_titled_product', links == 0, f'products with !=1 link: {links}')
    # Previous-rule selections, if any, are all closed but queryable.
    v1_total = conn.execute("SELECT count(*) FROM field_selection WHERE rule_version='field-select-v1'").fetchone()[0]
    v1_open = conn.execute("SELECT count(*) FROM field_selection WHERE rule_version='field-select-v1' "
                           'AND valid_to IS NULL').fetchone()[0]
    check('previous_rule_selections_closed_and_queryable', v1_open == 0,
          f'open v1 selections: {v1_open} of {v1_total}')
    # Review dedup (compact-006): every raw review maps to exactly one logical
    # review, and every logical review has exactly one primary record.
    unmapped = conn.execute('''SELECT count(*) FROM raw_review r
        WHERE NOT EXISTS (SELECT 1 FROM review_mapping rm
        WHERE rm.source_file_id=r.source_file_id AND rm.record_no=r.record_no)''').fetchone()[0]
    check('review_mapping_complete', unmapped == 0, f'unmapped raw reviews: {unmapped}')
    bad_primary = conn.execute('''SELECT count(*) FROM (SELECT logical_review_id FROM review_mapping
        GROUP BY logical_review_id HAVING count(*) FILTER (WHERE is_primary) <> 1) x''').fetchone()[0]
    check('review_mapping_single_primary', bad_primary == 0, f'groups with !=1 primary: {bad_primary}')
    # Product classification: every product (titled or not) carries recorded evidence.
    unclassified = conn.execute('''SELECT count(*) FROM product_edition
        WHERE classification_evidence IS NULL''').fetchone()[0]
    check('all_products_have_classification_evidence', unclassified == 0,
          f'without evidence: {unclassified}')
    # 作业口径：载体词（DVD/VHS/Blu-ray/video）不能单独支撑 movie 分类。
    carrier_only = conn.execute('''SELECT count(*) FROM product_edition
        WHERE classification='movie'
          AND classification_evidence->>'basis'='title_heuristics_no_external_confirmation' ''').fetchone()[0]
    check('no_movie_classification_from_carrier_words_only', carrier_only == 0,
          f'carrier-word movies: {carrier_only}')
    # Rule versions: every recorded classification/mapping carries the current rule.
    stale_classification = conn.execute('''SELECT count(*) FROM product_edition
        WHERE classification_evidence IS NOT NULL
          AND classification_evidence->>'rule' IS DISTINCT FROM 'classify-v2' ''').fetchone()[0]
    check('all_classification_evidence_is_classify_v2', stale_classification == 0,
          f'stale classification rules: {stale_classification}')
    stale_mapping = conn.execute('''SELECT count(*) FROM review_mapping
        WHERE rule_version <> 'review-dedup-v2' ''').fetchone()[0]
    check('all_review_mappings_are_review_dedup_v2', stale_mapping == 0,
          f'stale mapping rules: {stale_mapping}')
    # Dedup groups must agree on time and score (review-dedup-v2 key).
    inconsistent = conn.execute('''SELECT count(*) FROM (
        SELECT rm.logical_review_id, count(DISTINCT (r.review_time_unix, r.score)) AS variants
        FROM review_mapping rm JOIN raw_review r
          ON r.source_file_id=rm.source_file_id AND r.record_no=rm.record_no
        WHERE rm.reason='exact_duplicate'
        GROUP BY rm.logical_review_id HAVING count(DISTINCT (r.review_time_unix, r.score)) > 1) x''').fetchone()[0]
    check('dedup_groups_consistent_time_score', inconsistent == 0,
          f'inconsistent groups: {inconsistent}')
    # Duplicate groups must carry the full v2 key (asin/reviewer/time/score/hash non-null).
    keyless = conn.execute('''SELECT count(*) FROM review_mapping rm JOIN raw_review r
        ON r.source_file_id=rm.source_file_id AND r.record_no=rm.record_no
        WHERE rm.reason='exact_duplicate' AND (r.asin IS NULL OR r.reviewer_id IS NULL
          OR r.reviewer_id='' OR r.review_time_unix IS NULL OR r.score IS NULL
          OR r.text_norm_hash IS NULL)''').fetchone()[0]
    check('dedup_groups_have_complete_identity_key', keyless == 0,
          f'duplicates with incomplete key: {keyless}')
    return results


def run(database='etl'):
    import psycopg
    with psycopg.connect(dsn(database), autocommit=True) as conn:
        results = checks(conn)
    failed = [c for c in results if not c[1]]
    for name, ok, detail in results:
        print(('PASS' if ok else 'FAIL'), name, detail)
    print(f'{len(results) - len(failed)}/{len(results)} checks passed')
    return 1 if failed else 0


if __name__ == '__main__':
    import argparse
    import sys
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', default='etl')
    args = parser.parse_args()
    sys.exit(run(args.database))
