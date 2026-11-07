"""Build a 20-pair calibration set from candidates NOT in the formal evaluation sheets.

The formal 200 pairs (movie_pairs_v1.csv / person_pairs_v1.csv) stay untouched for
independent annotation.  This script re-derives the same candidate pools, removes
any pair already shipped in the formal sheets, then stratified-samples 10 movie
and 10 person pairs for calibration (freezing the labelling guideline).

Output columns deliberately exclude system_score / features / candidate_rank so
the annotator never sees the system's confidence during calibration either.

    python -m tools.build_calibration_set
"""
import csv
import gzip
import hashlib
import json
import random
import re
from collections import defaultdict
from pathlib import Path

from etl.build_evaluation_sets import split_names
from etl.match_imdb_candidates import norm, variants, integer, ALLOWED_TYPES

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'data/evaluation'
SEED = 'calibration-v1'


def _id(*parts):
    return hashlib.sha256(':'.join(parts).encode()).hexdigest()[:16]


def movie_pool(products):
    """Re-derive every movie candidate pair (no truncation) — mirrors
    etl.build_evaluation_sets.build up to the truncation step."""
    variant_map = defaultdict(set)
    product_map = {item['asin']: item for item in products}
    for item in products:
        for value in variants(item['title']):
            variant_map[value].add(item['asin'])
    work_matches = defaultdict(dict)
    works = {}
    with gzip.open(ROOT / 'data/external/title.basics.tsv.gz', 'rt',
                   encoding='utf-8', errors='replace', newline='') as stream:
        for row in csv.DictReader(stream, delimiter='\t'):
            if row['titleType'] not in ALLOWED_TYPES:
                continue
            primary, original = norm(row['primaryTitle']), norm(row['originalTitle'])
            asins = variant_map.get(primary, set()) | variant_map.get(original, set())
            if not asins:
                continue
            works[row['tconst']] = dict(tconst=row['tconst'], work_type=row['titleType'],
                primary_title=row['primaryTitle'], original_title=row['originalTitle'],
                start_year=integer(row['startYear']))
            for asin in asins:
                basis = []
                product_variants = variants(product_map[asin]['title'])
                if primary in product_variants:
                    basis.append('primary_exact')
                if original in product_variants:
                    basis.append('original_exact')
                work_matches[asin][row['tconst']] = basis
    rows = []
    for asin, matches in work_matches.items():
        product = product_map[asin]
        years = {int(v) for v in re.findall(r'(?<!\d)(?:19|20)\d{2}(?!\d)', product['title'])}
        scored = []
        for tconst, bases in matches.items():
            work = works[tconst]
            explicit = bool(years and work['start_year'] in years)
            score = (0.55 if 'primary_exact' in bases else 0.50) + 0.10
            score += 0.15 if explicit else 0
            scored.append((min(score, 1), tconst, bases, explicit))
        scored.sort(key=lambda v: (-v[0], v[1]))
        for rank, (score, tconst, bases, explicit) in enumerate(scored, 1):
            work = works[tconst]
            rows.append(dict(evaluation_id=_id('movie', asin, tconst), asin=asin,
                amazon_title=product['title'], candidate_tconst=tconst,
                candidate_title=work['primary_title'], candidate_year=work['start_year'] or '',
                candidate_type=work['work_type'], candidate_rank=rank,
                basis=bases, explicit_year=explicit, product_years=years))
    return rows


def person_pool(products):
    """Re-derive every person candidate pair (no truncation)."""
    raw_people = []
    targets = defaultdict(list)
    surname_targets = defaultdict(set)
    for product in products:
        for role, values in (('director', split_names(product['director_raw'])),
                             ('cast', split_names(product['actors_raw']))):
            for raw_name in values:
                key = norm(raw_name)
                if not key:
                    continue
                item = dict(asin=product['asin'], role=role, raw_name=raw_name, key=key)
                raw_people.append(item)
                targets[key].append(item)
                surname_targets[key.split()[-1]].add(key)
    exact = defaultdict(list)
    hard = {}
    with gzip.open(ROOT / 'data/external/name.basics.tsv.gz', 'rt',
                   encoding='utf-8', errors='replace', newline='') as stream:
        for row in csv.DictReader(stream, delimiter='\t'):
            key = norm(row['primaryName'])
            if key in targets:
                exact[key].append((row['nconst'], row['primaryName']))
            tokens = key.split()
            if not tokens or tokens[-1] not in surname_targets:
                continue
            for target in surname_targets[tokens[-1]]:
                if key == target:
                    continue
                rank = hashlib.sha256(f'{target}:{row["nconst"]}'.encode()).hexdigest()
                if target not in hard or rank < hard[target][0]:
                    hard[target] = (rank, row['nconst'], row['primaryName'])
    # roles observed per raw name (for the role-conflict stratum)
    roles_by_name = defaultdict(set)
    for item in raw_people:
        roles_by_name[item['key']].add(item['role'])
    rows = []
    for item in raw_people:
        alternatives = [(nconst, name, True) for nconst, name in exact.get(item['key'], [])]
        if item['key'] in hard:
            _r, nconst, name = hard[item['key']]
            alternatives.append((nconst, name, False))
        seen = set()
        for nconst, candidate_name, is_exact in alternatives:
            if nconst in seen:
                continue
            seen.add(nconst)
            rows.append(dict(evaluation_id=_id('person', item['asin'], item['role'],
                                               item['raw_name'], nconst),
                asin=item['asin'], role=item['role'], amazon_raw_name=item['raw_name'],
                candidate_nconst=nconst, candidate_name=candidate_name,
                exact=is_exact, multi_exact=len(exact.get(item['key'], [])) > 1,
                abbreviated=bool(re.search(r'\b[A-Za-z]\.?(?=\s|$)', item['raw_name'])),
                role_clash=len(roles_by_name[item['key']]) > 1))
    return rows


def pick(rows, key_fn, quota):
    """Greedy stratified sampling: fill each stratum's quota, spill over to the
    general pool when a stratum is short."""
    buckets = defaultdict(list)
    for row in rows:
        buckets[key_fn(row)].append(row)
    chosen, used = [], set()
    for stratum, need in quota:
        pool = sorted(buckets.get(stratum, []), key=lambda r: r['evaluation_id'])
        take = pool[:need]
        chosen.extend((stratum, r) for r in take)
        used.update(r['evaluation_id'] for r in take)
    short = sum(n for _s, n in quota) - len(chosen)
    if short > 0:
        rest = sorted((r for r in rows if r['evaluation_id'] not in used),
                      key=lambda r: r['evaluation_id'])
        chosen.extend(('spillover', r) for r in rest[:short])
    return chosen


def movie_stratum(row):
    # Reality of the leftover pool: no product titles carry a year, and the
    # formal sheets already took every rank-1 work candidate.  What remains is
    # mostly title collisions against TV episodes / shorts — ideal not_match
    # teaching material — plus a residue of genuine work-level candidates.
    title_l = row['amazon_title'].lower()
    if re.search(r'collection|complete series|gift ?set|box ?set|double feature|triple feature|\bpack\b', title_l):
        return 'boxset_or_bundle'
    t = row['candidate_type']
    if t in ('movie', 'tvMovie'):
        if 'primary_exact' in row['basis']:
            return 'clear_same_work'
        return 'work_like_fuzzy'
    if t in ('tvEpisode', 'tvSeries', 'tvMiniSeries'):
        return 'type_conflict_episode'
    if not row['candidate_year']:
        return 'thin_evidence'
    return 'type_conflict_short_video'


def person_stratum(row):
    if row['role_clash']:
        return 'role_conflict'
    if row['exact'] and row['multi_exact']:
        return 'same_name_disambiguation'
    if not row['exact']:
        return 'surname_only_negative'
    if row['abbreviated']:
        return 'abbreviated_credit'
    return 'exact_name_context_match'


def main():
    products = json.loads((OUT / 'evaluation_products_v1.json').read_text(encoding='utf-8'))
    shipped = set()
    for name in ('movie_pairs_v1.csv', 'person_pairs_v1.csv'):
        with (OUT / name).open(encoding='utf-8-sig') as stream:
            shipped.update(r['evaluation_id'] for r in csv.DictReader(stream))
    rng = random.Random(SEED)  # noqa: F841 — deterministic order via evaluation_id sort

    movies = [r for r in movie_pool(products) if r['evaluation_id'] not in shipped]
    persons = [r for r in person_pool(products) if r['evaluation_id'] not in shipped]

    movie_quota = [('clear_same_work', 3), ('type_conflict_episode', 3),
                   ('type_conflict_short_video', 2), ('boxset_or_bundle', 1),
                   ('thin_evidence', 1)]
    person_quota = [('exact_name_context_match', 3), ('surname_only_negative', 3),
                    ('abbreviated_credit', 2), ('role_conflict', 1),
                    ('same_name_disambiguation', 1)]

    movie_pick = pick(movies, movie_stratum, movie_quota)
    person_pick = pick(persons, person_stratum, person_quota)

    def write(name, picked, fields):
        with (OUT / name).open('w', newline='', encoding='utf-8-sig') as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            for stratum, row in picked:
                out = {k: row.get(k, '') for k in fields}
                out['calibration_stratum'] = stratum
                out['gold_label'] = ''
                out['annotation_rationale'] = ''
                writer.writerow(out)

    write('calibration_movie_v1.csv', movie_pick,
          ['evaluation_id', 'asin', 'amazon_title', 'candidate_tconst', 'candidate_title',
           'candidate_year', 'candidate_type', 'calibration_stratum', 'gold_label',
           'annotation_rationale'])
    write('calibration_person_v1.csv', person_pick,
          ['evaluation_id', 'asin', 'role', 'amazon_raw_name', 'candidate_nconst',
           'candidate_name', 'calibration_stratum', 'gold_label', 'annotation_rationale'])

    manifest = dict(rule_version=SEED,
        purpose='calibration only — excluded from the formal 200-pair evaluation',
        formal_pairs_excluded=len(shipped), movie_pairs=len(movie_pick),
        person_pairs=len(person_pick),
        movie_strata={s: sum(1 for st, _r in movie_pick if st == s) for s, _n in movie_quota},
        person_strata={s: sum(1 for st, _r in person_pick if st == s) for s, _n in person_quota},
        note='system_score / candidate_rank / features are intentionally omitted')
    (OUT / 'calibration_manifest_v1.json').write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
