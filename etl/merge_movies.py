"""Three-tier movie merge with unique-top evidence and undo support (v2).

v2 changes from movie-merge-v1:
- auto-merge requires BOTH products to uniquely select the SAME top IMDb tconst
  (no tied tops, no additional shared candidates); multi-candidate ambiguity demotes
  to needs_review instead of merging on an arbitrary shared id;
- executed merges and promotions are recorded in merge_mapping (from -> to, kind,
  active) so a decision that later changes can be undone by relinking products to
  their tentative entities; old decisions stay in merge_decision as history;
- all writes run in one transaction: an interruption leaves no partial merge.
"""
import json
import os
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

from .fault import GuardedConnection
from .local_db import dsn
from .product_movie import PRODUCT_MOVIE_UPSERT
from .report_io import write_report

RULE = 'movie-merge-v2'
IMPLEMENTATION_VERSION = 'compact-006'
MIN_CANDIDATE_SCORE = 0.5   # IMDb candidate must clear this to count as work evidence
AUTO_MERGE_MIN = 0.6        # unique shared top + this score both sides -> merge
TENTATIVE_CONFIDENCE = 0.3  # product_movie confidence for unconfirmed work identities


def norm_title(value):
    value = value or ''
    value = re.sub(r'\[[^]]*(?:vhs|dvd|blu-ray|bluray|video|hd-dvd)[^]]*\]', ' ', value, flags=re.I)
    value = re.sub(r'\([^)]*(?:edition|cut|unrated|widescreen|fullscreen|collector)[^)]*\)', ' ', value, flags=re.I)
    value = value.replace('&', ' and ')
    value = re.sub(r'[^a-z0-9]+', ' ', value.lower())
    return ' '.join(value.split())


def boxset_like(value):
    return bool(re.search(r'box\s*set|collection|multi[- ]?film|double feature|triple feature|quadrilogy|anthology',
                          value or '', re.I))


def title_years(value):
    return {int(m) for m in re.findall(r'(?<!\d)(?:19|20)\d{2}(?!\d)', value or '')}


def split_names(value):
    return {n for n in re.split(r'[,;/]', value or '') if n.strip()}


def movie_id_for_imdb(tconst):
    return uuid5(NAMESPACE_URL, f'imdb:{tconst}')


def tentative_movie_id(asin):
    return uuid5(NAMESPACE_URL, f'movie-product:{asin}')


def protected_link(conn, asin, movie_id):
    """A strong active link is prior evidence and must not be undone by a weak pair."""
    row = conn.execute('''
        SELECT pm.confidence, m.status
        FROM product_movie pm JOIN movie m ON m.movie_id=pm.movie_id
        WHERE pm.product_id=%s AND pm.movie_id=%s
    ''', (asin, movie_id)).fetchone()
    return bool(row and row[1] == 'active' and row[0] is not None and float(row[0]) >= 0.95)


def protection_split(conn, pair, canonical):
    protected = [asin for asin in pair if protected_link(conn, asin, canonical)]
    weak = [asin for asin in pair if asin not in protected]
    return protected, weak


def cluster_check(by_pair):
    """Pure transitivity check: a merge edge whose endpoint pair is no_merge would
    chain conflicting entities together; those merges are downgraded to needs_review.
    Mutates the affected decision dicts and returns (clusters, downgraded_pairs)."""
    merge_edges = {p for p, d in by_pair.items() if d['decision'] == 'merge'}
    no_merge_edges = {p for p, d in by_pair.items() if d['decision'] == 'no_merge'}
    adjacency = defaultdict(set)
    for (a, b) in merge_edges:
        adjacency[a].add(b); adjacency[b].add(a)
    seen = set(); clusters = []; downgraded = []
    for node in adjacency:
        if node in seen:
            continue
        stack = [node]; seen.add(node); cluster = set()
        while stack:
            cur = stack.pop(); cluster.add(cur)
            for nxt in adjacency[cur]:
                if nxt not in seen:
                    seen.add(nxt); stack.append(nxt)
        clusters.append(sorted(cluster))
    for cluster in clusters:
        # If the cluster contains a no_merge pair among its members, auto-merging
        # would chain conflicting entities together: downgrade every merge edge in it.
        has_conflict = any((a, b) in no_merge_edges or (b, a) in no_merge_edges
                           for a in cluster for b in cluster if a < b)
        if not has_conflict:
            continue
        for a in cluster:
            for b in cluster:
                if a < b and (a, b) in merge_edges:
                    d = by_pair[(a, b)]
                    d['decision'] = 'needs_review'
                    d['conflicts'].append('cluster_transitivity_conflict')
                    downgraded.append((a, b))
    return clusters, downgraded


def decide_pair(info_a, info_b, tops_a, tops_b, tconsts_a, tconsts_b, dir_a, dir_b):
    """Pure v2 decision for one product pair; returns decision, confidence, conflicts."""
    shared_top = tops_a & tops_b
    shared_all = tconsts_a & tconsts_b
    years_a = title_years(info_a['title'])
    years_b = title_years(info_b['title'])
    explicit_year_conflict = bool(years_a and years_b and not (years_a & years_b) and years_a != years_b)
    conflict = []
    if explicit_year_conflict:
        conflict.append('title_year_conflict')
    if tconsts_a and tconsts_b and not shared_all:
        conflict.append('different_imdb_work_ids')
    if dir_a and dir_b and not (dir_a & dir_b):
        conflict.append('disjoint_directors')
    if boxset_like(info_a['title']) != boxset_like(info_b['title']):
        conflict.append('boxset_vs_single')
    if len(shared_all) > 1:
        conflict.append('multiple_shared_candidates')
    if len(tops_a) > 1 or len(tops_b) > 1:
        conflict.append('tied_top_candidate')
    unique_top = len(tops_a) == 1 and len(tops_b) == 1 and tops_a == tops_b
    if unique_top and not conflict:
        score = min(info_a['top_score'], info_b['top_score'])
        decision = 'merge' if score >= AUTO_MERGE_MIN else 'needs_review'
        return decision, score, conflict
    if shared_all and not unique_top:
        return 'needs_review', min(info_a['top_score'], info_b['top_score']), conflict
    if explicit_year_conflict and not shared_all:
        return 'no_merge', 0.4, conflict
    return 'needs_review', 0.4, conflict


def run(database='etl'):
    import psycopg
    from psycopg.types.json import Jsonb
    run_id = uuid4()
    started = datetime.now(timezone.utc)
    with psycopg.connect(dsn(database), autocommit=True) as conn:
        products = conn.execute('''SELECT product_id,title_raw,product_release_date,product_release_precision,
            media_format,classification FROM product_edition WHERE title_raw IS NOT NULL ORDER BY product_id''').fetchall()
        candidates = conn.execute('''SELECT product_id,external_id,primary_title,start_year,score,decision_status,
            source_record_id FROM external_work_candidate WHERE external_source='imdb' AND score>=%s
            ORDER BY product_id,score DESC,external_id''', (MIN_CANDIDATE_SCORE,)).fetchall()
        assertions = conn.execute('''SELECT entity_id,field_name,raw_value,source_record_id FROM field_assertion
            WHERE entity_type='product' AND field_name IN ('director_raw','actors_raw')''').fetchall()
        movie_count_before = conn.execute('SELECT count(*) FROM movie').fetchone()[0]
        current_links = conn.execute('SELECT product_id,movie_id FROM product_movie ORDER BY product_id').fetchall()
    by_asin = {row[0]: dict(zip(('asin', 'title', 'release_date', 'release_precision', 'media', 'classification'), row)) for row in products}
    tconsts_by_asin = defaultdict(set)
    top_by_asin = defaultdict(set)
    score_by = defaultdict(dict)
    work_by_tconst = {}
    for asin, tconst, title, year, score, status, source in candidates:
        tconsts_by_asin[asin].add(tconst)
        score_by[asin][tconst] = score
        work_by_tconst.setdefault(tconst, dict(title=title, year=year, score=score, status=status, source=source))
    for asin, scores in score_by.items():
        best = max(scores.values())
        top_by_asin[asin] = {t for t, s in scores.items() if s == best}
    directors = defaultdict(set)
    for entity_id, field, raw, source in assertions:
        if field == 'director_raw':
            directors[entity_id] |= split_names(raw)

    pairs = {}
    # 1) Products sharing any IMDb work id: candidate generation.
    by_tconst = defaultdict(set)
    for asin, tconsts in tconsts_by_asin.items():
        for tconst in tconsts:
            by_tconst[tconst].add(asin)
    for tconst, asins in by_tconst.items():
        for a in asins:
            for b in asins:
                if a < b:
                    pairs[(a, b)] = dict(shared_tconst=tconst)
    # 2) Same normalized title across products (candidate generation only).
    by_title = defaultdict(set)
    for asin, info in by_asin.items():
        key = norm_title(info['title'])
        if key:
            by_title[key].add(asin)
    for key, asins in by_title.items():
        for a in asins:
            for b in asins:
                if a < b and (a, b) not in pairs:
                    pairs[(a, b)] = dict(shared_title=key)

    decisions = []
    for (a, b) in sorted(pairs):
        info_a, info_b = by_asin[a], by_asin[b]
        info_a = dict(info_a, top_score=min(score_by[a][t] for t in top_by_asin[a]) if top_by_asin[a] else 0.0)
        info_b = dict(info_b, top_score=min(score_by[b][t] for t in top_by_asin[b]) if top_by_asin[b] else 0.0)
        decision, confidence, conflict = decide_pair(info_a, info_b, top_by_asin[a], top_by_asin[b],
                                                     tconsts_by_asin[a], tconsts_by_asin[b],
                                                     directors[a], directors[b])
        evidence = dict(product_titles=[info_a['title'], info_b['title']],
                        shared_imdb_tconsts=sorted(tconsts_by_asin[a] & tconsts_by_asin[b]),
                        unique_top_tconsts=[sorted(top_by_asin[a]), sorted(top_by_asin[b])],
                        tconsts_a=sorted(tconsts_by_asin[a]), tconsts_b=sorted(tconsts_by_asin[b]),
                        title_years=[sorted(title_years(info_a['title'])), sorted(title_years(info_b['title']))],
                        directors=[sorted(directors[a]), sorted(directors[b])],
                        boxset=[boxset_like(info_a['title']), boxset_like(info_b['title'])],
                        media=[info_a['media'], info_b['media']])
        decisions.append(dict(pair=(a, b), decision=decision, confidence=confidence,
                              evidence=evidence, conflicts=conflict))

    by_pair = {d['pair']: d for d in decisions}
    clusters, downgraded = cluster_check(by_pair)

    link_of = dict(current_links)
    report = dict(rule_version=RULE, promotions=[], executed=[], demoted=[], protected=[], seeded=0,
                  already_unified=[], decision_rows=len(decisions))
    with psycopg.connect(dsn(database), autocommit=True) as conn:
        with conn.transaction():
            conn = GuardedConnection(conn)
            conn.execute("INSERT INTO etl_run(run_id,job_name,rule_version,status,started_at) "
                         "VALUES (%s,'merge_movies',%s,'running',%s)",
                         (run_id, RULE, started))
            for asin, info in by_asin.items():
                if asin in link_of:
                    continue
                conn.execute('''INSERT INTO movie(movie_id,canonical_title,status)
                    VALUES (%s,%s,'needs_review') ON CONFLICT(movie_id) DO NOTHING''',
                    (tentative_movie_id(asin), info['title']))
                conn.execute(PRODUCT_MOVIE_UPSERT,
                    (asin, tentative_movie_id(asin), TENTATIVE_CONFIDENCE,
                     Jsonb(dict(tentative_work_identity=True, basis='title_only_no_external_confirmation')), RULE))
                link_of[asin] = tentative_movie_id(asin)
                report['seeded'] += 1
            # Promotion merges: tentative identity superseded by an IMDb auto-link.
            # Backfill mapping rows for promotions already executed by movie-merge-v1.
            for asin in sorted(by_asin):
                links = conn.execute('''SELECT movie_id,confidence FROM product_movie
                    WHERE product_id=%s ORDER BY confidence DESC''', (asin,)).fetchall()
                tentative = tentative_movie_id(asin)
                confirmed = [row for row in links if row[0] != tentative]
                # A promotion exists only while the product still carries its tentative
                # link alongside a confirmed one; afterwards nothing to do.
                if tentative not in {row[0] for row in links} or not confirmed:
                    continue
                canonical, score = confirmed[0]
                if not conn.execute('SELECT 1 FROM movie WHERE movie_id=%s', (tentative,)).fetchone():
                    continue
                decision_id = uuid5(NAMESPACE_URL, f'{RULE}:promote:{asin}')
                conn.execute('''INSERT INTO merge_decision(decision_id,entity_type,entity_a,entity_b,decision,
                    confidence,evidence,rule_version,decided_at)
                    VALUES (%s,'movie',%s,%s,'merge',%s,%s,%s,%s)
                    ON CONFLICT(decision_id) DO UPDATE SET confidence=excluded.confidence,
                    evidence=excluded.evidence,rule_version=excluded.rule_version''',
                    (decision_id, tentative, canonical, score,
                     Jsonb(dict(promotion_via_imdb_auto_link=True, asin=asin,
                                tentative_title=by_asin[asin]['title'])), RULE, datetime.now(timezone.utc)))
                conn.execute('DELETE FROM product_movie WHERE product_id=%s AND movie_id=%s', (asin, tentative))
                conn.execute("UPDATE movie SET status='merged' WHERE movie_id=%s", (tentative,))
                # Current mapping: at most one active target per source entity; earlier events stay as history.
                conn.execute('UPDATE merge_mapping SET active=false WHERE from_entity=%s AND active', (tentative,))
                conn.execute('''INSERT INTO merge_mapping(entity_type,from_entity,to_entity,decision_id,kind,rule_version)
                    SELECT 'movie',%s,%s,%s,'promotion',%s WHERE NOT EXISTS (SELECT 1 FROM merge_mapping mm
                    WHERE mm.from_entity=%s AND mm.to_entity=%s AND mm.kind='promotion' AND mm.decision_id=%s)''',
                    (tentative, canonical, decision_id, RULE, tentative, canonical, decision_id))
                link_of[asin] = canonical
                report['promotions'].append(dict(asin=asin, from_entity=str(tentative),
                                                 to_entity=str(canonical), confidence=score))
            # Backfill cross_product mappings executed by movie-merge-v1.
            for decision_id, ea, eb, ev in conn.execute('''SELECT decision_id,entity_a,entity_b,evidence
                FROM merge_decision WHERE entity_type='movie' AND rule_version='movie-merge-v1'
                AND decision='merge' ''').fetchall():
                shared = (ev or {}).get('shared_imdb_tconsts') or []
                if len(shared) != 1:
                    continue
                canonical = movie_id_for_imdb(shared[0])
                for from_entity in (ea, eb):
                    if from_entity == canonical:
                        continue
                    conn.execute('''INSERT INTO merge_mapping(entity_type,from_entity,to_entity,decision_id,kind,rule_version)
                        SELECT 'movie',%s,%s,%s,'cross_product','movie-merge-v1'
                        WHERE NOT EXISTS (SELECT 1 FROM merge_mapping mm
                        WHERE mm.from_entity=%s AND mm.to_entity=%s AND mm.kind='cross_product' AND mm.decision_id=%s)''',
                        (from_entity, canonical, decision_id, from_entity, canonical, decision_id))
            entity_of = dict(conn.execute('SELECT product_id,movie_id FROM product_movie ORDER BY product_id').fetchall())
            for d in decisions:
                a, b = d['pair']
                shared_entity = entity_of.get(a) is not None and entity_of.get(a) == entity_of.get(b)
                if d['decision'] == 'merge' and shared_entity:
                    report['already_unified'].append([a, b])
                    continue
                decision_id = uuid5(NAMESPACE_URL, f'{RULE}:{a}:{b}')
                conn.execute('''INSERT INTO merge_decision(decision_id,entity_type,entity_a,entity_b,decision,
                    confidence,evidence,rule_version,decided_at)
                    VALUES (%s,'movie',%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT(decision_id) DO UPDATE SET decision=excluded.decision,
                    confidence=excluded.confidence,evidence=excluded.evidence,rule_version=excluded.rule_version''',
                    (decision_id, entity_of.get(a), entity_of.get(b), d['decision'], d['confidence'],
                     Jsonb(dict(**d['evidence'], conflicts=d['conflicts'])), RULE, datetime.now(timezone.utc)))
                if d['decision'] != 'merge' and shared_entity and entity_of[a] != tentative_movie_id(a):
                    old_canonical = entity_of[a]
                    protected_asins, weak_asins = protection_split(conn, (a, b), old_canonical)
                    for asin in protected_asins:
                        report['protected'].append(dict(
                            pair=[a, b], canonical=str(old_canonical), asin=asin,
                            conflicts=d['conflicts'], reason='existing_high_confidence_active_link'))
                    if not weak_asins:
                        continue
                    # Undo only the weak side of a previously executed merge. A strong
                    # active link on the other side must not be revoked by this pair.
                    for asin in weak_asins:
                        conn.execute('''INSERT INTO movie(movie_id,canonical_title,status)
                            VALUES (%s,%s,'needs_review') ON CONFLICT(movie_id) DO UPDATE SET status='needs_review' ''',
                            (tentative_movie_id(asin), by_asin[asin]['title']))
                        conn.execute(PRODUCT_MOVIE_UPSERT,
                            (asin, tentative_movie_id(asin), TENTATIVE_CONFIDENCE,
                             Jsonb(dict(tentative_work_identity=True, undo_of_merge=True,
                                        previous_canonical=str(old_canonical))), RULE))
                        conn.execute('DELETE FROM product_movie WHERE product_id=%s AND movie_id=%s',
                                     (asin, old_canonical))
                        entity_of[asin] = tentative_movie_id(asin)
                        conn.execute('''UPDATE merge_mapping SET active=false WHERE entity_type='movie'
                            AND from_entity=%s AND kind='promotion' ''',
                            (tentative_movie_id(asin),))
                    # Deactivate shared cross-product mappings only when no product
                    # still points at the old canonical. A protected side keeps it active.
                    if not conn.execute('SELECT 1 FROM product_movie WHERE movie_id=%s LIMIT 1',
                                        (old_canonical,)).fetchone():
                        conn.execute('''UPDATE merge_mapping SET active=false WHERE entity_type='movie'
                            AND to_entity=%s AND kind='cross_product' ''', (old_canonical,))
                    # One undo EVENT per restored weak entity; events are history, never active.
                    for asin in weak_asins:
                        conn.execute('''INSERT INTO merge_mapping(entity_type,from_entity,to_entity,decision_id,
                            kind,rule_version,active) SELECT 'movie',%s,%s,%s,'undo',%s,false
                            WHERE NOT EXISTS (SELECT 1 FROM merge_mapping mm
                            WHERE mm.from_entity=%s AND mm.to_entity=%s AND mm.kind='undo' AND mm.decision_id=%s)''',
                            (old_canonical, tentative_movie_id(asin), decision_id, RULE,
                             old_canonical, tentative_movie_id(asin), decision_id))
                    # The unlinked canonical is no longer an active Amazon work identity.
                    conn.execute('''UPDATE movie SET status='retired' WHERE movie_id=%s
                        AND NOT EXISTS (SELECT 1 FROM product_movie pm WHERE pm.movie_id=%s)''',
                        (old_canonical, old_canonical))
                    report['demoted'].append(dict(pair=[a, b], previous_canonical=str(old_canonical),
                                                  demoted_asins=weak_asins,
                                                  protected_asins=protected_asins,
                                                  conflicts=d['conflicts']))
                if d['decision'] == 'merge':
                    shared = d['evidence']['shared_imdb_tconsts']
                    if shared and len(shared) == 1:
                        canonical = movie_id_for_imdb(shared[0])
                        title = work_by_tconst[shared[0]]['title']
                    else:
                        canonical = entity_of[a]
                        title = by_asin[a]['title']
                    conn.execute("INSERT INTO movie(movie_id,canonical_title,status) VALUES (%s,%s,'active') "
                                 "ON CONFLICT(movie_id) DO UPDATE SET canonical_title=excluded.canonical_title,status='active'",
                                 (canonical, title))
                    executed_protected = []
                    for asin in (a, b):
                        old = entity_of[asin]
                        if old != canonical and protected_link(conn, asin, old):
                            executed_protected.append(asin)
                            report['protected'].append(dict(
                                pair=[a, b], canonical=str(old), target_canonical=str(canonical),
                                asin=asin,
                                conflicts=list(d.get('conflicts', [])) + ['cross_movie_high_confidence_conflict'],
                                reason='existing_high_confidence_active_link_different_movie'))
                            continue
                        conn.execute(PRODUCT_MOVIE_UPSERT,
                            (asin, canonical, d['confidence'], Jsonb(dict(**d['evidence'], conflicts=d['conflicts'],
                                shared_imdb_tconst=shared[0] if len(shared) == 1 else None)), RULE))
                        if old != canonical:
                            conn.execute('DELETE FROM product_movie WHERE product_id=%s AND movie_id=%s', (asin, old))
                            conn.execute("UPDATE movie SET status='merged' WHERE movie_id=%s", (old,))
                            conn.execute('UPDATE merge_mapping SET active=false WHERE from_entity=%s AND active', (old,))
                            conn.execute('''INSERT INTO merge_mapping(entity_type,from_entity,to_entity,decision_id,
                                kind,rule_version) SELECT 'movie',%s,%s,%s,'cross_product',%s
                                WHERE NOT EXISTS (SELECT 1 FROM merge_mapping mm
                                WHERE mm.from_entity=%s AND mm.to_entity=%s AND mm.kind='cross_product' AND mm.decision_id=%s)''',
                                (old, canonical, decision_id, RULE, old, canonical, decision_id))
                        entity_of[asin] = canonical
                    report['executed'].append(dict(pair=[a, b], movie_id=str(canonical),
                                                   shared_tconst=shared[0] if len(shared) == 1 else None,
                                                   protected_asins=executed_protected))
            # Tentative entities stay needs_review unless they carry a confirmed link.
            conn.execute('''UPDATE movie m SET status='needs_review' WHERE m.status='active'
                AND m.movie_id = ANY(%s) AND NOT EXISTS (SELECT 1 FROM product_movie pm
                WHERE pm.movie_id=m.movie_id AND pm.confidence>%s)''',
                ([tentative_movie_id(asin) for asin in by_asin], TENTATIVE_CONFIDENCE))
            # Normalize history to the current semantics: undo rows are events (never
            # active) and a partial demotion records only the weak restored entity.
            conn.execute("UPDATE merge_mapping SET active=false WHERE kind='undo'")
            backfill = conn.execute('''SELECT evidence->>'previous_canonical' AS c, movie_id
                FROM product_movie WHERE evidence->>'undo_of_merge'='true' ''').fetchall()
            by_canonical = defaultdict(list)
            for canonical_text, tentative in backfill:
                by_canonical[canonical_text].append(tentative)
            from uuid import UUID
            for canonical_text, tentatives in by_canonical.items():
                canonical = UUID(canonical_text)
                decision_row = conn.execute('''SELECT decision_id FROM merge_mapping
                    WHERE kind='undo' AND from_entity=%s LIMIT 1''', (canonical,)).fetchone()
                event_decision = decision_row[0] if decision_row else None
                for tentative in tentatives:
                    conn.execute('''INSERT INTO merge_mapping(entity_type,from_entity,to_entity,decision_id,
                        kind,rule_version,active) SELECT 'movie',%s,%s,%s,'undo',%s,false
                        WHERE NOT EXISTS (SELECT 1 FROM merge_mapping mm
                        WHERE mm.from_entity=%s AND mm.to_entity=%s AND mm.kind='undo')''',
                        (canonical, tentative, event_decision, RULE, canonical, tentative))
            # An active movie without any product link is an unlinked canonical: retire it.
            conn.execute('''UPDATE movie SET status='retired' WHERE status='active'
                AND NOT EXISTS (SELECT 1 FROM product_movie pm WHERE pm.movie_id=movie.movie_id)''')
            # Deterministic current-mapping rebuild: events stay as history; the active
            # row per merged source entity is rebuilt from the ground truth every run
            # (cross_product preferred over promotion; target must still carry links).
            conn.execute("UPDATE merge_mapping SET active=false WHERE entity_type='movie'")
            conn.execute('''UPDATE merge_mapping mm SET active=true
                WHERE mm.entity_type='movie' AND mm.kind IN ('promotion','cross_product')
                  AND mm.from_entity IN (SELECT movie_id FROM movie WHERE status='merged')
                  AND EXISTS (SELECT 1 FROM product_movie pm WHERE pm.movie_id=mm.to_entity)
                  AND mm.mapping_id = (SELECT x.mapping_id FROM merge_mapping x
                    WHERE x.entity_type='movie' AND x.kind IN ('promotion','cross_product')
                      AND x.from_entity=mm.from_entity
                      AND EXISTS (SELECT 1 FROM product_movie pm2 WHERE pm2.movie_id=x.to_entity)
                    ORDER BY (x.kind='cross_product') DESC, x.mapping_id DESC LIMIT 1)''')
            movie_count_after = conn.execute('SELECT count(*) FROM movie').fetchone()[0]
            counts = conn.execute('SELECT status,count(*) FROM movie GROUP BY status ORDER BY status').fetchall()
            linked = conn.execute('''SELECT count(DISTINCT pm.product_id) FROM product_movie pm
                JOIN product_edition pe ON pe.product_id=pm.product_id''').fetchone()[0]
            history = dict(undo_events=conn.execute("SELECT count(*) FROM merge_mapping WHERE kind='undo'").fetchone()[0],
                           retired_movies=conn.execute("SELECT count(*) FROM movie WHERE status='retired'").fetchone()[0],
                           active_mappings=conn.execute("SELECT count(*) FROM merge_mapping WHERE active AND entity_type='movie'").fetchone()[0],
                           multi_active=conn.execute('''SELECT count(*) FROM (SELECT from_entity FROM merge_mapping
                               WHERE active GROUP BY from_entity HAVING count(*)>1) x''').fetchone()[0],
                           merged_without_active=conn.execute('''SELECT count(*) FROM movie m WHERE m.status='merged'
                               AND NOT EXISTS (SELECT 1 FROM merge_mapping mm
                               WHERE mm.from_entity=m.movie_id AND mm.active)''').fetchone()[0])
            conn.execute('''UPDATE etl_run SET status='success',finished_at=%s,counters=%s
                WHERE run_id=%s''', (datetime.now(timezone.utc), json.dumps(dict(
                seeded=report['seeded'],
                promotion_count=len(report['promotions']),
                executed_count=len(report['executed']),
                demoted_count=len(report['demoted']),
                implementation_version=IMPLEMENTATION_VERSION,
                orchestrator_run_id=os.environ.get('ETL_ORCHESTRATOR_RUN_ID'))), run_id))
    report.update(dict(run_id=str(run_id), database=database,
        implementation_version=IMPLEMENTATION_VERSION,
        started_at=started.isoformat(), finished_at=datetime.now(timezone.utc).isoformat(),
        status='success', products_with_title=len(by_asin), candidate_pairs=len(decisions),
        decisions={key: sum(1 for d in decisions if d['decision'] == key)
                   for key in ('merge', 'needs_review', 'no_merge')},
        cluster_checks=dict(clusters=len(clusters), downgraded=[list(p) for p in downgraded]),
        promotion_count=len(report['promotions']), executed_count=len(report['executed']),
        demoted_count=len(report['demoted']),
        movie_counts=dict(before=movie_count_before, after=movie_count_after, by_status=dict(counts)),
        products_linked=linked, history=history,
        examples=dict(merge=[dict(pair=d['pair'], evidence=d['evidence']) for d in decisions if d['decision'] == 'merge'][:5],
                      no_merge=[dict(pair=d['pair'], evidence=d['evidence']) for d in decisions if d['decision'] == 'no_merge'][:5])))
    out_dir = Path('data/pilot/reference') if database == 'etl' else Path(f'data/reports/{database}')
    if os.environ.get('ETL_REPORT_SUBDIR'):
        out_dir = out_dir / os.environ['ETL_REPORT_SUBDIR']
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(report, ensure_ascii=False, indent=2, default=str)
    output = out_dir / 'movie_merge_report.json'
    if database == 'etl':
        write_report(output, payload)
    # Per-run evidence is never overwritten by later idempotent reruns.
    write_report(out_dir / f'movie_merge_report_{run_id}.json', payload)
    print(json.dumps({k: report[k] for k in ('products_with_title', 'seeded', 'candidate_pairs', 'decisions',
                                             'cluster_checks', 'promotion_count', 'executed_count',
                                             'demoted_count', 'movie_counts', 'products_linked', 'history')},
                     ensure_ascii=False, default=str))


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', default='etl')
    args = parser.parse_args()
    run(args.database)
