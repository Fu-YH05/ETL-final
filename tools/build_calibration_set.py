"""Build a 20-pair calibration set from products that never enter the formal evaluation.

Isolation contract (enforced by assertions at the end of build()):
  * calibration ASINs ∩ formal ASINs = ∅  (movies and persons combined)
  * calibration evaluation_id ∩ formal evaluation_id = ∅
  * exactly 10 movie + 10 person rows, evaluation_id unique within each sheet

The annotator-visible sheets deliberately omit system_score / candidate_rank /
features / calibration_stratum.  Stratum membership is written to a separate
audit file (calibration_strata_v1.json) that annotators must not open before
labelling — the stratum names themselves hint at the expected gold label.

    python -m tools.build_calibration_set
"""
import csv
import gzip
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

from etl.build_evaluation_sets import fast_product, split_names
from etl.match_imdb_candidates import norm, variants, integer, ALLOWED_TYPES

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'data/evaluation'
HTML = ROOT / '.reference/ETL-amazon-movies/data/crawled_html'
SEED = 'calibration-v1'
TARGET = 10
UNKNOWN = '\\N'  # IMDb's literal "missing value" marker


def _id(*parts):
    return hashlib.sha256(':'.join(parts).encode()).hexdigest()[:16]


def formal_asins():
    asins = set()
    for name in ('movie_pairs_v1.csv', 'person_pairs_v1.csv'):
        with (OUT / name).open(encoding='utf-8-sig') as stream:
            asins.update(row['asin'] for row in csv.DictReader(stream))
    return asins


def calibration_products():
    """Products from snapshots that are absent from the formal evaluation set.

    The 130 products behind movie_pairs_v1.csv / person_pairs_v1.csv are excluded
    wholesale, so no calibration pair can share a product (and therefore no
    annotator can infer another candidate's answer from the same page).
    """
    evaluation = {p['asin'] for p in json.loads(
        (OUT / 'evaluation_products_v1.json').read_text(encoding='utf-8'))}
    formal = formal_asins()
    eligible = sorted({p.stem for p in HTML.glob('*.html')} - evaluation - formal)
    products = []
    for asin in eligible:
        item = fast_product(HTML / f'{asin}.html')
        if item:
            products.append(item)
    return products


def movie_pool(products):
    """Every movie candidate pair for the given products (no truncation)."""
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
                primary_title=row['primaryTitle'], start_year=integer(row['startYear']))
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
    """Every person candidate pair for the given products (no truncation)."""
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
                item = dict(asin=product['asin'], amazon_title=product['title'],
                            role=role, raw_name=raw_name, key=key)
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
                exact[key].append((row['nconst'], row['primaryName'],
                                   row['primaryProfession'], row['birthYear']))
            tokens = key.split()
            if not tokens or tokens[-1] not in surname_targets:
                continue
            for target in surname_targets[tokens[-1]]:
                if key == target:
                    continue
                rank = hashlib.sha256(f'{target}:{row["nconst"]}'.encode()).hexdigest()
                if target not in hard or rank < hard[target][0]:
                    hard[target] = (rank, row['nconst'], row['primaryName'],
                                    row['primaryProfession'], row['birthYear'])
    roles_by_name = defaultdict(set)
    for item in raw_people:
        roles_by_name[item['key']].add(item['role'])
    rows = []
    for item in raw_people:
        alternatives = [(nconst, name, prof, born, True)
                        for nconst, name, prof, born in exact.get(item['key'], [])]
        if item['key'] in hard:
            _r, nconst, name, prof, born = hard[item['key']]
            alternatives.append((nconst, name, prof, born, False))
        seen = set()
        for nconst, candidate_name, prof, born, is_exact in alternatives:
            if nconst in seen:
                continue
            seen.add(nconst)
            rows.append(dict(evaluation_id=_id('person', item['asin'], item['role'],
                                               item['raw_name'], nconst),
                asin=item['asin'], amazon_title=item['amazon_title'], role=item['role'],
                amazon_raw_name=item['raw_name'],
                candidate_nconst=nconst, candidate_name=candidate_name,
                candidate_profession=prof, candidate_birth_year=born,
                exact=is_exact, multi_exact=len(exact.get(item['key'], [])) > 1,
                abbreviated=bool(re.search(r'\b[A-Za-z]\.?(?=\s|$)', item['raw_name'])),
                role_clash=len(roles_by_name[item['key']]) > 1))
    return rows


def pick(rows, key_fn, quota):
    """Greedy stratified sampling; spill over into a named stratum when a quota
    cannot be met so the audit record always sums to the target row count."""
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
        chosen.extend((f'spillover_{i + 1}', r) for i, r in enumerate(rest[:short]))
    return chosen


def movie_stratum(row):
    # The formal sheets already consumed most rank-1 work candidates, so the
    # remaining pool is dominated by title collisions against TV episodes / shorts
    # — useful not_match teaching material — plus genuine work-level candidates.
    title_l = row['amazon_title'].lower()
    if re.search(r'collection|complete series|gift ?set|box ?set|double feature|triple feature|\bpack\b', title_l):
        return 'boxset_or_bundle'
    t = row['candidate_type']
    if t in ('movie', 'tvMovie'):
        return 'clear_same_work' if 'primary_exact' in row['basis'] else 'work_like_fuzzy'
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


MOVIE_QUOTA = [('clear_same_work', 3), ('type_conflict_episode', 3),
               ('type_conflict_short_video', 2), ('boxset_or_bundle', 1),
               ('thin_evidence', 1)]
PERSON_QUOTA = [('exact_name_context_match', 3), ('surname_only_negative', 3),
                ('abbreviated_credit', 2), ('role_conflict', 1),
                ('same_name_disambiguation', 1)]

MOVIE_FIELDS = ['evaluation_id', 'asin', 'amazon_title', 'candidate_tconst',
                'candidate_title', 'candidate_year', 'candidate_type',
                'gold_label', 'annotator', 'annotation_rationale']
# amazon_title / profession / birth year are pure source evidence: the annotator
# cannot judge "same name == same person" without knowing which work the credit
# belongs to and roughly when the candidate was active.
PERSON_FIELDS = ['evaluation_id', 'asin', 'amazon_title', 'role', 'amazon_raw_name',
                 'candidate_nconst', 'candidate_name', 'candidate_profession',
                 'candidate_birth_year', 'gold_label', 'annotator',
                 'annotation_rationale']


def write_sheet(name, picked, fields):
    with (OUT / name).open('w', newline='', encoding='utf-8-sig') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for _stratum, row in picked:
            out = {k: row.get(k, '') for k in fields}
            # IMDb writes '\\N' for unknown; an empty cell is unambiguous.
            for key, value in out.items():
                if value == UNKNOWN:
                    out[key] = ''
            writer.writerow(out)


def assert_isolation(movie_pick, person_pick):
    formal_ids = set()
    formal_asins_set = set()
    for name in ('movie_pairs_v1.csv', 'person_pairs_v1.csv'):
        with (OUT / name).open(encoding='utf-8-sig') as stream:
            for row in csv.DictReader(stream):
                formal_ids.add(row['evaluation_id'])
                formal_asins_set.add(row['asin'])
    cal_ids = [r['evaluation_id'] for _s, r in movie_pick + person_pick]
    cal_asins = {r['asin'] for _s, r in movie_pick + person_pick}
    assert len(movie_pick) == TARGET, f'movie rows={len(movie_pick)}'
    assert len(person_pick) == TARGET, f'person rows={len(person_pick)}'
    assert len(cal_ids) == len(set(cal_ids)), 'duplicate evaluation_id within calibration'
    assert not (cal_asins & formal_asins_set), \
        f'calibration ASIN overlaps formal: {sorted(cal_asins & formal_asins_set)}'
    assert not (set(cal_ids) & formal_ids), \
        f'calibration pair overlaps formal: {sorted(set(cal_ids) & formal_ids)}'


def ensure_formal_person_evidence():
    """Give the formal person sheet the same source-evidence columns.

    The formal queue is annotated after calibration with the same guideline, so it
    must offer the same context (product title, IMDb profession, birth year).
    IMDb uses the literal '\\N' for unknown, which reads like a valid value in a
    spreadsheet — normalise it to an empty cell so nobody annotates against it.

    Returns (has_evidence, changed): has_evidence describes the sheet after this
    call (stable across reruns), changed says whether this run rewrote the file.
    """
    path = OUT / 'person_pairs_v1.csv'
    with path.open(encoding='utf-8-sig') as stream:
        reader = csv.DictReader(stream)
        fields = list(reader.fieldnames)
        rows = list(reader)
    evidence = ['amazon_title', 'candidate_profession', 'candidate_birth_year']
    changed = False
    if not set(evidence) <= set(fields):
        titles = {p['asin']: p['title'] for p in json.loads(
            (OUT / 'evaluation_products_v1.json').read_text(encoding='utf-8'))}
        needed = {row['candidate_nconst'] for row in rows}
        profile = {}
        with gzip.open(ROOT / 'data/external/name.basics.tsv.gz', 'rt',
                       encoding='utf-8', errors='replace', newline='') as stream:
            for rec in csv.DictReader(stream, delimiter='\t'):
                if rec['nconst'] in needed:
                    profile[rec['nconst']] = (rec['primaryProfession'], rec['birthYear'])
        for row in rows:
            row['amazon_title'] = titles.get(row['asin'], '')
            row['candidate_profession'], row['candidate_birth_year'] = \
                profile.get(row['candidate_nconst'], ('', ''))
        fields += evidence
        changed = True
    for row in rows:
        for column in evidence:
            if row.get(column) == UNKNOWN:
                row[column] = ''
                changed = True
    if changed:
        tmp = path.with_suffix('.csv.tmp')
        with tmp.open('w', newline='', encoding='utf-8-sig') as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
        tmp.replace(path)
    return True, changed


def main():
    products = calibration_products()
    movies = movie_pool(products)
    persons = person_pool(products)
    movie_pick = pick(movies, movie_stratum, MOVIE_QUOTA)
    person_pick = pick(persons, person_stratum, PERSON_QUOTA)
    assert_isolation(movie_pick, person_pick)

    write_sheet('calibration_movie_v1.csv', movie_pick, MOVIE_FIELDS)
    write_sheet('calibration_person_v1.csv', person_pick, PERSON_FIELDS)
    has_evidence, changed = ensure_formal_person_evidence()

    # Audit-only file: stratum names hint at the expected label, so this must
    # never be opened by the annotator before the sheets are frozen.
    strata = {'movie': {r['evaluation_id']: s for s, r in movie_pick},
              'person': {r['evaluation_id']: s for s, r in person_pick}}
    (OUT / 'calibration_strata_v1.json').write_text(
        json.dumps(strata, ensure_ascii=False, indent=2), encoding='utf-8')

    movie_counts = defaultdict(int)
    for s, _r in movie_pick:
        movie_counts[s] += 1
    person_counts = defaultdict(int)
    for s, _r in person_pick:
        person_counts[s] += 1

    manifest = dict(rule_version=SEED,
        purpose='calibration only — disjoint from the formal 200-pair evaluation',
        pool_products=len(products), pool_movie_candidates=len(movies),
        pool_person_candidates=len(persons),
        movie_pairs=len(movie_pick), person_pairs=len(person_pick),
        movie_strata=dict(sorted(movie_counts.items())),
        person_strata=dict(sorted(person_counts.items())),
        isolation=dict(formal_asins=len(formal_asins()),
                       calibration_asins=len({r['asin'] for _s, r in movie_pick + person_pick}),
                       asin_overlap=0, pair_id_overlap=0),
        annotator_visible_columns=dict(movie=MOVIE_FIELDS, person=PERSON_FIELDS),
        formal_person_sheet_has_source_evidence=has_evidence,
        formal_person_sheet_changed_this_run=changed,
        withheld_columns=['system_score', 'candidate_rank', 'features', 'calibration_stratum'],
        strata_audit_file='calibration_strata_v1.json (do not open before labelling)')
    (OUT / 'calibration_manifest_v1.json').write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
