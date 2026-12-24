"""Cross-ASIN review-overlap experiment for the Top 100 untitled ASIN pilot."""
import csv
import hashlib
import json
import os
from collections import defaultdict
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from psycopg import connect

from etl.local_db import dsn

ROOT = Path(__file__).resolve().parents[1]
PILOT = ROOT / 'docs/evidence/coverage/2026-12-23/top100-pilot.csv'
OUT = Path(os.environ.get('CROSS_ASIN_OUT', ROOT / 'docs/evidence/analysis'))
JACCARD_THRESHOLD = 0.9
STRONG_CONTAINMENT = 0.5


def identity(row):
    asin, reviewer, text_hash, review_time, score = row
    if reviewer and text_hash:
        return hashlib.md5(
            f'{reviewer}|{text_hash}|{review_time}|{score}'.encode('utf-8')).hexdigest()
    return f'row:{asin}:{reviewer}:{text_hash}:{review_time}:{score}'


def load_reviews(conn, asins):
    rows = conn.execute('''
        SELECT asin::text, reviewer_id, text_norm_hash, review_time_unix, score::text
        FROM raw_review WHERE asin=ANY(%s::char(10)[])
    ''', (asins,)).fetchall()
    by_asin = defaultdict(set)
    text_by_asin = defaultdict(set)
    for asin, reviewer, text_hash, review_time, score in rows:
        by_asin[asin].add(identity((asin, reviewer, text_hash, review_time, score)))
        if text_hash:
            text_by_asin[asin].add(text_hash)
    return by_asin, text_by_asin


def components(asins, by_asin):
    adjacency = defaultdict(set)
    for index, left in enumerate(asins):
        for right in asins[index + 1:]:
            inter = len(by_asin[left] & by_asin[right])
            union = len(by_asin[left] | by_asin[right])
            if union and inter / union >= JACCARD_THRESHOLD:
                adjacency[left].add(right)
                adjacency[right].add(left)
    seen = set()
    groups = []
    for asin in asins:
        if asin in seen:
            continue
        stack = [asin]
        group = []
        seen.add(asin)
        while stack:
            current = stack.pop()
            group.append(current)
            for neighbor in adjacency[current]:
                if neighbor not in seen:
                    seen.add(neighbor)
                    stack.append(neighbor)
        groups.append(sorted(group))
    return groups, adjacency


def main():
    with PILOT.open(encoding='utf-8') as stream:
        pilot_rows = list(csv.DictReader(stream))
    asins = [row['asin'] for row in pilot_rows]
    raw_reviews = {row['asin']: int(row['raw_reviews']) for row in pilot_rows}
    with connect(dsn('etl', allow_override=False), autocommit=True) as conn:
        by_asin, text_by_asin = load_reviews(conn, asins)
        movie_rows = conn.execute('''
            SELECT pe.product_id::text, pm.movie_id::text, m.canonical_title
            FROM product_edition pe
            JOIN product_movie pm ON pm.product_id=pe.product_id
            JOIN movie m ON m.movie_id=pm.movie_id
            WHERE pe.classification='movie' AND m.status='active'
        ''').fetchall()
        movie_asins = [row[0] for row in movie_rows]
        movie_by_asin, _ = load_reviews(conn, movie_asins)
    movie_entities = defaultdict(set)
    movie_titles = {}
    movie_products = defaultdict(list)
    for asin, movie_id, title in movie_rows:
        movie_entities[movie_id] |= movie_by_asin.get(asin, set())
        movie_titles[movie_id] = title
        movie_products[movie_id].append(asin)

    pairs = []
    for index, left in enumerate(asins):
        for right in asins[index + 1:]:
            inter = len(by_asin[left] & by_asin[right])
            union = len(by_asin[left] | by_asin[right])
            if inter:
                pairs.append(dict(
                    asin_a=left, asin_b=right, shared_reviews=inter,
                    jaccard=inter / union if union else 0,
                    containment=inter / min(len(by_asin[left]), len(by_asin[right])),
                ))
    pairs.sort(key=lambda row: (-row['shared_reviews'], row['asin_a'], row['asin_b']))
    groups, _ = components(asins, by_asin)
    groups.sort(key=lambda group: (-len(group), group[0]))

    group_rows = []
    for number, group in enumerate(groups, 1):
        identities = set().union(*(by_asin[asin] for asin in group))
        raw = sum(raw_reviews[asin] for asin in group)
        hits = []
        for movie_id, movie_ids in movie_entities.items():
            inter = len(identities & movie_ids)
            if not inter:
                continue
            containment = inter / min(len(identities), len(movie_ids))
            if containment >= STRONG_CONTAINMENT:
                hits.append(dict(
                    movie_id=movie_id, title=movie_titles[movie_id],
                    shared_reviews=inter, containment=containment,
                    confirmed_products=len(movie_products[movie_id]),
                ))
        hits.sort(key=lambda row: (-row['containment'], -row['shared_reviews']))
        strong_movies = {hit['movie_id'] for hit in hits}
        matched = None
        new_unique = None
        if len(strong_movies) == 1:
            matched = hits[0]
            new_unique = len(identities - movie_entities[matched['movie_id']])
        group_rows.append(dict(
            group_id=number, size=len(group), asins=group,
            raw_reviews=raw, unique_reviews=len(identities),
            duplicate_reviews=raw - len(identities),
            strong_movie_entities=len(strong_movies),
            matched_movie=matched, strong_hits=hits,
            new_unique_reviews=new_unique,
        ))

    strong_groups = [row for row in group_rows if row['matched_movie']]
    high_pairs = [row for row in pairs if row['jaccard'] >= JACCARD_THRESHOLD]
    text_pairs = []
    for index, left in enumerate(asins):
        for right in asins[index + 1:]:
            inter = len(text_by_asin[left] & text_by_asin[right])
            union = len(text_by_asin[left] | text_by_asin[right])
            if inter:
                text_pairs.append(inter / union if union else 0)
    text_groups, _ = components(asins, text_by_asin)
    summary = dict(
        generated_at='2026-12-24',
        selection='Top 100 pending untitled ASIN pilot',
        asin_count=len(asins),
        raw_review_count=sum(raw_reviews.values()),
        unique_review_identities=len(set().union(*(by_asin[asin] for asin in asins))),
        unique_text_hashes=len(set().union(*(text_by_asin[asin] for asin in asins))),
        identity_rule='reviewer_id + text_norm_hash + review_time_unix + score (ASIN excluded)',
        positive_overlap_pairs=len(pairs),
        high_overlap_pairs=len(high_pairs),
        high_overlap_jaccard_threshold=JACCARD_THRESHOLD,
        overlap_components=len(groups),
        text_identity_positive_overlap_pairs=len(text_pairs),
        text_identity_high_overlap_pairs=sum(
            1 for value in text_pairs if value >= JACCARD_THRESHOLD),
        text_identity_overlap_components=len(text_groups),
        strong_matched_groups=len(strong_groups),
        strong_matched_asins=sum(row['size'] for row in strong_groups),
        strong_matched_movies=len({row['matched_movie']['movie_id'] for row in strong_groups}),
        strong_matched_raw_reviews=sum(row['raw_reviews'] for row in strong_groups),
        strong_matched_unique_reviews=sum(row['unique_reviews'] for row in strong_groups),
        strong_matched_duplicate_reviews=sum(row['duplicate_reviews'] for row in strong_groups),
        new_unique_reviews_from_matches=sum(row['new_unique_reviews'] or 0 for row in strong_groups),
        no_strong_match_asins=len(asins) - sum(row['size'] for row in strong_groups),
        groups=group_rows,
        top_pairs=pairs[:20],
    )
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / 'cross-asin-overlap-2026-12-24.json').write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    with (OUT / 'cross-asin-overlap-2026-12-24-pairs.csv').open(
            'w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(pairs[0]) if pairs else [])
        writer.writeheader()
        writer.writerows(pairs)
    with (OUT / 'cross-asin-overlap-2026-12-24-groups.csv').open(
            'w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=[
            'group_id', 'size', 'asins', 'raw_reviews', 'unique_reviews',
            'duplicate_reviews', 'strong_movie_entities', 'matched_movie_id',
            'matched_title', 'matched_containment', 'new_unique_reviews',
        ])
        writer.writeheader()
        for row in group_rows:
            matched = row['matched_movie'] or {}
            writer.writerow({
                'group_id': row['group_id'], 'size': row['size'],
                'asins': '|'.join(row['asins']), 'raw_reviews': row['raw_reviews'],
                'unique_reviews': row['unique_reviews'],
                'duplicate_reviews': row['duplicate_reviews'],
                'strong_movie_entities': row['strong_movie_entities'],
                'matched_movie_id': matched.get('movie_id', ''),
                'matched_title': matched.get('title', ''),
                'matched_containment': matched.get('containment', ''),
                'new_unique_reviews': row['new_unique_reviews'] if row['new_unique_reviews'] is not None else '',
            })
    print(json.dumps({key: summary[key] for key in (
        'asin_count', 'raw_review_count', 'unique_review_identities',
        'unique_text_hashes', 'positive_overlap_pairs', 'high_overlap_pairs',
        'overlap_components', 'strong_matched_groups', 'strong_matched_asins',
        'strong_matched_movies', 'strong_matched_raw_reviews',
        'strong_matched_unique_reviews', 'strong_matched_duplicate_reviews',
        'new_unique_reviews_from_matches', 'no_strong_match_asins')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
