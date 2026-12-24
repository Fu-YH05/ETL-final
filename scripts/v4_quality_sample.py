"""Deterministic V4 candidate quality sample for manual review."""
import csv
import json
import os
import random
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from psycopg import connect

from etl.local_db import dsn

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(os.environ.get('V4_QUALITY_OUT', ROOT / '.tmp/v4-quality-sample.csv'))
SEED = 20261224


def main():
    with connect(dsn('etl', allow_override=False), autocommit=True) as conn:
        rows = conn.execute('''
            SELECT asin, tier, classification, entity_match_status, tconst, movie_id,
                   imdb_title, imdb_year, raw_reviews, valid_reviews,
                   candidate_titles, candidate_tconsts, evidence
            FROM v4_candidate.product_classification
            WHERE tier IN ('A', 'B', 'C')
            ORDER BY tier, asin
        ''').fetchall()
    by_tier = {'A': [], 'B': [], 'C': []}
    for row in rows:
        by_tier[row[1]].append(row)
    rng = random.Random(SEED)
    sample = list(by_tier['A'])
    sample += rng.sample(by_tier['B'], 200)
    sample += rng.sample(by_tier['C'], 50)
    asins = [row[0] for row in sample]
    with connect(dsn('etl', allow_override=False), autocommit=True) as conn:
        reviews = conn.execute('''
            SELECT asin::text, summary, left(review_text, 900) AS review_text,
                   score::text, helpful_votes
            FROM (
                SELECT rr.asin::text, rr.summary, rr.review_text, rr.score, rr.helpful_votes,
                       row_number() OVER (PARTITION BY rr.asin
                                          ORDER BY rr.helpful_votes DESC NULLS LAST,
                                                   rr.score DESC NULLS LAST,
                                                   rr.record_no) AS rn
                FROM raw_review rr
                WHERE rr.asin=ANY(%s::char(10)[]) AND rr.review_text IS NOT NULL
            ) ranked
            WHERE rn <= 2
            ORDER BY asin, rn
        ''', (asins,)).fetchall()
    by_asin = {}
    for asin, summary, text, score, helpful in reviews:
        by_asin.setdefault(asin, []).append((summary, text, score, helpful))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow([
            'asin', 'tier', 'classification', 'entity_match_status', 'tconst', 'movie_id',
            'imdb_title', 'imdb_year', 'raw_reviews', 'valid_reviews',
            'candidate_titles', 'candidate_tconsts', 'evidence',
            'review_1_summary', 'review_1_text', 'review_1_score',
            'review_2_summary', 'review_2_text', 'review_2_score',
        ])
        for row in sample:
            (asin, tier, classification, status, tconst, movie_id, title, year,
             raw_reviews, valid_reviews, candidate_titles, candidate_tconsts, evidence) = row
            pair = by_asin.get(asin, [])
            first = pair[0] if pair else ('', '', '', '')
            second = pair[1] if len(pair) > 1 else ('', '', '', '')
            writer.writerow([
                asin, tier, classification, status, tconst or '', movie_id or '',
                title or '', year or '', raw_reviews, valid_reviews,
                json.dumps(candidate_titles, ensure_ascii=False),
                json.dumps(candidate_tconsts, ensure_ascii=False),
                json.dumps(evidence, ensure_ascii=False),
                first[0] or '', first[1] or '', first[2] or '',
                second[0] or '', second[1] or '', second[2] or '',
            ])
    print(json.dumps(dict(
        seed=SEED, sample={'A': 40, 'B': 200, 'C': 50}, total=len(sample),
        output=str(OUT), asins_with_two_reviews=sum(1 for a in asins if len(by_asin.get(a, [])) >= 2),
    ), ensure_ascii=False))


if __name__ == '__main__':
    main()
