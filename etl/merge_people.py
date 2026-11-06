"""Person name normalization and disambiguation (v2).

v2 changes from person-merge-v1:
- tentative entities are per OCCURRENCE (source record + asin + role + raw name), so
  same-name credits on different products never collapse into one person before
  disambiguation;
- same-name occurrences across products become needs_review candidates, never auto;
- all writes run in one transaction; mappings recorded in merge_mapping.
"""
import json
import os
import re
import unicodedata
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

from .fault import GuardedConnection
from .local_db import dsn

RULE = 'person-merge-v2'
IMPLEMENTATION_VERSION = 'compact-006'
AUTO_MERGE_MIN = 0.8


def norm_name(value):
    value = unicodedata.normalize('NFKD', value or '')
    value = ''.join(ch for ch in value if not unicodedata.combining(ch))
    return ' '.join(re.sub(r'[^a-z0-9]+', ' ', value.lower()).split())


def surname(value):
    parts = [p for p in re.split(r'[\s,]+', value or '') if p]
    return parts[-1] if parts else ''


def person_id_for_imdb(nconst):
    return uuid5(NAMESPACE_URL, f'imdb:{nconst}')


def tentative_person_id(source_record_id, asin, role, name, ordinal=0):
    return uuid5(NAMESPACE_URL, f'person-raw:{source_record_id}:{asin}:{role}:{ordinal}:{norm_name(name)}')


def score_raw_imdb(role, shared_works, professions):
    """Pure scoring: exact name 0.5 + shared work context 0.25 + role/profession 0.15."""
    profession_hit = role == 'director' and 'director' in (professions or [])
    return 0.5 + (0.25 if shared_works else 0) + (0.15 if profession_hit else 0)


def run(database='etl'):
    import psycopg
    from psycopg.types.json import Jsonb
    run_id = uuid4()
    started = datetime.now(timezone.utc)
    with psycopg.connect(dsn(database), autocommit=True) as conn:
        credit_assertions = conn.execute('''SELECT a.entity_id,a.field_name,a.raw_value,a.source_record_id
            FROM field_assertion a WHERE a.entity_type='product'
            AND a.field_name IN ('director_raw','actors_raw') ORDER BY a.entity_id''').fetchall()
        imdb_people = conn.execute('''SELECT external_id,primary_name,birth_year,death_year,professions,
            source_record_id FROM external_person_candidate WHERE external_source='imdb'
            ORDER BY external_id''').fetchall()
        work_credits = conn.execute('''SELECT external_work_id,external_person_id,category
            FROM external_candidate_credit WHERE external_source='imdb' ORDER BY external_work_id''').fetchall()
        product_works = dict(conn.execute('SELECT product_id,movie_id FROM product_movie ORDER BY product_id').fetchall())
        product_candidates = conn.execute('''SELECT product_id,external_id,decision_status
            FROM external_work_candidate WHERE external_source='imdb' AND decision_status='auto_link'
            ORDER BY product_id,external_id''').fetchall()
        person_count_before = conn.execute('SELECT count(*) FROM person').fetchone()[0]
    by_nconst = {row[0]: dict(zip(('nconst', 'name', 'birth', 'death', 'professions', 'source'), row))
                 for row in imdb_people}
    by_name = defaultdict(list)
    for nconst, info in by_nconst.items():
        by_name[norm_name(info['name'])].append(nconst)
    works_of_person = defaultdict(set)
    for work_id, nconst, category in work_credits:
        works_of_person[nconst].add(work_id)
    asin_to_imdb_work = defaultdict(set)
    for asin, tconst, status in product_candidates:
        asin_to_imdb_work[asin].add(tconst)

    # Per-occurrence raw credits; ordinal disambiguates identical names inside one list.
    occurrences = []
    for asin, field, raw, source in credit_assertions:
        role = 'director' if field == 'director_raw' else 'cast'
        for ordinal, name in enumerate(re.split(r'[,;/]', raw or '')):
            name = name.strip()
            if name:
                occurrences.append(dict(asin=asin, role=role, name=name, source_record_id=str(source),
                                        ordinal=ordinal, key=norm_name(name)))
    occurrences_by_key = defaultdict(list)
    for item in occurrences:
        occurrences_by_key[item['key']].append(item)

    decisions = []
    seen = set()
    for item in occurrences:
        candidates = by_name.get(item['key'], [])
        for nconst in candidates:
            pair = ('raw', item['asin'], item['name'], item['source_record_id'], item['ordinal'], 'imdb', nconst)
            if pair in seen:
                continue
            seen.add(pair)
            info = by_nconst[nconst]
            context = asin_to_imdb_work[item['asin']] & works_of_person[nconst]
            profession_hit = item['role'] == 'director' and 'director' in (info['professions'] or [])
            score = score_raw_imdb(item['role'], context, info['professions'])
            conflict = []
            if item['role'] == 'director' and (info['professions'] or []) and 'director' not in info['professions'] \
                    and 'actor' in info['professions']:
                conflict.append('role_vs_profession_mismatch')
            decision = 'merge' if score >= AUTO_MERGE_MIN and not conflict else 'needs_review'
            decisions.append(dict(pair=pair, decision=decision, confidence=score,
                                  evidence=dict(raw_name=item['name'], role=item['role'], asin=item['asin'],
                                                imdb_name=info['name'], nconst=nconst,
                                                normalized_name=item['key'], ordinal=item['ordinal'],
                                                shared_works=sorted(context),
                                                profession_hit=profession_hit,
                                                source_record_id=item['source_record_id']), conflicts=conflict))
    # Same normalized name across occurrences: candidates only, never auto-merged.
    for key, items in occurrences_by_key.items():
        for i, item_a in enumerate(items):
            for item_b in items[i + 1:]:
                pair = ('raw', item_a['asin'], item_a['name'], item_a['source_record_id'], item_a['ordinal'],
                        'raw', item_b['asin'], item_b['name'], item_b['source_record_id'], item_b['ordinal'])
                if pair in seen:
                    continue
                seen.add(pair)
                decisions.append(dict(pair=pair, decision='needs_review', confidence=0.4,
                                      evidence=dict(names=[item_a['name'], item_b['name']],
                                                    asins=[item_a['asin'], item_b['asin']],
                                                    roles=[item_a['role'], item_b['role']],
                                                    ordinals=[item_a['ordinal'], item_b['ordinal']],
                                                    normalized_name=key),
                                      conflicts=['same_name_candidates_never_auto_merged']))
    # Same normalized name across distinct IMDb persons: candidate only, never auto-merge.
    for key, nconsts in by_name.items():
        for i, a in enumerate(nconsts):
            for b in nconsts[i + 1:]:
                pair = ('imdb', a, 'imdb', b)
                if pair in seen:
                    continue
                seen.add(pair)
                info_a, info_b = by_nconst[a], by_nconst[b]
                prof_a, prof_b = set(info_a['professions'] or []), set(info_b['professions'] or [])
                works_a, works_b = works_of_person[a], works_of_person[b]
                years_a = {y for y in (info_a['birth'], info_a['death']) if y}
                years_b = {y for y in (info_b['birth'], info_b['death']) if y}
                conflict = []
                if prof_a and prof_b and not (prof_a & prof_b):
                    conflict.append('disjoint_professions')
                if works_a and works_b and not (works_a & works_b):
                    conflict.append('disjoint_known_for_works')
                if years_a and years_b and (max(years_a) < min(years_b) or max(years_b) < min(years_a)):
                    conflict.append('disjoint_active_eras')
                decision = 'no_merge' if (conflict and 'disjoint_professions' in conflict) else 'needs_review'
                decisions.append(dict(pair=pair, decision=decision, confidence=0.5,
                                      evidence=dict(names=[info_a['name'], info_b['name']],
                                                    nconsts=[a, b],
                                                    professions=[sorted(prof_a), sorted(prof_b)],
                                                    shared_works=sorted(works_a & works_b),
                                                    years=[sorted(years_a), sorted(years_b)]), conflicts=conflict))

    report = dict(rule_version=RULE, unresolved=[], merged=[], mappings=0)
    with psycopg.connect(dsn(database), autocommit=True) as conn:
        with conn.transaction():
            conn = GuardedConnection(conn)
            conn.execute("INSERT INTO etl_run(run_id,job_name,rule_version,status,started_at) "
                         "VALUES (%s,'merge_people',%s,'running',%s)",
                         (run_id, RULE, started))
            for item in occurrences:
                if by_name.get(item['key']):
                    continue
                entity = tentative_person_id(item['source_record_id'], item['asin'], item['role'],
                                             item['name'], item['ordinal'])
                conn.execute('''INSERT INTO person(person_id,canonical_name,status)
                    VALUES (%s,%s,'needs_review') ON CONFLICT(person_id) DO NOTHING''', (entity, item['name']))
                report['unresolved'].append(dict(asin=item['asin'], name=item['name'], role=item['role']))
            for d in decisions:
                if d['pair'][0] == 'raw' and d['pair'][5] == 'imdb':
                    asin, name, source, ordinal, nconst = (d['pair'][1], d['pair'][2], d['pair'][3],
                                                           d['pair'][4], d['pair'][6])
                    role = d['evidence']['role']
                    entity_a = tentative_person_id(source, asin, role, name, ordinal)
                    entity_b = person_id_for_imdb(nconst)
                    conn.execute('''INSERT INTO person(person_id,canonical_name,status)
                        VALUES (%s,%s,'needs_review') ON CONFLICT(person_id) DO NOTHING''',
                        (entity_a, name))
                elif d['pair'][0] == 'raw':
                    asin_a, name_a, source_a, ord_a, asin_b, name_b, source_b, ord_b = (
                        d['pair'][1], d['pair'][2], d['pair'][3], d['pair'][4],
                        d['pair'][6], d['pair'][7], d['pair'][8], d['pair'][9])
                    entity_a = tentative_person_id(source_a, asin_a, d['evidence']['roles'][0], name_a, ord_a)
                    entity_b = tentative_person_id(source_b, asin_b, d['evidence']['roles'][1], name_b, ord_b)
                    for entity, name in ((entity_a, name_a), (entity_b, name_b)):
                        conn.execute('''INSERT INTO person(person_id,canonical_name,status)
                            VALUES (%s,%s,'needs_review') ON CONFLICT(person_id) DO NOTHING''', (entity, name))
                else:
                    a, b = d['pair'][1], d['pair'][3]
                    entity_a, entity_b = person_id_for_imdb(a), person_id_for_imdb(b)
                decision_id = uuid5(NAMESPACE_URL, f'{RULE}:' + '|'.join(str(p) for p in d['pair']))
                conn.execute('''INSERT INTO merge_decision(decision_id,entity_type,entity_a,entity_b,decision,
                    confidence,evidence,rule_version,decided_at)
                    VALUES (%s,'person',%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT(decision_id) DO UPDATE SET decision=excluded.decision,
                    confidence=excluded.confidence,evidence=excluded.evidence,rule_version=excluded.rule_version''',
                    (decision_id, entity_a, entity_b, d['decision'], d['confidence'],
                     Jsonb(dict(**d['evidence'], conflicts=d['conflicts'])), RULE, datetime.now(timezone.utc)))
                if d['decision'] != 'merge' or d['pair'][0] != 'raw' or d['pair'][5] != 'imdb':
                    continue
                asin, name, source, ordinal, nconst, role = (d['pair'][1], d['pair'][2], d['pair'][3],
                                                             d['pair'][4], d['pair'][6], d['evidence']['role'])
                imdb_person = person_id_for_imdb(nconst)
                raw_person = tentative_person_id(source, asin, role, name, ordinal)
                conn.execute("INSERT INTO person(person_id,canonical_name,status) VALUES (%s,%s,'active') "
                             "ON CONFLICT(person_id) DO UPDATE SET canonical_name=excluded.canonical_name",
                             (imdb_person, by_nconst[nconst]['name']))
                conn.execute('''INSERT INTO person_alias(person_id,raw_name,normalized_candidate,source_record_id)
                    SELECT %s,%s,%s,%s WHERE NOT EXISTS (SELECT 1 FROM person_alias
                    WHERE person_id=%s AND raw_name=%s AND source_record_id=%s)''',
                    (imdb_person, name, d['evidence']['normalized_name'], source,
                     imdb_person, name, source))
                movie_id = product_works.get(asin)
                if movie_id:
                    credit_id = uuid5(NAMESPACE_URL, f'{movie_id}:{imdb_person}:{role}')
                    conn.execute('''INSERT INTO movie_person(credit_id,movie_id,person_id,role,raw_credit,
                        billing_order,source_record_id,starring_basis) VALUES (%s,%s,%s,%s,%s,NULL,%s,NULL)
                        ON CONFLICT(credit_id) DO UPDATE SET source_record_id=excluded.source_record_id''',
                        (credit_id, movie_id, imdb_person, role, name, source))
                conn.execute("UPDATE person SET status='merged' WHERE person_id=%s", (raw_person,))
                conn.execute('UPDATE merge_mapping SET active=false WHERE from_entity=%s AND active', (raw_person,))
                conn.execute('''INSERT INTO merge_mapping(entity_type,from_entity,to_entity,decision_id,kind,rule_version)
                    SELECT 'person',%s,%s,%s,'promotion',%s WHERE NOT EXISTS (SELECT 1 FROM merge_mapping mm
                    WHERE mm.from_entity=%s AND mm.to_entity=%s AND mm.kind='promotion' AND mm.decision_id=%s)''',
                    (raw_person, imdb_person, decision_id, RULE, raw_person, imdb_person, decision_id))
                report['mappings'] += 1
                report['merged'].append(dict(asin=asin, name=name, nconst=nconst, role=role))
            # Remove raw entities superseded by the per-occurrence id scheme (e.g. the
            # pre-ordinal generation): they may only carry inactive history events and
            # no credits; their decisions remain in merge_decision as history.
            known_ids = [person_id_for_imdb(n) for n in by_nconst] + [
                tentative_person_id(item['source_record_id'], item['asin'], item['role'],
                                    item['name'], item['ordinal'])
                for item in occurrences]
            removed = conn.execute('''WITH gone AS (
                DELETE FROM person p WHERE p.person_id <> ALL(%s) AND NOT EXISTS
                  (SELECT 1 FROM person_alias pa WHERE pa.person_id=p.person_id) AND NOT EXISTS
                  (SELECT 1 FROM movie_person mp WHERE mp.person_id=p.person_id) AND NOT EXISTS
                  (SELECT 1 FROM merge_mapping mm WHERE mm.from_entity=p.person_id AND mm.active) AND NOT EXISTS
                  (SELECT 1 FROM merge_mapping mm WHERE mm.to_entity=p.person_id)
                RETURNING p.person_id), erased AS (
                DELETE FROM merge_mapping mm USING gone g WHERE mm.from_entity=g.person_id
                RETURNING 1)
                SELECT count(*) FROM gone''', (known_ids,)).fetchone()[0]
            # Deterministic current-mapping rebuild for persons (mirrors the movie one):
            # history events stay, the latest promotion per merged raw entity is active.
            conn.execute("UPDATE merge_mapping SET active=false WHERE entity_type='person'")
            conn.execute('''UPDATE merge_mapping mm SET active=true
                WHERE mm.entity_type='person' AND mm.kind IN ('promotion','cross_product')
                  AND mm.from_entity IN (SELECT person_id FROM person WHERE status='merged')
                  AND mm.mapping_id = (SELECT x.mapping_id FROM merge_mapping x
                    WHERE x.entity_type='person' AND x.kind IN ('promotion','cross_product')
                      AND x.from_entity=mm.from_entity
                    ORDER BY x.mapping_id DESC LIMIT 1)''')
            report['stale_v1_entities_removed'] = removed
            person_count_after = conn.execute('SELECT count(*) FROM person').fetchone()[0]
            statuses = conn.execute('SELECT status,count(*) FROM person GROUP BY status ORDER BY status').fetchall()
            history = dict(active_mappings=conn.execute("SELECT count(*) FROM merge_mapping WHERE active AND entity_type='person'").fetchone()[0],
                           multi_active=conn.execute('''SELECT count(*) FROM (SELECT from_entity FROM merge_mapping
                               WHERE active GROUP BY from_entity HAVING count(*)>1) x''').fetchone()[0],
                           stale_v1_entities_removed_cumulative=removed)
            conn.execute('''UPDATE etl_run SET status='success',finished_at=%s,counters=%s
                WHERE run_id=%s''', (datetime.now(timezone.utc), json.dumps(dict(
                merged_count=len(report['merged']),
                implementation_version=IMPLEMENTATION_VERSION,
                orchestrator_run_id=os.environ.get('ETL_ORCHESTRATOR_RUN_ID'))), run_id))
    report.update(dict(run_id=str(run_id), database=database,
        implementation_version=IMPLEMENTATION_VERSION,
        started_at=started.isoformat(), finished_at=datetime.now(timezone.utc).isoformat(),
        status='success', generated_at=datetime.now(timezone.utc).isoformat(),
        decisions={key: sum(1 for d in decisions if d['decision'] == key)
                   for key in ('merge', 'needs_review', 'no_merge')},
        raw_imdb_pairs=sum(1 for d in decisions if d['pair'][0] == 'raw' and d['pair'][5] == 'imdb'),
        raw_raw_pairs=sum(1 for d in decisions if d['pair'][0] == 'raw' and d['pair'][5] == 'raw'),
        imdb_imdb_pairs=sum(1 for d in decisions if d['pair'][0] == 'imdb'),
        unresolved_count=len(report['unresolved']), merged_count=len(report['merged']),
        person_counts=dict(before=person_count_before, after=person_count_after, by_status=dict(statuses)),
        history=history,
        examples=dict(merge=[dict(pair=[str(p) for p in d['pair']], evidence=d['evidence'])
                             for d in decisions if d['decision'] == 'merge'][:5],
                      no_merge=[dict(pair=[str(p) for p in d['pair']], evidence=d['evidence'])
                                for d in decisions if d['decision'] == 'no_merge'][:5])))
    out_dir = Path('data/pilot/reference') if database == 'etl' else Path(f'data/reports/{database}')
    if os.environ.get('ETL_REPORT_SUBDIR'):
        out_dir = out_dir / os.environ['ETL_REPORT_SUBDIR']
    out_dir.mkdir(parents=True, exist_ok=True)
    output = out_dir / 'person_merge_report.json'
    if database == 'etl':
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
    (out_dir / f'person_merge_report_{run_id}.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
    print(json.dumps({k: report[k] for k in ('decisions', 'raw_imdb_pairs', 'raw_raw_pairs',
                                             'imdb_imdb_pairs', 'unresolved_count', 'merged_count',
                                             'person_counts', 'history')}, ensure_ascii=False, default=str))


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', default='etl')
    args = parser.parse_args()
    run(args.database)
