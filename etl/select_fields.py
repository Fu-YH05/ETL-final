"""Field selection with explainable conflict rules and review-derived inference (v2).

v2 changes from field-select-v1:
- no duplicate assertions: seeding reuses the same deterministic assertion ids as
  imdb-materialize-v1, so a shared source is referenced, never copied;
- rule upgrades close previous selections (valid_to) instead of deleting them;
- the inference pre-order condition is actually checked: if any linked product has
  a known release date AFTER the earliest review, the review is treated as pre-order
  and no inferred_release_bound is produced;
- all writes run in one transaction.
"""
import json
import os
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

from .fault import GuardedConnection
from .local_db import dsn
from .report_io import write_report

RULE = 'field-select-v2'
IMPLEMENTATION_VERSION = 'compact-006'
SEED_RULE = 'imdb-materialize-v1'
SCALAR_FIELDS = ('primary_title', 'original_title', 'start_year', 'imdb_tconst')
MULTI_FIELDS = ('genres',)


def selection_id(movie_id, field):
    return uuid5(NAMESPACE_URL, f'{RULE}:{movie_id}:{field}')


def seed_assertion_id(source_record_id, movie_id, field):
    return uuid5(NAMESPACE_URL, f'{source_record_id}:movie:{movie_id}:{field}')


def inferred_assertion_id(prefix, movie_id, field):
    return uuid5(NAMESPACE_URL, f'{prefix}:{movie_id}:{field}')


def decide_scalar(rows):
    """rows: (assertion_id, normalized_value, source_record_id). Returns
    (chosen, [(assertion_id, disposition, reason)], rationale)."""
    by_value = defaultdict(list)
    for row in rows:
        by_value[json.dumps(row[1], sort_keys=True, ensure_ascii=False)].append(row)
    members = []
    if len(by_value) == 1:
        rationale = 'single_candidate_value_adopted'
        for row in rows:
            members.append((row[0], 'selected', 'only_candidate'))
        return rows[0][1], members, rationale
    scores = {value: len({r[2] for r in group}) for value, group in by_value.items()}
    best = max(scores.values())
    winners = [v for v, s in scores.items() if s == best]
    if len(winners) == 1:
        rationale = ('adopted value supported by the most distinct source records; '
                     'rejected candidates retained')
        for row in rows:
            members.append((row[0], 'selected' if json.dumps(row[1], sort_keys=True) == winners[0]
                            else 'rejected', 'majority_source_records'))
        return json.loads(winners[0]), members, rationale
    rationale = 'conflict_unresolved; conflicting candidates kept pending, no fabricated answer'
    for row in rows:
        members.append((row[0], 'pending', 'tie_between_sources'))
    return None, members, rationale


def decide_multi(rows):
    """Union of members with per-member sources."""
    chosen = sorted({g for row in rows for g in (row[1] or [])})
    return chosen, [(row[0], 'selected', 'union_member') for row in rows], (
        'multi_value_union; each member retains its own source records; role semantics not mixed')


def is_pre_order(earliest, release_dates):
    """A review earlier than a known product release date is a pre-order review."""
    return any(d and d > earliest.date() for d in release_dates)


def select_movie(conn, movie_id, fields=SCALAR_FIELDS + MULTI_FIELDS):
    """Run the full selection path for one movie. Returns (per_field_counts, conflict_fields)."""
    import psycopg
    from psycopg.types.json import Jsonb
    counts = {}; conflicts = []
    for field in fields:
        rows = conn.execute('''SELECT assertion_id,normalized_value,source_record_id
            FROM field_assertion WHERE entity_type='movie' AND entity_id=%s AND field_name=%s
            ORDER BY assertion_id''', (movie_id, field)).fetchall()
        if not rows:
            continue
        if field == 'genres':
            chosen, members, rationale = decide_multi(rows)
        else:
            chosen, members, rationale = decide_scalar(rows)
            if chosen is None:
                conflicts.append(field)
        sid = selection_id(movie_id, field)
        conn.execute('''INSERT INTO field_selection(selection_id,entity_type,entity_id,field_name,
            final_value,rationale,rule_version,valid_from,valid_to)
            VALUES (%s,'movie',%s,%s,%s,%s,%s,now(),NULL)
            ON CONFLICT(selection_id) DO UPDATE SET final_value=excluded.final_value,
            rationale=excluded.rationale,rule_version=excluded.rule_version''',
            (sid, movie_id, field, Jsonb(chosen), rationale, RULE))
        for member_assertion_id, disposition, reason in members:
            conn.execute('''INSERT INTO field_selection_member(selection_id,assertion_id,disposition,reason)
                VALUES (%s,%s,%s,%s) ON CONFLICT(selection_id,assertion_id) DO UPDATE SET
                disposition=excluded.disposition,reason=excluded.reason''',
                (sid, member_assertion_id, disposition, reason))
        counts[field] = 1
    return counts, conflicts


def pre_order_blocked(conn, movie_id, earliest):
    """A linked product whose known release date is AFTER the earliest review marks
    that review as pre-order; a release bound must not be inferred from it."""
    dates = [row[0] for row in conn.execute('''SELECT pe.product_release_date FROM product_movie pm
        JOIN product_edition pe ON pe.product_id=pm.product_id
        WHERE pm.movie_id=%s AND pe.product_release_date IS NOT NULL''', (movie_id,)).fetchall()]
    return is_pre_order(earliest, dates)


def run(database='etl'):
    import psycopg
    from psycopg.types.json import Jsonb
    run_id = uuid4()
    started = datetime.now(timezone.utc)
    report = dict(rule_version=RULE, selections={}, inferred=[], pre_order_skipped=[],
                  conflicts=[], closed_previous=0, seeded=0)
    with psycopg.connect(dsn(database), autocommit=True) as conn:
        with conn.transaction():
            conn = GuardedConnection(conn)
            conn.execute("INSERT INTO etl_run(run_id,job_name,rule_version,status,started_at) "
                         "VALUES (%s,'select_fields',%s,'running',%s)",
                         (run_id, RULE, started))
            # Rule upgrade from field-select-v1: close its selections first.
            closed = conn.execute('''UPDATE field_selection SET valid_to=now()
                WHERE rule_version='field-select-v1' AND valid_to IS NULL''').rowcount
            report['closed_previous'] = closed
            conn.execute("DELETE FROM assertion_dependency WHERE rule_version='field-select-v1'")
            # Seed assertions for confirmed works using the materialize id scheme (no copies).
            linked = conn.execute('''SELECT pm.movie_id,c.product_id,c.external_id,c.primary_title,
                c.original_title,c.start_year,c.genres,c.source_record_id,c.score,c.decision_status
                FROM product_movie pm JOIN external_work_candidate c ON c.product_id=pm.product_id
                WHERE c.external_source='imdb' AND pm.confidence>=0.5 AND pm.relation_type='edition_of'
                ORDER BY pm.movie_id''').fetchall()
            for movie_id, asin, tconst, primary, original, year, genres, source, score, status in linked:
                if str(movie_id) != str(uuid5(NAMESPACE_URL, f'imdb:{tconst}')):
                    continue
                movie_id = str(movie_id)
                for field, value in (('imdb_tconst', tconst), ('primary_title', primary),
                                     ('original_title', original), ('start_year', year),
                                     ('genres', genres)):
                    if value is None:
                        continue
                    aid = seed_assertion_id(source, movie_id, field)
                    conn.execute('''INSERT INTO field_assertion(assertion_id,entity_type,entity_id,field_name,
                        raw_value,normalized_value,source_record_id,rule_version,confidence,quality_status)
                        VALUES (%s,'movie',%s,%s,%s,%s,%s,%s,%s,'observed')
                        ON CONFLICT(assertion_id) DO UPDATE SET normalized_value=excluded.normalized_value''',
                        (aid, movie_id, field, Jsonb(value), Jsonb(value), source, SEED_RULE,
                         min(1.0, score)))
                    report['seeded'] += 1
            # Repoint historical members to the canonical assertion rows, then drop
            # the duplicated field-select-v1 seed rows (history preserved, no copies).
            conn.execute('''UPDATE field_selection_member m SET assertion_id=a2.assertion_id
                FROM field_assertion a1, field_assertion a2
                WHERE m.assertion_id=a1.assertion_id AND a1.rule_version='field-select-v1'
                  AND a1.entity_type='movie' AND a2.rule_version=%s
                  AND a2.entity_type=a1.entity_type AND a2.entity_id=a1.entity_id
                  AND a2.field_name=a1.field_name AND a2.source_record_id=a1.source_record_id
                  AND NOT EXISTS (SELECT 1 FROM field_selection_member x
                    WHERE x.selection_id=m.selection_id AND x.assertion_id=a2.assertion_id)''',
                (SEED_RULE,))
            conn.execute('''DELETE FROM field_selection_member m USING field_assertion a
                WHERE m.assertion_id=a.assertion_id AND a.rule_version='field-select-v1'
                AND a.entity_type='movie' ''')
            conn.execute("DELETE FROM field_assertion WHERE rule_version='field-select-v1' AND entity_type='movie'")
            movies = conn.execute('''SELECT m.movie_id,m.canonical_title FROM movie m
                WHERE m.status='active' AND EXISTS(SELECT 1 FROM field_assertion a
                WHERE a.entity_type='movie' AND a.entity_id=m.movie_id::text) ORDER BY m.movie_id''').fetchall()
            for movie_id, canonical in movies:
                counts, conflicts = select_movie(conn, str(movie_id))
                for field, count in counts.items():
                    report['selections'].setdefault(field, 0)
                    report['selections'][field] += count
                report['conflicts'].extend(dict(movie=str(movie_id), field=field) for field in conflicts)
            # Review-derived inference for verified works without a release year.
            unverified = conn.execute('''SELECT m.movie_id,m.canonical_title FROM movie m
                WHERE m.status='active' AND NOT EXISTS(SELECT 1 FROM field_selection s
                WHERE s.entity_type='movie' AND s.entity_id=m.movie_id::text AND s.field_name='start_year'
                  AND s.final_value IS NOT NULL AND s.valid_to IS NULL)
                AND EXISTS(SELECT 1 FROM product_movie pm WHERE pm.movie_id=m.movie_id)''').fetchall()
            for movie_id, canonical in unverified:
                movie_id = str(movie_id)
                earliest = conn.execute('''SELECT min(r.review_time_utc) FROM raw_review r
                    JOIN product_movie pm ON r.asin=pm.product_id WHERE pm.movie_id=%s''', (movie_id,)).fetchone()[0]
                if earliest is None:
                    continue
                earliest = earliest.astimezone(timezone.utc)
                min_row = conn.execute('''SELECT r.source_file_id,r.record_no FROM raw_review r
                    JOIN product_movie pm ON r.asin=pm.product_id WHERE pm.movie_id=%s AND r.review_time_utc=%s
                    ORDER BY r.record_no LIMIT 1''', (movie_id, earliest)).fetchone()
                conn.execute('''INSERT INTO field_assertion(assertion_id,entity_type,entity_id,field_name,
                    raw_value,normalized_value,source_record_id,source_review_record_no,rule_version,
                    confidence,quality_status)
                    VALUES (%s,'movie',%s,'earliest_review_time',%s,%s,NULL,%s,%s,0.9,'inferred')
                    ON CONFLICT(assertion_id) DO UPDATE SET normalized_value=excluded.normalized_value''',
                    (inferred_assertion_id(RULE + ':inferred', movie_id, 'earliest_review_time'), movie_id,
                     Jsonb(earliest.isoformat()), Jsonb(earliest.isoformat()), min_row[1], RULE))
                blocked = pre_order_blocked(conn, movie_id, earliest)
                condition = ('review time acts as a conditional upper bound only when the work mapping is '
                             'verified and the review is not pre-order; it never replaces a verified release value')
                if blocked:
                    report['pre_order_skipped'].append(dict(movie=movie_id, title=canonical,
                                                            earliest=earliest.isoformat(),
                                                            reason='pre_order_review_detected'))
                else:
                    conn.execute('''INSERT INTO field_assertion(assertion_id,entity_type,entity_id,field_name,
                        raw_value,normalized_value,source_record_id,source_review_record_no,rule_version,
                        confidence,quality_status)
                        VALUES (%s,'movie',%s,'inferred_release_bound',%s,%s,NULL,%s,%s,0.7,'inferred')
                        ON CONFLICT(assertion_id) DO UPDATE SET normalized_value=excluded.normalized_value''',
                        (inferred_assertion_id(RULE + ':inferred', movie_id, 'inferred_release_bound'), movie_id,
                         Jsonb(earliest.isoformat()), Jsonb(earliest.isoformat()), min_row[1], RULE))
                    parent = inferred_assertion_id(RULE + ':inferred', movie_id, 'earliest_review_time')
                    child = inferred_assertion_id(RULE + ':inferred', movie_id, 'inferred_release_bound')
                    conn.execute('''INSERT INTO assertion_dependency(parent_assertion_id,child_assertion_id,
                        operation_type,rule_version) VALUES (%s,%s,%s,%s)
                        ON CONFLICT(parent_assertion_id,child_assertion_id) DO UPDATE SET
                        operation_type=excluded.operation_type,rule_version=excluded.rule_version''',
                        (parent, child, 'conditional_upper_bound', RULE))
                for field in ('earliest_review_time', 'inferred_release_bound'):
                    aid = inferred_assertion_id(RULE + ':inferred', movie_id, field)
                    if field == 'inferred_release_bound' and blocked:
                        continue
                    sid = selection_id(movie_id, field)
                    conn.execute('''INSERT INTO field_selection(selection_id,entity_type,entity_id,field_name,
                        final_value,rationale,rule_version,valid_from,valid_to)
                        VALUES (%s,'movie',%s,%s,%s,%s,%s,now(),NULL)
                        ON CONFLICT(selection_id) DO UPDATE SET final_value=excluded.final_value,
                        rationale=excluded.rationale,rule_version=excluded.rule_version''',
                        (sid, movie_id, field, Jsonb(earliest.isoformat()),
                         f'inferred: {condition}', RULE))
                    conn.execute('''INSERT INTO field_selection_member(selection_id,assertion_id,disposition,reason)
                        VALUES (%s,%s,'selected','inferred_value') ON CONFLICT(selection_id,assertion_id)
                        DO UPDATE SET disposition='selected',reason=excluded.reason''', (sid, aid))
                report['inferred'].append(dict(movie=movie_id, title=canonical,
                                               earliest=earliest.isoformat(), bound=not blocked))
            # Semantic separation check: work start_year must never come from product pages.
            violation = conn.execute('''SELECT count(*) FROM field_assertion a JOIN source_record s
                USING(source_record_id) WHERE a.entity_type='movie' AND a.field_name='start_year'
                AND s.source_type='reference_product_page' ''').fetchone()[0]
            report['semantic_separation'] = dict(
                start_year_assertions_from_product_pages=violation, passed=violation == 0)
            report['history'] = dict(
                closed_v1_selections=conn.execute("SELECT count(*) FROM field_selection "
                                                  "WHERE rule_version='field-select-v1' AND valid_to IS NOT NULL").fetchone()[0],
                duplicate_assertion_groups=conn.execute('''SELECT count(*) FROM (SELECT entity_type,entity_id,
                    field_name,normalized_value,source_record_id FROM field_assertion
                    GROUP BY 1,2,3,4,5 HAVING count(*)>1) d''').fetchone()[0])
            conn.execute('''UPDATE etl_run SET status='success',finished_at=%s,counters=%s
                WHERE run_id=%s''', (datetime.now(timezone.utc), json.dumps(dict(
                {k: report['selections'].get(k, 0) for k in
                 ('primary_title', 'original_title', 'start_year', 'imdb_tconst', 'genres')},
                implementation_version=IMPLEMENTATION_VERSION,
                orchestrator_run_id=os.environ.get('ETL_ORCHESTRATOR_RUN_ID'))), run_id))
    report.update(dict(run_id=str(run_id), database=database,
        implementation_version=IMPLEMENTATION_VERSION,
        started_at=started.isoformat(), finished_at=datetime.now(timezone.utc).isoformat(),
        status='success'))
    out_dir = Path('data/lineage') if database == 'etl' else Path(f'data/reports/{database}')
    if os.environ.get('ETL_REPORT_SUBDIR'):
        out_dir = out_dir / os.environ['ETL_REPORT_SUBDIR']
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(report, ensure_ascii=False, indent=2, default=str)
    output = out_dir / 'field_selection_report.json'
    if database == 'etl':
        write_report(output, payload)
    write_report(out_dir / f'field_selection_report_{run_id}.json', payload)
    print(json.dumps({k: report[k] for k in ('selections', 'inferred', 'pre_order_skipped', 'conflicts',
                                             'closed_previous', 'seeded', 'semantic_separation', 'history')},
                     ensure_ascii=False, default=str))


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', default='etl')
    args = parser.parse_args()
    run(args.database)
