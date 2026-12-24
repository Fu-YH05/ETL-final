r"""Product page classification (任务 3：电影页面筛选).

Classification rules (classify-v2):

- `movie` ONLY with reliable external confirmation: a current IMDb tconst
  selection whose title.basics titleType is in MOVIE_TYPES below.
- `series` with confirmation (tvSeries/tvMiniSeries/tvEpisode) OR a title-level
  series marker (season/series/episode wording).
- `non_movie` with music/book markers, or a confirmed non-movie titleType
  (videoGame etc.).
- Media-carrier words (DVD/VHS/Blu-ray/video) are recorded as signals but can
  NEVER produce a classification on their own (作业明确禁止仅凭载体词判电影).
- Everything else stays `pending` with an explicit reason.

Every product row gets classification + classification_evidence (rule, basis,
signals, title_type).  Idempotent and transactional; no network access.
"""
import gzip
import json
import re
from collections import Counter

import psycopg
from psycopg.types.json import Jsonb

from .local_db import dsn

RULE = 'classify-v2'
BASICS = 'data/external/title.basics.tsv.gz'

VIDEO_RE = re.compile(r'\b(vhs|dvd|blu-?ray|video|laserdisc|4k\s+uhd)\b', re.I)
SERIES_RE = re.compile(r'\b(season|series|episode|complete\s+collection)\b', re.I)
MUSIC_RE = re.compile(r'\b(cd|album|soundtrack|audio\s+cd|vinyl)\b', re.I)
BOOK_RE = re.compile(r'\b(book|novel|paperback|hardcover|audio\s+book)\b', re.I)

# 作业口径：短篇/电视电影/特辑属于电影类影像作品；电子游戏不是电影。
MOVIE_TYPES = {'movie', 'video', 'tvMovie', 'short', 'tvSpecial'}
SERIES_TYPES = {'tvSeries', 'tvMiniSeries', 'tvEpisode'}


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


def classify_title(title):
    """Pure heuristic part: signals only, never a `movie` verdict."""
    signals = []
    if VIDEO_RE.search(title):
        signals.append('video_format')
    if SERIES_RE.search(title):
        signals.append('series_marker')
    if MUSIC_RE.search(title):
        signals.append('music_marker')
    if BOOK_RE.search(title):
        signals.append('book_marker')
    if 'series_marker' in signals:
        return 'series', signals
    if 'music_marker' in signals or 'book_marker' in signals:
        return 'non_movie', signals
    return 'pending', signals


def confirmed_class(title_type):
    if title_type in MOVIE_TYPES:
        return 'movie'
    if title_type in SERIES_TYPES:
        return 'series'
    return 'non_movie'  # videoGame, audio, etc.


def confirmed_by_link(link):
    """Entity links may confirm product type only when they are not the
    movie-merge-v2 entity-merge rule. Classification and entity matching stay
    separate; a pending product linked to an active movie remains pending."""
    return bool(link and link[1] == 'active' and link[2] != 'movie-merge-v2')


def run(database='etl'):
    with psycopg.connect(dsn(database), autocommit=True) as conn:
        with conn.transaction():
            # Current IMDb tconst selections (final_value is a JSON-encoded string).
            confirmed = conn.execute('''SELECT DISTINCT fs.entity_id, fs.final_value
                FROM field_selection fs WHERE fs.field_name='imdb_tconst'
                AND fs.valid_to IS NULL AND fs.final_value IS NOT NULL''').fetchall()
            tconsts = []
            by_movie = {}
            for entity_id, raw in confirmed:
                try:
                    tconst = json.loads(raw) if raw.startswith('"') else raw
                except json.JSONDecodeError:
                    tconst = raw
                if tconst:
                    tconsts.append(tconst)
                    # field_selection.entity_id is text; product_movie.movie_id is uuid.
                    by_movie[str(entity_id)] = tconst
            types = title_types_for(tconsts)

            titles = conn.execute('''SELECT product_id, title_raw FROM product_edition
                WHERE title_raw IS NOT NULL
                  AND classification_evidence->>'enrichment_rule' IS DISTINCT FROM 'amazon-catalog-imdb-v1' ''').fetchall()
            classified = Counter()
            confirmed_count = Counter()
            for product_id, title in titles:
                link = conn.execute('''SELECT pm.movie_id, m.status, pm.rule_version FROM product_movie pm
                    JOIN movie m ON m.movie_id=pm.movie_id
                    WHERE pm.product_id=%s
                    ORDER BY pm.confidence DESC, pm.movie_id LIMIT 1''', (product_id,)).fetchone()
                evidence = dict(rule=RULE)
                if confirmed_by_link(link) and by_movie.get(str(link[0])) \
                        and types.get(by_movie[str(link[0])]):
                    title_type = types[by_movie[str(link[0])]]
                    cls = confirmed_class(title_type)
                    evidence.update(basis='confirmed_imdb_link', title_type=title_type)
                    confirmed_count[cls] += 1
                else:
                    cls, signals = classify_title(title)
                    evidence.update(basis='title_heuristics_no_external_confirmation',
                                    signals=signals)
                classified[cls] += 1
                conn.execute('''UPDATE product_edition SET classification=%s,
                    classification_evidence=%s, missing_reason=NULL WHERE product_id=%s''',
                    (cls, Jsonb(evidence), product_id))
            # Every remaining row (untitled) gets explicit pending evidence.
            conn.execute('''UPDATE product_edition SET classification='pending',
                classification_evidence=%s, missing_reason='untitled_not_inspected'
                WHERE classification_evidence IS NULL''',
                (Jsonb(dict(rule=RULE, basis='untitled_not_inspected')),))
            total = conn.execute('SELECT count(*) FROM product_edition').fetchone()[0]
            without_evidence = conn.execute('''SELECT count(*) FROM product_edition
                WHERE classification_evidence IS NULL''').fetchone()[0]
    report = dict(rule_version=RULE, titled=len(titles), total=total,
                  distribution=dict(classified),
                  confirmed_by_imdb=dict(confirmed_count),
                  rows_without_evidence=without_evidence,
                  counts_ok=sum(classified.values()) == len(titles))
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == '__main__':
    import argparse
    import sys
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', default='etl')
    args = parser.parse_args()
    sys.exit(run(args.database))
