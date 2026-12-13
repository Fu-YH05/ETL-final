r"""Fresh-environment acceptance: create an empty etl_v2_acceptance database,
apply the base schema plus migrations, load a fixed sample, run the full v2 chain,
and compare a normalized snapshot. Also injects mid-transaction failures to prove
whole-transaction rollback.

Usage:

    $env:PYTHONPATH='F:\ETL\.deps'
    python -m tests.verify_fresh_acceptance          # run + compare stored snapshot
    python -m tests.verify_fresh_acceptance --record # bless/refresh the expected snapshot

The stored snapshot lives in tests/ (versioned with the rules), so idempotent reruns
of the production reports never overwrite it.
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

from etl.local_db import dsn
from etl.migrate import migrate

ROOT = Path(__file__).resolve().parents[1]
ACCEPTANCE_DB = 'etl_v2_acceptance'
EXPECTED = ROOT / 'tests/acceptance_expected_snapshot.json'
FIX = 'verify-fresh'
CHECKS = []


def check(name, condition, detail=''):
    CHECKS.append((name, bool(condition), detail))


def fid(kind, *parts):
    return uuid5(NAMESPACE_URL, f'{FIX}:{kind}:' + ':'.join(str(p) for p in parts))


def run_module(name, database=ACCEPTANCE_DB, env=None):
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    # sys.executable can be empty under some orchestrators (Airflow task context);
    # fall back to the interpreter found on PATH.
    import shutil
    candidates = [sys.executable, '/usr/local/bin/python', shutil.which('python'), 'python3']
    exe = next((c for c in candidates if c and Path(c).exists()), 'python')
    result = subprocess.run([exe, '-m', f'etl.{name}', '--database', database],
                            cwd=ROOT, capture_output=True, text=True, timeout=900, env=full_env)
    return result


def load_fixture(conn):
    from psycopg.types.json import Jsonb
    now = datetime.now()
    # Source file version + two source records per product (reference pages).
    for i in (1, 2):
        conn.execute('''INSERT INTO source_file_version(source_name,local_path,sha256,size_bytes,parser_version)
            VALUES (%s,%s,%s,%s,'fixture-v1') ON CONFLICT(sha256) DO NOTHING''',
            (f'fixture-{i}', f'fixture-{i}.txt', f'{i:064d}', 1))
    products = [
        ('ASIN000001', 'Letters From a Killer'),
        ('ASIN000002', 'Letters from a Killer'),
        ('ASIN000003', 'Dark Star [DVD]'),
        ('ASIN000004', 'Dark Star'),
        ('ASIN000005', 'The Blob (1958)'),
        ('ASIN000006', 'The Blob (1988)'),
        ('ASIN000007', 'Preorder Case'),
        ('ASIN000008', 'Normal Infer'),
    ]
    for asin, title in products:
        conn.execute('''INSERT INTO product_edition(product_id,title_raw,classification)
            VALUES (%s,%s,'pending') ON CONFLICT(product_id) DO NOTHING''', (asin, title))
        conn.execute('''INSERT INTO crawl_manifest(asin,original_url) VALUES (%s,%s)
            ON CONFLICT(asin) DO NOTHING''', (asin, f'https://www.amazon.com/dp/{asin}'))
    sources = {}
    for asin, title in products:
        for i in (1, 2):
            src = fid('src', asin, i)
            sources[(asin, i)] = src
            conn.execute('''INSERT INTO source_record(source_record_id,source_type,locator,raw_hash)
                VALUES (%s,'reference_product_page',%s,repeat('0',64)) ON CONFLICT DO NOTHING''',
                (src, Jsonb(dict(fixture=True, asin=asin, page=i))))
    # IMDb candidates: shared-unique pair, ambiguous pair, per-product rows.
    def candidate(asin, tconst, score):
        src = sources[(asin, 1)]
        conn.execute('''INSERT INTO external_work_candidate(product_id,external_source,external_id,
            source_record_id,work_type,primary_title,start_year,genres,score,decision_status,evidence,rule_version)
            VALUES (%s,'imdb',%s,%s,'movie',%s,%s,%s,%s,'candidate',%s,'fixture-v1')
            ON CONFLICT(product_id,external_source,external_id) DO NOTHING''',
            (asin, tconst, src, tconst, 1999, ['Drama'], score, Jsonb(dict(fixture=True))))
    for asin in ('ASIN000001', 'ASIN000002'):
        candidate(asin, 'tt0119522', 0.65)
    for tconst, score in (('tt1', 0.65), ('tt2', 0.60), ('tt3', 0.55)):
        candidate('ASIN000003', tconst, score)
        candidate('ASIN000004', tconst, score)
    # Pre-seeded wrong merge under the old rule: both Dark Star editions point at one
    # canonical movie. movie-merge-v2 must undo it (needs_review via multiple shared
    # candidates) and restore two separate tentative entities.
    wrong_canonical = uuid5(NAMESPACE_URL, 'imdb:tt1')
    conn.execute("INSERT INTO movie(movie_id,canonical_title,status) VALUES (%s,'Dark Star','active') "
                 'ON CONFLICT(movie_id) DO NOTHING', (wrong_canonical,))
    for asin in ('ASIN000003', 'ASIN000004'):
        conn.execute('''INSERT INTO product_movie(product_id,movie_id,relation_type,confidence,evidence,rule_version)
            VALUES (%s,%s,'edition_of',0.6,%s,'movie-merge-v1') ON CONFLICT(product_id,movie_id) DO NOTHING''',
            (asin, wrong_canonical, Jsonb(dict(v1_wrong_merge=True))))
    # Person credits: same-list duplicate names test the ordinal in the id scheme.
    conn.execute('''INSERT INTO field_assertion(assertion_id,entity_type,entity_id,field_name,
        raw_value,normalized_value,source_record_id,rule_version,confidence,quality_status)
        VALUES (%s,'product','ASIN000001','actors_raw',%s,%s,%s,'fixture-v1',1,'observed')
        ON CONFLICT(assertion_id) DO NOTHING''',
        (fid('assert', 'actors', 1), Jsonb("David O'Hara, John Smith, John Smith"),
         Jsonb("David O'Hara, John Smith, John Smith"), sources[('ASIN000001', 1)]))
    for nconst, name in (('nm001', "David O'Hara"), ('nm002', 'John Smith')):
        conn.execute('''INSERT INTO external_person_candidate(external_source,external_id,source_record_id,
            primary_name,birth_year,death_year,professions,evidence)
            VALUES ('imdb',%s,%s,%s,NULL,NULL,%s,%s) ON CONFLICT(external_source,external_id) DO NOTHING''',
            (nconst, sources[('ASIN000001', 2)], name, ['actor'], Jsonb(dict(fixture=True))))
    # Pre-order and inference cases: active work with product links but no year.
    for record_no, (asin, rel, rev) in enumerate(
            (('ASIN000007', '2005-09-01', '2005-06-01'),  # pre-order: review before release
             ('ASIN000008', '2005-01-01', '2005-06-01')), 1):
        movie = uuid5(NAMESPACE_URL, 'imdb:tt9999999')
        conn.execute("INSERT INTO movie(movie_id,canonical_title,status) VALUES (%s,'Infer Case','active') "
                     'ON CONFLICT(movie_id) DO NOTHING', (movie,))
        conn.execute("UPDATE product_edition SET product_release_date=%s WHERE product_id=%s", (rel, asin))
        conn.execute('''INSERT INTO product_movie(product_id,movie_id,relation_type,confidence,evidence,rule_version)
            VALUES (%s,%s,'edition_of',0.9,%s,'fixture-v1') ON CONFLICT(product_id,movie_id) DO NOTHING''',
            (asin, movie, Jsonb(dict(fixture=True))))
        review_at = datetime.fromisoformat(rev).replace(tzinfo=timezone.utc)
        conn.execute('''INSERT INTO raw_review(source_file_id,record_no,line_start,line_end,asin,
            review_time_unix,review_time_utc,review_text,text_encoding,raw_sha256)
            VALUES (1,%s,%s,%s,%s,%s,%s,'fixture',%s,%s) ON CONFLICT(source_file_id,record_no) DO NOTHING''',
            (record_no, 1, 2, asin,
             int(review_at.timestamp()), review_at, 'utf-8', b'\x00'))


def snapshot(conn):
    def rows(query):
        return [list(row) for row in conn.execute(query).fetchall()]
    return {
        'movie': rows('SELECT movie_id::text,canonical_title,status FROM movie ORDER BY movie_id'),
        'product_movie': rows('''SELECT product_id,movie_id::text,relation_type,confidence::text,rule_version
            FROM product_movie ORDER BY product_id,movie_id'''),
        'merge_decision': rows('''SELECT entity_type,entity_a::text,entity_b::text,decision,confidence::text,
            rule_version FROM merge_decision WHERE rule_version IN ('movie-merge-v2','person-merge-v2')
            ORDER BY decision_id'''),
        'merge_mapping': rows('''SELECT entity_type,from_entity::text,to_entity::text,kind,active,rule_version
            FROM merge_mapping ORDER BY mapping_id'''),
        'field_selection': rows('''SELECT entity_type,entity_id,field_name,final_value::text,rationale,
            rule_version,valid_to IS NULL AS current FROM field_selection ORDER BY selection_id'''),
        'person': rows('SELECT person_id::text,canonical_name,status FROM person ORDER BY person_id'),
        'person_alias': rows('SELECT person_id::text,raw_name FROM person_alias ORDER BY alias_id'),
        'movie_person': rows('''SELECT movie_id::text,person_id::text,role,raw_credit
            FROM movie_person ORDER BY credit_id'''),
        'review_mapping': rows('''SELECT logical_review_id::text,source_file_id,record_no,is_primary,
            reason,rule_version FROM review_mapping ORDER BY source_file_id,record_no'''),
        'field_assertion': rows('''SELECT entity_type,entity_id,field_name,normalized_value::text,
            rule_version,source_review_record_no FROM field_assertion ORDER BY assertion_id'''),
        'field_selection_member': rows('''SELECT selection_id::text,assertion_id::text,disposition,reason
            FROM field_selection_member ORDER BY selection_id,assertion_id'''),
        'assertion_dependency': rows('''SELECT parent_assertion_id::text,child_assertion_id::text,
            operation_type,rule_version FROM assertion_dependency ORDER BY parent_assertion_id,child_assertion_id'''),
        'duplicate_assertion_groups': conn.execute('''SELECT count(*) FROM (SELECT entity_type,entity_id,
            field_name,normalized_value,source_record_id FROM field_assertion
            GROUP BY 1,2,3,4,5 HAVING count(*)>1) d''').fetchone()[0],
        'multi_active_mappings': conn.execute('''SELECT count(*) FROM (SELECT from_entity FROM merge_mapping
            WHERE active GROUP BY from_entity HAVING count(*)>1) x''').fetchone()[0],
        'active_movies_without_links': conn.execute('''SELECT count(*) FROM movie m WHERE m.status='active'
            AND NOT EXISTS (SELECT 1 FROM product_movie pm WHERE pm.movie_id=m.movie_id)''').fetchone()[0],
        'merged_entities_without_active_mapping': conn.execute('''SELECT count(*) FROM movie m
            WHERE m.status='merged' AND (SELECT count(*) FROM merge_mapping mm
            WHERE mm.from_entity=m.movie_id AND mm.active) <> 1''').fetchone()[0],
        'distinct_cross_product_targets': conn.execute('''SELECT count(DISTINCT to_entity) FROM merge_mapping
            WHERE entity_type='movie' AND kind='cross_product' AND active''').fetchone()[0],
        'active_cross_product_rows': conn.execute('''SELECT count(*) FROM merge_mapping
            WHERE entity_type='movie' AND kind='cross_product' AND active''').fetchone()[0],
    }


def audit_snapshot(conn):
    snap = snapshot(conn)
    snap['etl_run'] = conn.execute('''SELECT job_name,rule_version,status,counters::text
        FROM etl_run ORDER BY job_name,started_at''').fetchall()
    return snap


def acceptance_reports_ok(session_id):
    import json as _json
    import psycopg
    expected = {'movie_merge_report': 'merge_movies', 'person_merge_report': 'merge_people',
                'field_selection_report': 'select_fields'}
    adir = Path(f'data/reports/{ACCEPTANCE_DB}') / session_id
    problems = []
    with psycopg.connect(dsn(ACCEPTANCE_DB), autocommit=True) as conn:
        for name, job in expected.items():
            files = sorted(adir.glob(f'{name}_*.json'))
            if not files:
                problems.append(f'no {name} report in {adir}')
                continue
            files = [max(files, key=lambda p: p.stat().st_mtime)]
            report = _json.loads(files[-1].read_text(encoding='utf-8'))
            run_id = report.get('run_id')
            if not files[-1].stem.endswith(run_id):
                problems.append(f'{name}: filename uuid != body run_id {run_id}')
            if report.get('database') != ACCEPTANCE_DB:
                problems.append(f'{name}: database {report.get("database")}')
            if report.get('implementation_version') != 'compact-006':
                problems.append(f'{name}: implementation_version {report.get("implementation_version")}')
            row = conn.execute('''SELECT status,started_at,finished_at FROM etl_run
                WHERE run_id=%s AND job_name=%s''', (run_id, job)).fetchone()
            if row is None:
                problems.append(f'{name}: run_id {run_id} not found in etl_run')
            elif row[0] != 'success' or row[1] is None or row[2] is None or row[2] < row[1]:
                problems.append(f'{name}: etl_run status/timestamps {row}')
    # No acceptance-database report may appear under the production report directories.
    for prod_dir in (Path('data/pilot/reference'), Path('data/lineage')):
        for f in prod_dir.glob('*_report_*.json'):
            try:
                if _json.loads(f.read_text(encoding='utf-8')).get('database') == ACCEPTANCE_DB:
                    problems.append(f'pollution: {f}')
            except Exception:
                continue
    return problems


def reset_database():
    import psycopg
    from psycopg import sql
    with psycopg.connect(dsn('postgres'), autocommit=True) as conn:
        exists = conn.execute('SELECT 1 FROM pg_database WHERE datname=%s', (ACCEPTANCE_DB,)).fetchone()
        if exists:
            conn.execute('''SELECT pg_terminate_backend(pid) FROM pg_stat_activity
                WHERE datname=%s AND pid<>pg_backend_pid()''', (ACCEPTANCE_DB,))
            conn.execute(sql.SQL('DROP DATABASE {}').format(sql.Identifier(ACCEPTANCE_DB)))
        conn.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(ACCEPTANCE_DB)))
    # Historical acceptance reports are kept; each invocation writes into its own
    # session subdirectory (ETL_REPORT_SUBDIR) so file-level checks are unambiguous.
    return migrate(ACCEPTANCE_DB)


def fault_injection_test(module):
    import psycopg
    with psycopg.connect(dsn(ACCEPTANCE_DB), autocommit=True) as conn:
        before = audit_snapshot(conn)
    result = run_module(module, env={'ETL_FAIL_AFTER_WRITES': '4'})
    with psycopg.connect(dsn(ACCEPTANCE_DB), autocommit=True) as conn:
        after = audit_snapshot(conn)
    injected = 'injected failure' in (result.stderr or '')
    return result.returncode != 0 and injected, before == after


def main():
    record = '--record' in sys.argv
    session_id = str(uuid4())
    chain_env = {'ETL_REPORT_SUBDIR': session_id}
    reset = reset_database()
    import psycopg
    from psycopg.types.json import Jsonb
    with psycopg.connect(dsn(ACCEPTANCE_DB), autocommit=True) as conn:
        load_fixture(conn)
    check('fresh_migration_applies_all', 'compact-006' in reset['versions'], str(reset['versions']))
    for module in ('merge_movies', 'merge_people', 'select_fields', 'lineage_report', 'dedupe_reviews'):
        result = run_module(module, env=chain_env)
        check(f'chain_{module}_ok', result.returncode == 0, result.stderr[-200:])
    with psycopg.connect(dsn(ACCEPTANCE_DB), autocommit=True) as conn:
        snap = snapshot(conn)
    if record:
        EXPECTED.write_text(json.dumps(snap, indent=2, ensure_ascii=False), encoding='utf-8')
        print('recorded expected snapshot')
    else:
        expected = json.loads(EXPECTED.read_text(encoding='utf-8'))
        check('snapshot_matches_expected', snap == expected,
              f'keys equal: {snap.keys() == expected.keys()}; '
              f'diff keys: {[k for k in expected if snap.get(k) != expected[k]]}')
    # Re-run the chain: deterministic ids must not change the snapshot.
    for module in ('merge_movies', 'merge_people', 'select_fields'):
        run_module(module, env=chain_env)
    with psycopg.connect(dsn(ACCEPTANCE_DB), autocommit=True) as conn:
        check('rerun_snapshot_stable', snapshot(conn) == snap)
        check('active_movies_have_links', snap['active_movies_without_links'] == 0)
        check('one_active_mapping_per_entity', snap['multi_active_mappings'] == 0)
        check('no_duplicate_assertion_groups', snap['duplicate_assertion_groups'] == 0)
        check('every_merged_entity_has_exactly_one_active_mapping',
              snap['merged_entities_without_active_mapping'] == 0,
              f"missing={snap['merged_entities_without_active_mapping']}")
        check('letters_cross_product_active_shared_target',
              snap['active_cross_product_rows'] == 2 and snap['distinct_cross_product_targets'] == 1,
              f"rows={snap['active_cross_product_rows']} targets={snap['distinct_cross_product_targets']}")
        # Undo events record both restored entities (two rows per demotion).
        undos = conn.execute('''SELECT count(*) FROM merge_mapping WHERE kind='undo' ''').fetchone()[0]
        demoted = conn.execute('''SELECT count(*) FROM merge_decision WHERE rule_version='movie-merge-v2'
            AND decision='needs_review' AND evidence->'conflicts' @> '["multiple_shared_candidates"]'::jsonb ''').fetchone()[0]
        check('undo_records_both_restore_targets', undos == 2 and demoted == 1,
              f'undos={undos} demoted={demoted}')
        retired = conn.execute("SELECT count(*) FROM movie WHERE status='retired'").fetchone()[0]
        check('demoted_canonicals_retired', retired == 1, f'retired={retired}')
        # The two restored entities are distinct tentatives of the two products.
        restored = conn.execute('''SELECT count(DISTINCT movie_id) FROM product_movie pm
            WHERE pm.product_id IN ('ASIN000003','ASIN000004') AND pm.evidence->>'undo_of_merge'='true' ''').fetchone()[0]
        check('demoted_products_restored_to_distinct_tentatives', restored == 2, f'distinct={restored}')
        problems = acceptance_reports_ok(session_id)
        check('acceptance_reports_isolated_and_traceable', not problems,
              '; '.join(problems) if problems else 'all three reports isolated and traceable')
    for module in ('merge_movies', 'merge_people', 'select_fields'):
        crashed, unchanged = fault_injection_test(module)
        check(f'fault_injection_rollback_{module}', crashed and unchanged,
              f'crashed={crashed} unchanged={unchanged}')
    failed = [c for c in CHECKS if not c[1]]
    for name, ok, detail in CHECKS:
        print(('PASS' if ok else 'FAIL'), name, detail)
    print(f'{len(CHECKS) - len(failed)}/{len(CHECKS)} checks passed')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
