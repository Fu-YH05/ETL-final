r"""DB-level acceptance checks for the v2 merge and selection pipeline.

Run manually against the live etl database (same pattern as the other verify_* scripts):

    $env:PYTHONPATH='F:\ETL\.deps'
    python -m tests.verify_merge_select

The modules are idempotent, so running them here re-proves repeatability; the checks
then assert the invariants the v2 rules are supposed to guarantee.
"""
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from etl.local_db import dsn

ROOT = Path(__file__).resolve().parents[1]
CHECKS = []
BASELINE = ROOT / 'tests' / 'production_baseline.json'


def check(name, condition, detail=''):
    CHECKS.append((name, bool(condition), detail))


def result_state_fingerprint(conn):
    rows = conn.execute('''SELECT pe.product_id, pe.title_raw, pm.movie_id::text, pm.confidence
        FROM product_edition pe JOIN product_movie pm ON pm.product_id=pe.product_id
        WHERE pe.title_raw IS NOT NULL ORDER BY 1,3''').fetchall()
    return hashlib.sha256(
        json.dumps(sorted([(str(a), t, m, float(c)) for a, t, m, c in rows]),
                   sort_keys=True).encode()).hexdigest()


def baseline_counts(conn):
    letters = conn.execute('''SELECT count(*),count(DISTINCT to_entity) FROM merge_mapping
        WHERE entity_type='movie' AND kind='cross_product' AND active''').fetchone()
    return {
        'active_movie_promotions': conn.execute('''SELECT count(*) FROM merge_mapping
            WHERE entity_type='movie' AND kind='promotion' AND active''').fetchone()[0],
        'active_cross_product_rows': letters[0],
        'distinct_cross_product_targets': letters[1],
        'undo_events': conn.execute("SELECT count(*) FROM merge_mapping WHERE kind='undo'").fetchone()[0],
        'retired_movies': conn.execute("SELECT count(*) FROM movie WHERE status='retired'").fetchone()[0],
    }


def snapshot(conn):
    return {
        'movies': conn.execute('SELECT count(*) FROM movie').fetchone()[0],
        'persons': conn.execute('SELECT count(*) FROM person').fetchone()[0],
        'decisions': conn.execute('SELECT count(*) FROM merge_decision').fetchone()[0],
        'selections': conn.execute('SELECT count(*) FROM field_selection WHERE valid_to IS NULL').fetchone()[0],
        'members': conn.execute('SELECT count(*) FROM field_selection_member').fetchone()[0],
        'mappings': conn.execute('SELECT count(*) FROM merge_mapping').fetchone()[0],
    }


def run_module(name):
    result = subprocess.run([sys.executable, '-m', f'etl.{name}'], cwd=ROOT,
                            capture_output=True, text=True, timeout=600)
    if result.returncode != 0:
        raise RuntimeError(f'{name} failed: {result.stderr[-500:]}')
    return result.stdout


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--record', action='store_true',
                        help='re-record the dataset baseline (exact mapping counts)')
    args = parser.parse_args()
    import psycopg
    first = {}
    with psycopg.connect(dsn(), autocommit=True) as conn:
        first = snapshot(conn)
    for module in ('merge_movies', 'merge_people', 'select_fields', 'lineage_report'):
        run_module(module)
    with psycopg.connect(dsn(), autocommit=True) as conn:
        after_first = snapshot(conn)
        check('idempotent_rerun_movie_counts', after_first['movies'] == first['movies'],
              f"{first['movies']} -> {after_first['movies']}")
        check('idempotent_rerun_person_counts', after_first['persons'] == first['persons'])
        check('idempotent_rerun_decision_counts', after_first['decisions'] == first['decisions'])
        check('idempotent_rerun_selection_counts', after_first['selections'] == first['selections'])
        check('idempotent_rerun_member_counts', after_first['members'] == first['members'])
        for module in ('merge_movies', 'merge_people', 'select_fields', 'lineage_report'):
            run_module(module)
        second = snapshot(conn)
        check('repeat_run_stable', second == first, f'{first} vs {second}')
        # v2 movie rules: ambiguous multi-candidate pairs must not be auto-merged.
        ambiguous = conn.execute('''SELECT count(*) FROM merge_decision
            WHERE entity_type='movie' AND rule_version='movie-merge-v2' AND decision='merge'
            AND (jsonb_array_length(evidence->'shared_imdb_tconsts')>1
              OR jsonb_array_length(evidence->'unique_top_tconsts'->0)>1
              OR jsonb_array_length(evidence->'unique_top_tconsts'->1)>1)''').fetchone()[0]
        check('no_ambiguous_auto_merges', ambiguous == 0, f'ambiguous merges: {ambiguous}')
        demoted = conn.execute('''SELECT count(*) FROM merge_mapping
            WHERE kind='undo' AND entity_type='movie' ''').fetchone()[0]
        check('demoted_merges_have_undo_rows', demoted == 4, f'undo event rows: {demoted}')
        # Products with a confirmed link must not keep a tentative link (dual-link check).
        dual = conn.execute('''SELECT count(*) FROM product_movie pm JOIN product_movie pm2
            ON pm.product_id=pm2.product_id AND pm.movie_id<>pm2.movie_id
            WHERE pm.confidence<pm2.confidence''').fetchone()[0]
        check('no_dual_work_links_per_product', dual == 0, f'dual links: {dual}')
        # Same-name raw credits on different products must not share a tentative entity:
        # an occurrence entity carries exactly one (asin, source) pair across all its decisions.
        folded = conn.execute('''SELECT count(*) FROM (
            SELECT p.person_id FROM person p JOIN merge_decision md ON md.entity_a=p.person_id
            WHERE md.rule_version='person-merge-v2' AND md.entity_type='person'
              AND md.evidence->>'asin' IS NOT NULL
            GROUP BY p.person_id HAVING count(DISTINCT md.evidence->>'asin')>1) x''').fetchone()[0]
        same_side = conn.execute('''SELECT count(*) FROM merge_decision md
            WHERE md.rule_version='person-merge-v2' AND md.decision='needs_review'
            AND md.evidence->>'normalized_name' IS NOT NULL AND md.entity_a=md.entity_b''').fetchone()[0]
        check('same_name_raw_entities_not_pre_folded', folded == 0 and same_side == 0,
              f'cross-asin entities: {folded}, self-pairs: {same_side}')
        # Read-only quality-gate invariants, shared with the Airflow DAG.
        from etl.quality_gate import checks as gate_checks
        for name, ok, detail in gate_checks(conn):
            check(name, ok, detail)
        # Dataset baseline: exact counts keyed by a result-state fingerprint (the merge
        # output as observed), so that new data fails loudly (re-record with --record)
        # instead of silently breaking invariants.  A strictly-upstream fingerprint is
        # computed by the Airflow pre-check task instead.
        fingerprint = result_state_fingerprint(conn)
        actual = baseline_counts(conn)
        if args.record:
            BASELINE.write_text(json.dumps(dict(result_state_sha256=fingerprint,
                recorded_at=datetime.now(timezone.utc).isoformat(), counts=actual),
                ensure_ascii=False, indent=2), encoding='utf-8')
            print(f'recorded production baseline for result state {fingerprint[:12]}…')
        else:
            if not BASELINE.exists():
                check('baseline_file_present', False, 'tests/production_baseline.json missing; run with --record')
            else:
                base = json.loads(BASELINE.read_text(encoding='utf-8'))
                matched = base['result_state_sha256'] == fingerprint
                check('baseline_matches_result_state', matched,
                      f'baseline fingerprint matched: {fingerprint[:12]}…' if matched else
                      f"result state changed (baseline {base['result_state_sha256'][:12]}… vs now "
                      f'{fingerprint[:12]}…); re-record with --record')
                if matched:
                    for name, expected in base['counts'].items():
                        check(f'baseline_{name}', actual.get(name) == expected,
                              f'expected {expected}, got {actual.get(name)}')
    # Fixed conflict acceptance cases run through the real selection path, rolled back.
    from uuid import NAMESPACE_URL, uuid5
    from psycopg.types.json import Jsonb
    from etl.select_fields import select_movie, selection_id
    with psycopg.connect(dsn(), autocommit=True) as conn:
        conn.execute('BEGIN')
        try:
            movie = str(uuid5(NAMESPACE_URL, 'verify-conflict-movie'))
            sources = {i: uuid5(NAMESPACE_URL, f'verify-src-{i}') for i in (1, 2, 3)}
            conn.execute("INSERT INTO movie(movie_id,canonical_title,status) VALUES (%s,'Verify Fixture','active')",
                         (movie,))
            for i, src in sources.items():
                conn.execute('''INSERT INTO source_record(source_record_id,source_type,locator,raw_hash)
                    VALUES (%s,'verify_fixture',%s,repeat('0',64))''', (src, Jsonb(dict(fixture=i))))
            cases = [('start_year', 1999, 1), ('start_year', 2001, 2),   # tie
                     ('primary_title', 'Same Title', 1), ('primary_title', 'Same Title', 2),
                     ('primary_title', 'Other Title', 3),               # majority
                     ('genres', ['Crime'], 1), ('genres', ['Drama'], 2)]  # union
            for index, (field, value, source) in enumerate(cases):
                conn.execute('''INSERT INTO field_assertion(assertion_id,entity_type,entity_id,field_name,
                    raw_value,normalized_value,source_record_id,rule_version,confidence,quality_status)
                    VALUES (%s,'movie',%s,%s,%s,%s,%s,'verify-fixture',1,'observed')''',
                    (uuid5(NAMESPACE_URL, f'verify-assertion-{index}'), movie, field,
                     Jsonb(value), Jsonb(value), sources[source]))
            select_movie(conn, movie)
            tie = conn.execute('''SELECT final_value FROM field_selection WHERE selection_id=%s''',
                               (selection_id(movie, 'start_year'),)).fetchone()[0]
            majority = conn.execute('''SELECT final_value FROM field_selection WHERE selection_id=%s''',
                                    (selection_id(movie, 'primary_title'),)).fetchone()[0]
            union = conn.execute('''SELECT final_value FROM field_selection WHERE selection_id=%s''',
                                 (selection_id(movie, 'genres'),)).fetchone()[0]
            tie_members = conn.execute('''SELECT disposition FROM field_selection_member
                WHERE selection_id=%s ORDER BY disposition''',
                (selection_id(movie, 'start_year'),)).fetchall()
            check('conflict_tie_final_value_empty', tie is None, f'value: {tie}')
            check('conflict_tie_members_pending',
                  all(row[0] == 'pending' for row in tie_members), f'{tie_members}')
            check('conflict_majority_wins', majority == 'Same Title', f'value: {majority}')
            check('conflict_multi_value_union', union == ['Crime', 'Drama'], f'value: {union}')
        finally:
            conn.execute('ROLLBACK')
    failed = [c for c in CHECKS if not c[1]]
    for name, ok, detail in CHECKS:
        print(('PASS' if ok else 'FAIL'), name, detail)
    print(f'{len(CHECKS) - len(failed)}/{len(CHECKS)} checks passed')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
