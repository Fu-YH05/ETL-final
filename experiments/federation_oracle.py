"""Independent PostgreSQL-only oracle for the six federation workloads.

Recomputes the expected rows directly from raw movie/credit/genre/review
tables.  This deliberately does not import warehouse.federation query
implementations, so it can catch cross-engine logic that merely agrees with
itself.  Run with the snapshot attached through Postgres('etl', snapshot).
"""
import argparse
from collections import defaultdict
from contextlib import closing
from decimal import Decimal, ROUND_HALF_UP
from itertools import combinations
from hashlib import sha256
import json
from math import log1p
from pathlib import Path

from psycopg.rows import dict_row
from warehouse.backends import Postgres

SNAPSHOT = 'bulk_release_v3'
ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / 'docs/evidence/federation/v3-local-2.json'
OUTPUT = ROOT / 'docs/evidence/federation/independent-oracle-20261224.json'
WORKLOAD = ROOT / 'config/federation_workload.json'
EXPECTED_CASE_IDS = ('adventure-pairs', 'adventure-triples', 'two-hop',
                      'similar-films', 'annual-trend', 'quality-pairs')
POPULAR_GROUPS = frozenset({
    ('postgres', 'baseline'), ('postgres', 'optimized'),
    ('spark', 'baseline'), ('spark', 'optimized'),
    ('neo4j', 'baseline'), ('neo4j', 'optimized'),
    ('federated', 'serial'), ('federated', 'parallel'),
})
FEDERATED_GROUPS = frozenset({('federated', 'serial'), ('federated', 'parallel')})
PINNED_PARAMETERS = {
    'adventure-pairs': {'start': None, 'end': None, 'genre': 'Adventure', 'size': 2, 'limit': 10},
    'adventure-triples': {'start': 2000, 'end': 2010, 'genre': 'Adventure', 'size': 3, 'limit': 10},
    'two-hop': {'actor': 'Tom Hanks', 'depth': 2, 'start': None, 'end': None, 'genre': '', 'limit': 10},
    'similar-films': {'seed': 'Letters From a Killer', 'limit': 10},
    'annual-trend': {'director': 'Steven Spielberg', 'start': None, 'end': None, 'genre': '', 'limit': 10},
    'quality-pairs': {'threshold': 1000, 'minimum': 40, 'start': None, 'end': None, 'genre': '', 'limit': 10},
}


def average_hundredths(score_sum, scored_count):
    if not scored_count:
        return None
    value = Decimal(score_sum) * 100 / (Decimal(scored_count) * 10)
    return int(value.quantize(Decimal('1'), rounding=ROUND_HALF_UP))


class Oracle:
    def __init__(self, pg):
        self.pg = pg
        self.movies = {}
        self.genres = defaultdict(set)
        self.actors = defaultdict(dict)
        self.directors = defaultdict(dict)
        self.filmography = defaultdict(set)
        self.stats = {}
        self.person_names = {}
        self._load()

    def rows(self, sql):
        with self.pg.conn.cursor(row_factory=dict_row) as cursor:
            cursor.execute(sql)
            return cursor.fetchall()

    def _load(self):
        for row in self.rows('SELECT movie_id, title, release_year FROM movie'):
            self.movies[row['movie_id']] = row
        for row in self.rows('SELECT movie_id, genre FROM genre'):
            self.genres[row['movie_id']].add(row['genre'])
        for row in self.rows('SELECT movie_id, person_id, person_name, role FROM credit'):
            mid, pid = row['movie_id'], row['person_id']
            self.person_names[pid] = row['person_name']
            if row['role'] in ('cast', 'starring'):
                old = self.actors[mid].get(pid)
                if old is not None and old != row['person_name']:
                    raise AssertionError(f'name conflict for actor {pid}: {old!r} vs {row["person_name"]!r}')
                self.actors[mid][pid] = row['person_name']
                self.filmography[pid].add(mid)
            elif row['role'] == 'director':
                self.directors[mid][pid] = row['person_name']
        for row in self.rows('''
            SELECT movie_id, count(*) AS review_count, count(score_tenths) AS scored_count,
                   coalesce(sum(score_tenths),0) AS score_sum,
                   sum(CASE WHEN score_tenths >= 40 THEN 1 ELSE 0 END) AS positive_count
            FROM review GROUP BY movie_id''',
        ):
            self.stats[row['movie_id']] = row

    def filtered_movies(self, p):
        start, end, genre = p.get('start'), p.get('end'), p.get('genre', '')
        out = set()
        for mid, movie in self.movies.items():
            year = movie['release_year']
            if start is not None and (year is None or year < start):
                continue
            if end is not None and (year is None or year > end):
                continue
            if genre and genre not in self.genres[mid]:
                continue
            out.add(mid)
        return out

    def metrics(self, keys):
        keys = set(keys)
        review_count = scored_count = score_sum = positive = 0
        for mid in keys:
            row = self.stats.get(mid)
            if row:
                review_count += row['review_count']
                scored_count += row['scored_count']
                score_sum += row['score_sum']
                positive += row['positive_count']
        return dict(movie_count=len(keys), review_count=review_count,
                    avg_score_hundredths=average_hundredths(score_sum, scored_count),
                    positive_pct=round(100 * positive / scored_count, 2) if scored_count else None)

    def popular_cast(self, p):
        totals = {}
        for mid in self.filtered_movies(p):
            people = self.actors.get(mid, {})
            stat = self.stats.get(mid, {})
            rc = stat.get('review_count', 0)
            sc = stat.get('scored_count', 0)
            ss = stat.get('score_sum', 0)
            for ids in combinations(sorted(people), p['size']):
                item = totals.setdefault(ids, dict(movie_count=0, review_count=0, scored_count=0, score_sum=0))
                item['movie_count'] += 1
                item['review_count'] += rc
                item['scored_count'] += sc
                item['score_sum'] += ss
        ranked = sorted(totals.items(), key=lambda kv: (-kv[1]['review_count'], -kv[1]['movie_count'], *kv[0]))[:p['limit']]
        out = []
        for ids, value in ranked:
            names = tuple(self.person_names[pid] for pid in ids)
            row = dict(person_a=ids[0], name_a=names[0], person_b=ids[1], name_b=names[1],
                       person_c=ids[2] if len(ids) == 3 else None,
                       name_c=names[2] if len(ids) == 3 else None,
                       movie_count=value['movie_count'], review_count=value['review_count'],
                       avg_score_hundredths=average_hundredths(value['score_sum'], value['scored_count']))
            out.append(row)
        return out

    def actor_network(self, p):
        adjacency = defaultdict(set)
        for people in self.actors.values():
            ids = set(people)
            for pid in ids:
                adjacency[pid].update(ids)
        roots = {pid for people in self.actors.values() for pid, name in people.items() if name == p['actor']}
        if len(roots) != 1:
            raise ValueError(f'actor must match one person: {p["actor"]!r} -> {roots}')
        frontier = set(roots)
        seen = set(frontier)
        for _ in range(p['depth']):
            nxt = set()
            for pid in frontier:
                nxt.update(adjacency.get(pid, ()))
            nxt -= seen
            seen |= nxt
            frontier = nxt
        selected = self.filtered_movies(p)
        out = []
        for pid in frontier:
            names = [people[pid] for people in self.actors.values() if pid in people]
            if not names:
                continue
            row = dict(person_id=pid, person_name=names[0], depth=p['depth'],
                       **self.metrics(self.filmography[pid] & selected))
            out.append(row)
        return sorted(out, key=lambda r: (-r['review_count'], r['person_id']))[:p['limit']]

    def director_trend(self, p):
        director_ids = {pid for people in self.directors.values() for pid, name in people.items() if name == p['director']}
        valid = self.filtered_movies(p)
        valid = {mid for mid in valid if self.movies[mid]['release_year'] is not None}
        pairs = set()
        for mid in valid:
            for did in self.directors.get(mid, {}):
                if did in director_ids:
                    for aid, aname in self.actors.get(mid, {}).items():
                        pairs.add((did, aid, aname, mid))
        if len({x[0] for x in pairs}) > 1:
            raise ValueError(f'director name is ambiguous: {p["director"]!r}')
        if not pairs:
            return []
        by_actor = defaultdict(set)
        names = {}
        for _, aid, aname, mid in pairs:
            by_actor[aid].add(mid)
            names[aid] = aname
        selected = sorted(by_actor, key=lambda pid: (-len(by_actor[pid]), pid))[:p['limit']]
        out = []
        for aid in selected:
            by_year = defaultdict(set)
            for mid in by_actor[aid]:
                by_year[self.movies[mid]['release_year']].add(mid)
            for year in sorted(by_year):
                row = dict(person_id=aid, person_name=names[aid], collaborations=len(by_actor[aid]),
                           release_year=year, **self.metrics(by_year[year]))
                out.append(row)
        return out

    def quality_network(self, p):
        qualified = {mid for mid, s in self.stats.items()
                     if s['review_count'] > p['threshold']
                     and s['score_sum'] > p['minimum'] * s['scored_count']}
        selected = qualified & self.filtered_movies(p)
        films_by_person = defaultdict(set)
        pair_movies = defaultdict(set)
        names = {}
        for mid in selected:
            people = self.actors.get(mid, {})
            for pid, name in people.items():
                films_by_person[pid].add(mid)
                names[pid] = name
            for a, b in combinations(sorted(people), 2):
                pair_movies[(a, b)].add(mid)
        out = []
        for (a, b), mids in sorted(pair_movies.items(), key=lambda kv: (-len(kv[1]), *kv[0]))[:p['limit']]:
            out.append(dict(person_a=a, name_a=names[a], films_a=len(films_by_person[a]),
                            person_b=b, name_b=names[b], films_b=len(films_by_person[b]),
                            movie_count=len(mids), qualified=len(selected)))
        return out

    def recommendation(self, p):
        matches = [mid for mid, m in self.movies.items()
                   if mid == p['seed'] or (m['title'] or '').lower() == p['seed'].lower()]
        if len(matches) != 1:
            raise ValueError(f'seed must match one movie: {p["seed"]!r} -> {matches}')
        seed = matches[0]
        seed_actors = set(self.actors.get(seed, {}))
        seed_directors = set(self.directors.get(seed, {}))
        candidates = {mid for mid in self.movies if mid != seed and
                      (seed_actors & set(self.actors.get(mid, {})) or
                       seed_directors & set(self.directors.get(mid, {})))}
        candidate_stats = [self.stats[mid] for mid in candidates if mid in self.stats]
        peak = log1p(max((s['review_count'] for s in candidate_stats), default=0)) or 1
        source_genres = self.genres.get(seed, set())
        out = []
        for mid in candidates:
            people = set(self.actors.get(mid, {}))
            shared = len(seed_actors & people)
            total = len(seed_actors) + len(people)
            same_director = bool(seed_directors & set(self.directors.get(mid, {})))
            candidate_genres = self.genres.get(mid, set())
            genre_similarity = len(source_genres & candidate_genres) / max(1, len(source_genres | candidate_genres))
            stats = self.stats.get(mid)
            review_count = stats['review_count'] if stats else 0
            avg = average_hundredths(stats['score_sum'], stats['scored_count']) if stats else None
            actor_similarity = shared / max(1, total - shared)
            score = (.35 * actor_similarity + .20 * same_director + .15 * genre_similarity
                     + .20 * ((avg or 0) / 500) + .10 * (log1p(review_count) / peak))
            out.append(dict(movie_id=mid, title=self.movies[mid]['title'],
                            release_year=self.movies[mid]['release_year'], shared=shared,
                            same_director=same_director, similarity=round(genre_similarity, 4),
                            review_count=review_count, avg_score_hundredths=avg,
                            recommendation=round(score, 6)))
        return sorted(out, key=lambda r: (-r['recommendation'], r['movie_id']))[:p['limit']]

    def run(self, query, p):
        return getattr(self, query)(p)


def expected_groups(query):
    return POPULAR_GROUPS if query == 'popular_cast' else FEDERATED_GROUPS


def validate_evidence(saved, workload, token, expected_by_case=None):
    """Validate the complete acceptance manifest before accepting row equality."""
    errors = []
    add = errors.append
    if not isinstance(saved, list):
        return ['evidence root must be a JSON list']
    if not isinstance(workload, list):
        return ['default workload must be a JSON list']
    if len(workload) != len(EXPECTED_CASE_IDS):
        add(f'default workload must contain {len(EXPECTED_CASE_IDS)} cases, got {len(workload)}')
    wl = {}
    for item in workload:
        if not isinstance(item, dict) or 'id' not in item:
            add('default workload contains an invalid case')
            continue
        if item['id'] in wl:
            add(f'duplicate workload id: {item["id"]}')
        wl[item['id']] = item
    if set(wl) != set(EXPECTED_CASE_IDS):
        add(f'workload ids differ from expected: missing={sorted(set(EXPECTED_CASE_IDS)-set(wl))}, unexpected={sorted(set(wl)-set(EXPECTED_CASE_IDS))}')
    if len(saved) != len(EXPECTED_CASE_IDS):
        add(f'evidence must contain {len(EXPECTED_CASE_IDS)} cases, got {len(saved)}')
    seen = {}
    for index, case in enumerate(saved):
        if not isinstance(case, dict):
            add(f'case #{index} is not an object')
            continue
        cid = case.get('id')
        if cid not in EXPECTED_CASE_IDS:
            add(f'unexpected case id: {cid!r}')
        if cid in seen:
            add(f'duplicate case id: {cid}')
            continue
        seen[cid] = case
        if case.get('snapshot') != SNAPSHOT:
            add(f'{cid}: snapshot mismatch: {case.get("snapshot")!r}')
        if not isinstance(token, str) or not token:
            add('database token is empty')
        elif case.get('token') != token:
            add(f'{cid}: token mismatch')
        if case.get('complete') is not True:
            add(f'{cid}: complete is not true')
        if case.get('consistent') is not True:
            add(f'{cid}: consistent is not true')
        expected_wl = wl.get(cid)
        query = case.get('query')
        if expected_wl is not None:
            if query != expected_wl.get('query'):
                add(f'{cid}: query does not match default workload')
            params = case.get('parameters')
            if not isinstance(params, dict):
                add(f'{cid}: parameters is not an object')
            else:
                for key, value in expected_wl.get('parameters', {}).items():
                    if params.get(key) != value:
                        add(f'{cid}: parameter {key} does not match default workload')
                if cid in PINNED_PARAMETERS and params != PINNED_PARAMETERS[cid]:
                    add(f'{cid}: full query parameters do not match pinned acceptance config')
        results = case.get('results')
        if not isinstance(results, list):
            add(f'{cid}: results is not a list')
            continue
        expected_ids = expected_groups(expected_wl.get('query') if expected_wl else query)
        actual_ids = []
        for result in results:
            if not isinstance(result, dict):
                add(f'{cid}: result group is not an object')
                continue
            key = (result.get('engine'), result.get('profile'))
            actual_ids.append(key)
            if key not in expected_ids:
                add(f'{cid}: unexpected result group {key}')
            rows = result.get('rows')
            if not isinstance(rows, list):
                add(f'{cid} {key}: missing rows: {result.get("error")}')
                continue
            if not rows:
                add(f'{cid} {key}: empty rows')
            if result.get('row_count') != len(rows):
                add(f'{cid} {key}: row_count mismatch')
            if result.get('error'):
                add(f'{cid} {key}: error field present')
            if expected_by_case is not None:
                if cid not in expected_by_case:
                    add(f'{cid}: no independent expected rows were computed')
                    continue
                expected = expected_by_case[cid]
                if rows != expected:
                    detail = None
                    for pos, (actual_row, expected_row) in enumerate(zip(rows, expected)):
                        if actual_row != expected_row:
                            detail = f'row {pos}'
                            break
                    if detail is None:
                        detail = f'lengths {len(rows)} != {len(expected)}'
                    add(f'{cid} {key}: independent oracle mismatch at {detail}')
        if len(actual_ids) != len(expected_ids):
            add(f'{cid}: expected {len(expected_ids)} result groups, got {len(actual_ids)}')
        if len(set(actual_ids)) != len(actual_ids):
            add(f'{cid}: duplicate result group identities')
        missing = expected_ids - set(actual_ids)
        if missing:
            add(f'{cid}: missing result groups {sorted(missing)}')
    missing_cases = set(EXPECTED_CASE_IDS) - set(seen)
    if missing_cases:
        add(f'missing cases: {sorted(missing_cases)}')
    return errors


def main(argv=None):
    parser = argparse.ArgumentParser(description='Independently recompute federation workload evidence')
    parser.add_argument('--evidence', type=Path, default=EVIDENCE)
    parser.add_argument('--output', type=Path, default=OUTPUT)
    args = parser.parse_args(argv)
    evidence_path = args.evidence.resolve()
    output_path = args.output.resolve()
    saved = json.loads(evidence_path.read_text(encoding='utf-8'))
    workload = json.loads(WORKLOAD.read_text(encoding='utf-8'))
    evidence_bytes = evidence_path.read_bytes()
    with closing(Postgres('etl', SNAPSHOT)) as pg:
        token = pg.metadata['token']
        errors = validate_evidence(saved, workload, token)
        expected_by_case = {}
        if not errors:
            oracle = Oracle(pg)
            for case in saved:
                expected_by_case[case['id']] = oracle.run(case['query'], case['parameters'])
            errors = validate_evidence(saved, workload, token, expected_by_case)
        report = dict(snapshot=SNAPSHOT, token=token,
                      method='PostgreSQL-only brute-force oracle from raw tables',
                      evidence=str(evidence_path.relative_to(ROOT)).replace('\\', '/') if evidence_path.is_relative_to(ROOT) else str(evidence_path),
                      evidence_sha256=sha256(evidence_bytes).hexdigest(), cases=[],
                      validation_errors=errors, all_passed=False)
        if not errors:
            for case in saved:
                expected = expected_by_case[case['id']]
                groups = []
                for result in case['results']:
                    actual = result['rows']
                    same = actual == expected
                    detail = None
                    if not same:
                        for pos, (actual_row, expected_row) in enumerate(zip(actual, expected)):
                            if actual_row != expected_row:
                                detail = dict(index=pos, actual=actual_row, expected=expected_row)
                                break
                        if detail is None:
                            detail = dict(actual_len=len(actual), expected_len=len(expected))
                    groups.append(dict(engine=result.get('engine'), profile=result.get('profile'),
                                       row_count=len(actual), passed=same, first_difference=detail))
                passed = bool(groups) and len(groups) == len(expected_groups(case['query'])) and all(g['passed'] for g in groups)
                report['cases'].append(dict(id=case['id'], query=case['query'], parameters=case['parameters'],
                                            expected_rows=len(expected), groups=groups, passed=passed))
        report['total_groups'] = sum(len(c['groups']) for c in report['cases'])
        report['passed_groups'] = sum(sum(1 for g in c['groups'] if g.get('passed')) for c in report['cases'])
        report['all_passed'] = (not errors and report['total_groups'] == 24
                                and report['passed_groups'] == 24 and all(c['passed'] for c in report['cases']))
    output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(dict(output=str(output_path), all_passed=report['all_passed'],
                          passed_groups=report['passed_groups'], total_groups=report['total_groups'],
                          validation_errors=errors,
                          cases=[(c['id'], c['passed'], c['expected_rows']) for c in report['cases']]),
                     ensure_ascii=False))
    raise SystemExit(0 if report['all_passed'] else 1)


if __name__ == '__main__':
    main()