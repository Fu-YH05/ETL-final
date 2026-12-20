"""从归档离线重建上映日期证据、口径选择与质量指标。"""
import gzip
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

from . import PRECISIONS, RULE_VERSION
from .collect import load_batches
from .locations import resolve
from .normalize import normalize
from .select import select


def read_jsonl(path):
    opener = gzip.open if str(path).endswith('.gz') else open
    with opener(path, 'rt', encoding='utf-8') as handle:
        return [json.loads(line) for line in handle]


def tier(reviews):
    if reviews < 10:
        return '1-9'
    if reviews < 100:
        return '10-99'
    if reviews < 1000:
        return '100-999'
    return '1000+'


def summarize(events, selection, movies, reviews, imdb_years):
    precision = {}
    for event in events:
        current = precision.get(event['movie_id'])
        if current is None or PRECISIONS.index(event['date_precision']) < PRECISIONS.index(current):
            precision[event['movie_id']] = event['date_precision']
    rules = Counter(row['rule'] for row in selection if row['is_primary'] or row['rule'] == 'no_event')
    rules.pop('no_event', None)
    unmatched = sum(1 for row in selection if row['rule'] == 'no_event')
    counts = Counter(precision.values())
    total_reviews = sum(reviews.values())
    day_reviews = sum(count for movie_id, count in reviews.items() if precision.get(movie_id) == 'day')
    month_reviews = sum(count for movie_id, count in reviews.items()
                        if precision.get(movie_id) in ('day', 'month'))
    tiers = defaultdict(lambda: dict(movies=0, day=0, month=0, year=0, decade=0, none=0, reviews=0))
    for movie_id, count in reviews.items():
        bucket = tiers[tier(count)]
        bucket['movies'] += 1
        bucket['reviews'] += count
        bucket[precision.get(movie_id, 'none')] += 1
    primary = {row['movie_id']: row for row in selection if row['is_primary']}
    weekday = Counter()
    month = Counter()
    quarter = Counter()
    from datetime import date
    for movie_id, row in primary.items():
        if row['date_precision'] == 'day':
            weekday[date.fromisoformat(row['value']).isoweekday()] += 1
            month[int(row['value'][5:7])] += 1
            quarter[(int(row['value'][5:7]) - 1) // 3 + 1] += 1
        elif row['date_precision'] == 'month':
            month[int(row['value'][5:7])] += 1
            quarter[(int(row['value'][5:7]) - 1) // 3 + 1] += 1
    conflicts = Counter(row['conflict_type'] for row in primary.values())
    entity_match = Counter(row['entity_match_status'] for row in primary.values())
    grouped = defaultdict(dict)
    for row in selection:
        grouped[row['movie_id']][row['rule']] = row
    earlier_than_us = sum(1 for rules in grouped.values()
                          if 'us_release_day' in rules and 'earliest_known_day' in rules
                          and rules['earliest_known_day']['value'] < rules['us_release_day']['value'])
    return dict(
        movies=len(movies),
        movies_with_events=len({event['movie_id'] for event in events}),
        precision_movies={key: counts.get(key, 0) for key in PRECISIONS + ('other',)} | {'none': unmatched},
        selection_rules=dict(rules) | {'no_event': unmatched},
        reviews_total=total_reviews,
        review_weighted=dict(day=round(day_reviews / total_reviews, 4),
                             month_or_better=round(month_reviews / total_reviews, 4),
                             day_reviews=day_reviews, month_reviews=month_reviews),
        tiers={key: dict(value) for key, value in sorted(tiers.items())},
        weekday=dict(sorted(weekday.items())), month=dict(sorted(month.items())),
        quarter=dict(sorted(quarter.items())),
        conflicts=dict(conflicts), entity_match=dict(entity_match),
        us_release_with_earlier_day=earlier_than_us,
        weekday_total=sum(weekday.values()), month_total=sum(month.values()),
        quarter_total=sum(quarter.values()))


def resolve_canonical(events, year_of_tconst):
    """多实体映射时确定用于默认口径的实体：年份与 IMDb 一致优先，其次日精度语句多者，最后按 QID 排序。"""
    grouped = defaultdict(lambda: defaultdict(list))
    for event in events:
        grouped[event['tconst']][event['wikidata_qid']].append(event)
    result = {}
    for tconst, by_qid in grouped.items():
        if len(by_qid) < 2:
            continue
        year = year_of_tconst.get(tconst)
        scored = []
        for qid, group in by_qid.items():
            years = {event['release_year'] for event in group if event['release_year'] is not None}
            days = sum(1 for event in group if event['date_precision'] == 'day')
            scored.append((not (year in years), -days, -len(group), qid))
        result[tconst] = min(scored)[3]
    return result


def load_reference(exchange, reference=None):
    """读取电影年份与评论数：优先使用随证据归档的精简参考数据，便于干净检出后离线复算。"""
    if reference:
        payload = json.loads(gzip.open(reference, 'rt', encoding='utf-8').read())
        return payload['movies'], payload['reviews']
    exchange = Path(exchange)
    movies = {row['movie_id']: row['release_year'] for row in read_jsonl(exchange / 'movie.jsonl')}
    reviews = {row['movie_id']: row['review_count'] for row in read_jsonl(exchange / 'movie_stats.jsonl')}
    return movies, reviews


def export_reference(exchange, target):
    """从 v2 快照导出精简参考数据（电影年份 + 评论数），供离线重建与测试使用。"""
    movies, reviews = load_reference(exchange)
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    with gzip.GzipFile(target, 'wb', mtime=0) as handle:
        handle.write(json.dumps(dict(movies=movies, reviews=reviews), ensure_ascii=False).encode('utf-8'))
    return len(movies), len(reviews)


def build(archive, out, exchange, locations_cache, offline=False, reference=None):
    archive, out, exchange = Path(archive), Path(out), Path(exchange)
    out.mkdir(parents=True, exist_ok=True)
    batches = load_batches(archive)
    movies = json.loads(gzip.open(archive / 'movies.json.gz', 'rt', encoding='utf-8').read())
    events, raw = normalize(batches, movies)
    used = sorted({event['location_entity'] for event in events if event['location_entity']})
    locations = resolve(used, locations_cache, offline)
    for event in events:
        entry = locations.get(event['location_entity'] or '', {})
        event['location_label'] = entry.get('label')
        event['location_type'] = entry.get('location_type')
        event['country_code'] = entry.get('iso')
    reference_rows, reviews = load_reference(exchange, reference)
    imdb_years = dict(reference_rows)
    qids = defaultdict(set)
    for event in events:
        qids[event['tconst']].add(event['wikidata_qid'])
    ambiguous = {tconst for tconst, values in qids.items() if len(values) > 1}
    ambiguous_movies = {movie_id for movie_id, tconst in movies.items() if tconst in ambiguous}
    canonical = resolve_canonical(events, {movies[movie_id]: year for movie_id, year in imdb_years.items()})
    selection = select(events, movies, imdb_years, ambiguous_movies, canonical=canonical)
    summary = summarize(events, selection, movies, reviews, imdb_years)
    summary.update(raw=raw, ambiguous_movies=len(ambiguous_movies),
                   ambiguous_detail={tconst: sorted(values) for tconst, values in sorted(qids.items())
                                     if len(values) > 1},
                   canonical_entities=canonical,
                   location_entities=len(used),
                   location_types=dict(Counter(locations[qid]['location_type'] for qid in used)),
                   locations_with_iso=sum(1 for qid in used if locations[qid]['iso']),
                   top_locations=Counter(event['location_label'] for event in events
                                         if event['location_label']).most_common(10),
                   rule_version=RULE_VERSION,
                   batches=len(batches),
                   retrieved_from=min(batch['retrieved_at'] for batch in batches),
                   retrieved_to=max(batch['retrieved_at'] for batch in batches),
                   archive=str(archive).replace('\\', '/'),
                   reference=str(reference or exchange).replace('\\', '/'))
    return summary, events, selection, locations


def refresh_manifest(out):
    """补充后写入的校验文件（如 quality.json）到 manifest。"""
    out = Path(out)
    manifest_path = out / 'manifest.json'
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    manifest['files'] = {path.name: dict(bytes=path.stat().st_size,
                                         sha256=hashlib.sha256(path.read_bytes()).hexdigest())
                         for path in sorted(out.iterdir()) if path.name != 'manifest.json'}
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    return manifest


def write(out, summary, events, selection, locations):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)

    def dump(name, rows):
        with gzip.GzipFile(out / f'{name}.jsonl.gz', 'wb', mtime=0) as handle:
            for row in rows:
                handle.write((json.dumps(row, ensure_ascii=False) + '\n').encode('utf-8'))

    dump('events', sorted(events, key=lambda row: (row['tconst'], row['release_event_id'])))
    dump('selection', sorted(selection, key=lambda row: (row['tconst'], row['rule'])))
    (out / 'locations.json').write_text(json.dumps(locations, ensure_ascii=False, indent=2, sort_keys=True),
                                        encoding='utf-8')
    (out / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    files = {path.name: dict(bytes=path.stat().st_size,
                             sha256=hashlib.sha256(path.read_bytes()).hexdigest())
             for path in sorted(out.iterdir()) if path.name != 'manifest.json'}
    (out / 'manifest.json').write_text(json.dumps(dict(
        rule_version=summary['rule_version'], archive=summary['archive'],
        batches=summary['batches'], movies=summary['movies'], events=len(events),
        selection_rows=len(selection), retrieved_from=summary['retrieved_from'],
        retrieved_to=summary['retrieved_to'], files=files), ensure_ascii=False, indent=2), encoding='utf-8')
    return out