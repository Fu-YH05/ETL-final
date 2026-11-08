"""Execute the four required lineage demonstrations on real entities."""
import json
from datetime import datetime, timezone
from pathlib import Path

from .local_db import dsn

ROOT = Path(__file__).resolve().parents[1]

QUERY1 = '''SELECT s.field_name, s.final_value, s.rationale, s.rule_version,
       m.disposition, m.reason, a.raw_value, a.normalized_value, a.confidence,
       a.quality_status, a.rule_version AS assertion_rule, a.source_record_id,
       sr.source_type, sr.locator, sr.raw_hash, sr.acquired_at, sr.snapshot_path,
       a.source_review_record_no
FROM field_selection s
JOIN field_selection_member m ON m.selection_id = s.selection_id
JOIN field_assertion a ON a.assertion_id = m.assertion_id
LEFT JOIN source_record sr ON sr.source_record_id = a.source_record_id
WHERE s.entity_type='movie' AND s.entity_id=%s AND s.field_name=%s AND s.valid_to IS NULL
ORDER BY m.disposition, a.assertion_id'''

QUERY2 = '''SELECT pe.product_id, pe.title_raw, pe.media_format, pe.product_release_date,
       pe.product_release_precision, pe.classification, pm.movie_id, mv.canonical_title,
       pm.relation_type, pm.confidence, pm.rule_version, cm.status AS crawl_status,
       cm.reason AS crawl_reason, c.external_id, c.score, c.decision_status
FROM product_edition pe
LEFT JOIN crawl_manifest cm ON cm.asin = pe.product_id
LEFT JOIN product_movie pm ON pm.product_id = pe.product_id
LEFT JOIN movie mv ON mv.movie_id = pm.movie_id
LEFT JOIN external_work_candidate c ON c.product_id = pe.product_id AND c.external_source='imdb'
   AND c.score = (SELECT max(c2.score) FROM external_work_candidate c2
                  WHERE c2.product_id = pe.product_id AND c2.external_source='imdb')
WHERE pe.product_id=%s'''

QUERY3 = '''SELECT a.entity_type, a.entity_id, a.field_name, s.field_name AS final_field,
       s.final_value, s.valid_from, s.valid_to, a.quality_status, a.rule_version,
       m.disposition, m.reason
FROM field_assertion a
LEFT JOIN field_selection_member m ON m.assertion_id = a.assertion_id
LEFT JOIN field_selection s ON s.selection_id = m.selection_id AND s.valid_to IS NULL
WHERE a.source_record_id=%s
ORDER BY a.entity_type, a.entity_id, a.field_name'''

QUERY4 = '''SELECT p.person_id, p.canonical_name, p.status, pa.raw_name, pa.normalized_candidate,
       pa.language_code, sr.source_type, sr.locator, md.decision, md.confidence,
       md.rule_version, md.decided_at, mp.movie_id, mv.canonical_title, mp.role,
       mp.raw_credit, mp.billing_order, mp.starring_basis
FROM person p
LEFT JOIN person_alias pa ON pa.person_id = p.person_id
LEFT JOIN source_record sr ON sr.source_record_id = pa.source_record_id
LEFT JOIN merge_decision md ON md.entity_type='person'
   AND (md.entity_a = p.person_id OR md.entity_b = p.person_id)
LEFT JOIN movie_person mp ON mp.person_id = p.person_id
LEFT JOIN movie mv ON mv.movie_id = mp.movie_id
WHERE p.person_id=%s
ORDER BY pa.alias_id, md.decided_at, mv.canonical_title'''


def rows(conn, query, params):
    from psycopg.rows import dict_row
    return [dict(row) for row in conn.execute(query, params)]


def run(database='etl'):
    import psycopg
    from psycopg.rows import dict_row
    with psycopg.connect(dsn(database), autocommit=True, row_factory=dict_row) as conn:
        movie = conn.execute('''SELECT s.entity_id,s.field_name FROM field_selection s
            WHERE s.entity_type='movie' AND s.valid_to IS NULL AND s.final_value IS NOT NULL
            ORDER BY s.entity_id LIMIT 1''').fetchone()
        asin = conn.execute('''SELECT pe.product_id FROM product_edition pe
            WHERE pe.title_raw IS NOT NULL ORDER BY pe.product_id LIMIT 1''').fetchone()
        source = conn.execute("SELECT source_record_id FROM source_record "
                              "WHERE source_type='reference_product_page' ORDER BY source_record_id LIMIT 1").fetchone()
        person = conn.execute('''SELECT mp.person_id FROM movie_person mp ORDER BY mp.person_id LIMIT 1''').fetchone()
        demo = dict(generated_at=datetime.now(timezone.utc).isoformat(), examples={})
        if movie:
            demo['examples']['query1_movie_field'] = dict(
                movie_id=movie['entity_id'], field_name=movie['field_name'],
                rows=rows(conn, QUERY1, (movie['entity_id'], movie['field_name'])))
        if asin:
            demo['examples']['query2_asin'] = dict(asin=asin['product_id'],
                                                   rows=rows(conn, QUERY2, (asin['product_id'],)))
        if source:
            demo['examples']['query3_source_record'] = dict(
                source_record_id=str(source['source_record_id']),
                rows=rows(conn, QUERY3, (source['source_record_id'],)))
        if person:
            demo['examples']['query4_person'] = dict(person_id=str(person['person_id']),
                                                     rows=rows(conn, QUERY4, (person['person_id'],)))
    output = ROOT/'data/lineage/lineage_demo.json'
    output.parent.mkdir(parents=True, exist_ok=True)
    from .report_io import write_report
    write_report(output, json.dumps(demo, ensure_ascii=False, indent=2, default=str))
    print(json.dumps({key: len(value['rows']) for key, value in demo['examples'].items()}, ensure_ascii=False))


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', default='etl')
    args = parser.parse_args()
    run(args.database)
