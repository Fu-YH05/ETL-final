"""Offline only. Run with python -B -m experiments.external_catalog_validation all."""
import csv
import ctypes
import hashlib
import io
import json
import os
import re
import sys
from datetime import datetime, timezone
from collections import Counter, defaultdict
from uuid import NAMESPACE_URL, uuid5

from experiments.external_catalog_coverage import (
    ROOT, CATALOG_2006, CATALOG_2023, parse_2006, parse_2023, match_catalogs, write_products)
from experiments.external_catalog_selfcheck import load_products, work_people
from etl.scan_reviews_v2 import records, fields_from_lines, validate, decode_value, source_sha256

V3 = ROOT / 'data/warehouse-exchange/bulk_release_v3'
INPUT = ROOT / '.tmp/external_catalog_v2/new-title-products.csv'
OUT = ROOT / '.tmp/external_catalog_validation'


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def save(name, data):
    (OUT / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf8')


def reference():
    with (V3 / 'edition.jsonl').open(encoding='utf8') as stream:
        return {r['product_id']: (r['classification'], r['movie_id'])
                for r in map(json.loads, stream) if r['classification'] in ('movie', 'series')}


def backtest():
    # Pass only ASINs to the matcher. No snapshot title, class, year or ID.
    wanted = set(reference())
    snap, _, _ = parse_2006(CATALOG_2006, wanted)
    direct, parents, _ = parse_2023(CATALOG_2023, wanted)
    population = dict.fromkeys(wanted, dict(raw_reviews=0, valid_reviews=0))
    rows, _ = match_catalogs(population, wanted, snap, direct, parents)
    write_products(OUT, rows)
    evaluate()


def people():
    ids = {r['imdb_tconst'] for r in load_products(INPUT) if r['strict_status'] == 'unique_movie'}
    save('names.json', work_people(ids))


def tier(row, mentions):
    if row['strict_status'] == 'unique_movie':
        same = bool(row['unique_tconst_2006']) and row['unique_tconst_2006'] == row['unique_tconst_2023']
        return ('B', 'A', 'A+')[int(same) + int(mentions > 0)]
    if (row['status'] == 'unique_tv' and row['imdb_kind'] in ('tvSeries', 'tvMiniSeries')
            and len(row['candidate_tconsts']) == 1 and row['catalog_year_conflict'] == 'False'):
        return 'TV'
    return 'C'


def movie_id(tconst):
    return str(uuid5(NAMESPACE_URL, 'imdb:' + tconst))


def outcome(kind, expected, row):
    if not row:
        return 'no_title'
    if row['strict_status'] != 'unique_movie':
        return 'abstained'
    if kind == 'series':
        return 'tv_as_movie'
    return 'same_id' if movie_id(row['imdb_tconst']) == expected else 'different_id'


def evaluate():
    with (OUT / 'reference.csv').open('w', encoding='utf-8-sig', newline='') as fp:
        save('backtest.json', evaluate_predictions(csv.writer(fp)))


def evaluate_predictions(writer):
    ref = reference()
    predictions = {r['asin']: r for r in load_products(OUT / 'new-title-products.csv')}
    bulk = ROOT / 'data/reports/bulk'
    labels = {r['asin']: r for r in read(bulk / 'resolved.json')}
    with (ROOT / 'config/catalog_reviewed_products.csv').open(encoding='utf-8-sig') as fp:
        reviewed = {r['asin']: movie_id(r['tconst']) for r in csv.DictReader(fp) if r['tconst']}
    counts = defaultdict(Counter)
    writer.writerow(['asin', 'class', 'reference_basis', 'sources', 'prediction', 'outcome'])
    for a, (kind, expected) in sorted(ref.items()):
        row = predictions.get(a, {})
        result = outcome(kind, expected, row)
        history = labels.get(a)
        basis = 'other'
        if kind == 'movie' and reviewed.get(a) == expected and expected:
            basis = 'reviewed_catalog'
        elif history and history['decision'] == kind and (
                kind == 'series' or movie_id(history['work']['tconst']) == expected):
            basis = history['basis']
        for group in (kind, kind + '/' + basis):
            counts[group][result] += 1
            if row.get('status') == 'unique_movie':
                counts[group]['broad_movie'] += 1
            if row and tier(row, 0) == 'TV':
                counts[group]['tv_candidate'] += 1
        writer.writerow([a, kind, basis, row.get('sources'), row.get('strict_status'), result])
    for group, table in counts.items():
        predicted = table['same_id'] + table['different_id'] + table['tv_as_movie']
        total = predicted + table['no_title'] + table['abstained']
        table.update({'total': total, 'predicted_movie': predicted})
        if group.startswith('movie'):
            table['same_rate_predicted'] = table['same_id'] / predicted if predicted else None
            table['different_rate_predicted'] = table['different_id'] / predicted if predicted else None
            table['unmatched_rate'] = 1 - predicted / total
        else:
            covered = total - table['no_title']
            table['tv_as_movie_rate'] = predicted / total
            table['tv_as_movie_rate_covered'] = predicted / covered if covered else None
    summary = dict(snapshot=read(V3 / 'manifest.json')['token'],
                   shared_imdb=read(bulk / 'inputs.json')['imdb']['file_sha256'] ==
                   source_sha256(ROOT / 'data/external/title.basics.tsv.gz'),
                   reference='V3 labels share IMDb and some credit evidence. Agreement is not accuracy.',
                   counts=counts)
    return summary


def identity(fields, number):
    user = decode_value(fields[b'review/userId'])[0]
    text = decode_value(fields[b'review/text'])[0]
    timestamp = int(fields[b'review/time'])
    # Keep anonymous reviews independent as in review-dedup-v2.
    key = (user or ('missing', number), text.strip(' ').lower(), timestamp, float(fields[b'review/score']))
    digest = hashlib.sha256(repr(key).encode('utf8')).digest()[:16]
    return digest, text, timestamp


def scan(rows, base, names):
    source = ROOT / 'data/raw/movies.txt.gz'
    manifest = read(V3 / 'manifest.json')
    if source_sha256(source) != manifest['sources'][0]['sha256']:
        raise ValueError('Raw source differs from V3')
    wanted = {a.encode(): a for a in base | rows.keys()}
    patterns = {a: re.compile(r'(?<!\w)(?:' + '|'.join(map(re.escape, names[r['imdb_tconst']])) + r')(?!\w)')
                for a, r in rows.items() if r['strict_status'] == 'unique_movie'
                and names.get(r['imdb_tconst'])}
    seen, hits, first = Counter(), Counter(), {}
    unique = defaultdict(set)
    for n, _, _, lines in records(source):
        if n % 1000000 == 0:
            print('scanned', n, flush=True)
        a = wanted.get(lines[0].partition(b':')[2].strip())
        if not a:
            continue
        fields, errors = fields_from_lines(lines)
        validate(fields, errors)
        if errors:
            continue
        key, body, timestamp = identity(fields, n)
        seen[a] += 1
        first[a] = min(first.get(a, timestamp), timestamp)
        if key not in unique[a] and a in patterns and patterns[a].search(body.casefold()):
            hits[a] += 1
        unique[a].add(key)
    mismatches = [a for a, r in rows.items() if seen[a] != r['valid_reviews']]
    if mismatches or sum(seen[a] for a in base) != 664264:
        raise ValueError(('V3 review reconciliation failed', len(mismatches), sum(seen[a] for a in base)))
    return unique, hits, first, patterns


def reviews():
    rows = {r['asin']: r for r in load_products(INPUT)}
    ref = reference()
    base = {a for a, (kind, _) in ref.items() if kind == 'movie'}
    if set(rows) & ref.keys() or len(rows) != 60944:
        raise ValueError('Unexpected cohort')
    unique, hits, first, patterns = scan(rows, base, read(OUT / 'names.json'))
    baseline = set()
    logical = 0
    for a in base:
        ids = unique.pop(a, set())
        logical += len(ids)
        baseline.update(ids)
    summary = dict(v3_logical=logical, v3_identities=len(baseline), v3_valid=664264)
    groups = defaultdict(list)
    flagged = set()
    with (OUT / 'tiers.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['asin', 'tier', 'strict_status', 'unique_work_id', 'valid_reviews',
                         'logical_reviews', 'dual_same', 'has_names', 'mention_reviews',
                         'first_year', 'release_after_first_plus_one'])
        for a, r in rows.items():
            label = tier(r, hits[a])
            groups[label].append(a)
            year = datetime.fromtimestamp(first[a], timezone.utc).year if a in first else None
            late = bool(year and r['imdb_year'] and int(r['imdb_year']) > year + 1)
            if late:
                flagged.add(a)
            writer.writerow([a, label, r['strict_status'], r['imdb_tconst'], r['valid_reviews'],
                             len(unique[a]), bool(r['unique_tconst_2006']) and
                             r['unique_tconst_2006'] == r['unique_tconst_2023'],
                             a in patterns, hits[a], year, late])
    with (V3 / 'movie.jsonl').open(encoding='utf8') as stream:
        existing = {json.loads(line)['movie_id'] for line in stream}
    for label, parts in [('A+', ['A+']), ('A', ['A']), ('B', ['B']), ('C', ['C']), ('TV', ['TV']),
                         ('A+ and A', ['A+', 'A']), ('strict', ['A+', 'A', 'B']),
                         ('conservative', ['A+', 'A']), ('strict_conservative', ['A+', 'A', 'B']),
                         ('all', list(groups))]:
        subset = [a for part in parts for a in groups[part]
                  if not (label in ('conservative', 'strict_conservative') and a in flagged)]
        pool = set()
        for a in subset:
            pool.update(unique[a])
        works = {rows[a]['imdb_tconst'] for a in subset if rows[a]['imdb_tconst']}
        summary[label] = dict(products=len(subset), unique_work_ids=len(works),
                              new_movie_ids=sum(movie_id(t) not in existing for t in works)
                              if set(parts) <= {'A+', 'A', 'B'} else None,
                              valid=sum(rows[a]['valid_reviews'] for a in subset),
                              logical=sum(len(unique[a]) for a in subset),
                              identities=len(pool), new_identities=sum(k not in baseline for k in pool),
                              with_names=sum(a in patterns for a in subset),
                              with_mentions=sum(hits[a] > 0 for a in subset))
        del pool
    save('increments.json', summary)


def check_increments(summary, tiers, identities, base, existing):
    """Rebuild unions from per-ASIN sets, never by adding per-tier totals."""
    baseline = set().union(*(identities[a] for a in base))
    if (summary['v3_logical'] != sum(len(identities[a]) for a in base)
            or summary['v3_identities'] != len(baseline) or summary['v3_valid'] != 664264):
        raise ValueError('V3 baseline mismatch')
    labels = {'A+', 'A', 'B', 'C', 'TV'}
    groups = {label: {label} for label in labels}
    groups.update({'A+ and A': {'A+', 'A'}, 'strict': {'A+', 'A', 'B'},
                   'conservative': {'A+', 'A'}, 'strict_conservative': {'A+', 'A', 'B'},
                   'all': labels})
    for name, allowed in groups.items():
        selected = [r for r in tiers.values() if r['tier'] in allowed
                    and not (name.endswith('conservative') and r['release_after_first_plus_one'] == 'True')]
        works = {r['unique_work_id'] for r in selected if r['unique_work_id']}
        pool = set().union(*(identities[r['asin']] for r in selected))
        expected = dict(products=len(selected), unique_work_ids=len(works),
                        new_movie_ids=len({movie_id(t) for t in works} - existing)
                        if allowed <= {'A+', 'A', 'B'} else None,
                        valid=sum(int(r['valid_reviews']) for r in selected),
                        logical=sum(int(r['logical_reviews']) for r in selected),
                        identities=len(pool), new_identities=len(pool - baseline),
                        with_names=sum(r['has_names'] == 'True' for r in selected),
                        with_mentions=sum(int(r['mention_reviews']) > 0 for r in selected))
        if summary.get(name) != expected:
            raise ValueError('Increment mismatch: ' + name)


def check_backtest(back):
    buf = io.StringIO()
    if evaluate_predictions(csv.writer(buf)) != back:
        raise ValueError('Backtest mismatch')
    buf.seek(0)
    with (OUT / 'reference.csv').open(encoding='utf-8-sig', newline='') as fp:
        if list(csv.reader(buf)) != list(csv.reader(fp)):
            raise ValueError('Backtest reference mismatch')


def audit():
    (OUT / 'checks.json').unlink(missing_ok=True)
    manifest = read(V3 / 'manifest.json')
    for table in ('edition', 'movie', 'review'):
        if source_sha256(V3 / (table + '.jsonl')) != manifest['sha256'][table]:
            raise ValueError('Snapshot checksum mismatch: ' + table)
    summary = read(OUT / 'increments.json')
    back = read(OUT / 'backtest.json')
    if (back['snapshot'] != manifest['token'] or summary['v3_logical'] != manifest['counts']['review']
            or summary['v3_identities'] != 527446 or summary['all']['identities'] != 1176087):
        raise ValueError('Unexpected snapshot or review identity count')
    check_backtest(back)
    with (OUT / 'tiers.csv').open(encoding='utf-8-sig') as stream:
        rows = list(csv.DictReader(stream))
    tiers = {r['asin']: r for r in rows}
    candidates = load_products(INPUT)
    products = {r['asin']: r for r in candidates}
    if len(tiers) != len(rows) or len(products) != len(candidates) or len(products) != 60944:
        raise ValueError('Duplicate or missing ASIN')
    with (V3 / 'edition.jsonl').open(encoding='utf8') as stream:
        pending = {r['product_id'] for r in map(json.loads, stream) if r['classification'] == 'pending'}
    if tiers.keys() != products.keys() or not tiers.keys() <= pending:
        raise ValueError('Candidate scope differs from the pending cohort')
    base = {a for a, (kind, _) in reference().items() if kind == 'movie'}
    identities, hits, first, patterns = scan(products, base, read(OUT / 'names.json'))
    for a, r in tiers.items():
        p = products[a]
        year = datetime.fromtimestamp(first[a], timezone.utc).year if a in first else None
        flagged = bool(year and p['imdb_year'] and int(p['imdb_year']) > year + 1)
        dual = bool(p['unique_tconst_2006']) and p['unique_tconst_2006'] == p['unique_tconst_2023']
        if (r['tier'] != tier(p, hits[a]) or r['strict_status'] != p['strict_status']
                or r['unique_work_id'] != p['imdb_tconst'] or int(r['valid_reviews']) != p['valid_reviews']
                or int(r['logical_reviews']) != len(identities[a]) or int(r['mention_reviews']) != hits[a]
                or r['has_names'] != str(a in patterns) or r['dual_same'] != str(dual)
                or r['first_year'] != str(year or '') or r['release_after_first_plus_one'] != str(flagged)):
            raise ValueError('Tier evidence mismatch: ' + a)
    with (V3 / 'movie.jsonl').open(encoding='utf8') as stream:
        existing = {json.loads(line)['movie_id'] for line in stream}
    check_increments(summary, tiers, identities, base, existing)
    late = []
    for label in ('A+', 'A', 'B', 'C', 'TV'):
        subset = [r for r in tiers.values() if r['tier'] == label]
        for r in subset:
            if r['release_after_first_plus_one'] == 'True' and label in ('A+', 'A', 'B'):
                candidate = products[r['asin']]
                late.append([r['asin'], label, r['first_year'], candidate['imdb_year'],
                             candidate['imdb_tconst'], r['valid_reviews']])
    with (OUT / 'chronology-review.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['asin', 'tier', 'first_review_year', 'imdb_year', 'tconst', 'valid_reviews'])
        writer.writerows(late)
    save('checks.json', dict(snapshot=manifest['token'], verified_tables=['edition', 'movie', 'review'],
                             pending_checked=len(tiers), chronology_flags=Counter(r[1] for r in late),
                             input_sha256=source_sha256(INPUT), raw_rescan=True, backtest_checked=True,
                             identity_rule='offline-python-v1', increment_groups_checked=10))


if __name__ == '__main__':
    if os.name == 'nt':
        if not ctypes.windll.kernel32.SetPriorityClass(ctypes.c_void_p(-1), 0x4000):
            raise ctypes.WinError()
    OUT.mkdir(parents=True, exist_ok=True)
    tasks = (people, backtest, reviews, audit)
    if len(sys.argv) != 2 or sys.argv[1] not in ('all', *(t.__name__ for t in tasks)):
        raise SystemExit('Choose all, people, backtest, reviews or audit')
    for task in tasks:
        if sys.argv[1] in ('all', task.__name__):
            task()
            print(task.__name__, 'OK', flush=True)
