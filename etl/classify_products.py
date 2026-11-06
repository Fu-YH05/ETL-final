r"""Product page classification (任务 3：电影页面筛选).

Classifies every product that carries a title:

- confirmed work link to an active movie entity -> titleType from title.basics
  (movie/video/tvMovie/short -> 'movie'; tvSeries/tvMiniSeries/tvEpisode -> 'series')
- no external confirmation -> deterministic title heuristics
  (physical video formats -> 'movie', season/series markers -> 'series',
  music/book markers -> 'non_movie', otherwise explicit 'pending' with reason)

Products without a title keep classification='pending' with reason
'untitled_not_inspected'.  Writes product_edition.classification +
classification_evidence (JSON: rule, signals, title_type).  Idempotent and
transactional; no network access.
"""
import gzip
import json
import re
from collections import Counter

import psycopg
from psycopg.types.json import Jsonb

from .local_db import dsn

RULE = 'classify-v1'
BASICS = 'data/external/title.basics.tsv.gz'

VIDEO_RE = re.compile(r'\b(vhs|dvd|blu-?ray|video|laserdisc|4k\s+uhd)\b', re.I)
SERIES_RE = re.compile(r'\b(season|series|episode|complete\s+collection)\b', re.I)
MUSIC_RE = re.compile(r'\b(cd|album|soundtrack|audio\s+cd|vinyl)\b', re.I)
BOOK_RE = re.compile(r'\b(book|novel|paperback|hardcover|audio\s+book)\b', re.I)


def title_types_for(tconsts):
    wanted = set(tconsts)
    found = {}
    with gzip.open(BASICS, 'rt', encoding='utf-8', errors='replace') as stream:
        header = stream.readline().strip('\n').split('\t')
        tconst_idx, type_idx = header.index('tconst'), header.index('titleType')
        for line in stream:
            parts = line.rstrip('\n').split('\t')
            if len(parts) > type_idx and parts[tconst_idx] in wanted:
                found[parts[tconst_idx]] = parts[type_idx]
                if len(found) == len(wanted):
                    break
    return found


MOVIE_TYPES = {'movie', 'video', 'tvMovie', 'short', 'videoGame', 'tvSpecial'}
SERIES_TYPES = {'tvSeries', 'tvMiniSeries', 'tvEpisode'}


def classify_title(title):
    signals = []
    if VIDEO_RE.search(title):
        signals.append('video_format')
    if SERIES_RE.search(title):
        signals.append('series_marker')
    if MUSIC_RE.search(title):
        signals.append('music_marker')
    if BOOK_RE.search(title):
        signals.append('book_marker')
    if 'series_marker' in signals and 'video_format' not in signals:
        return 'series', signals
    if 'music_marker' in signals or 'book_marker' in signals:
        return 'non_movie', signals
    if 'video_format' in signals:
        return 'movie', signals
    return 'pending', signals


def run(database='etl'):
    with psycopg.connect(dsn(database), autocommit=True) as conn:
        with conn.transaction():
            # Confirmed works: active movie entity + selected IMDb tconst.
            confirmed = conn.execute('''SELECT DISTINCT fs.entity_id, fs.final_value
                FROM field_selection fs WHERE fs.field_name='imdb_tconst'
                AND fs.valid_to IS NULL AND fs.final_value IS NOT NULL''').fetchall()
            types = title_types_for([row[1] for row in confirmed])
            by_movie = {row[0]: types.get(row[1]) for row in confirmed}

            titles = conn.execute('''SELECT product_id, title_raw FROM product_edition
                WHERE title_raw IS NOT NULL''').fetchall()
            classified = Counter()
            evidence = {}
            for product_id, title in titles:
                link = conn.execute('''SELECT pm.movie_id, m.status FROM product_movie pm
                    JOIN movie m ON m.movie_id=pm.movie_id
                    WHERE pm.product_id=%s LIMIT 1''', (product_id,)).fetchone()
                if link and link[1] == 'active' and by_movie.get(link[0]):
                    title_type = by_movie[link[0]]
                    cls = 'movie' if title_type in MOVIE_TYPES else (
                        'series' if title_type in SERIES_TYPES else 'pending')
                    evidence[product_id] = dict(rule=RULE, basis='confirmed_imdb_link',
                                                title_type=title_type)
                else:
                    cls, signals = classify_title(title)
                    evidence[product_id] = dict(rule=RULE,
                                                basis='title_heuristics_no_external_confirmation',
                                                signals=signals)
                classified[cls] += 1
                conn.execute('''UPDATE product_edition SET classification=%s,
                    classification_evidence=%s, missing_reason=NULL WHERE product_id=%s''',
                    (cls, Jsonb(evidence[product_id]), product_id))
            # Everything else stays explicitly pending with a reason.
            conn.execute('''UPDATE product_edition SET classification='pending',
                classification_evidence=%s, missing_reason='untitled_not_inspected'
                WHERE title_raw IS NULL AND (classification IS NULL OR classification<>'pending')''',
                (Jsonb(dict(rule=RULE, basis='untitled_not_inspected')),))
            total = conn.execute('SELECT count(*) FROM product_edition').fetchone()[0]
    report = dict(rule_version=RULE, titled=len(titles), total=total,
                  distribution=dict(classified), counts_ok=sum(classified.values()) == len(titles))
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == '__main__':
    import argparse
    import sys
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', default='etl')
    args = parser.parse_args()
    sys.exit(run(args.database))
