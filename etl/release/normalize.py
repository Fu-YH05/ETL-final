"""把原始 SPARQL 返回行规范化为上映事件，严格按精度留空，不虚构月日。"""
import hashlib

from . import CONFIDENCE, RULE_VERSION

PRECISION_OF = {11: 'day', 10: 'month', 9: 'year', 8: 'decade'}


def precision_of(code):
    return PRECISION_OF.get(int(code), 'other')


def value_of(time_value, precision):
    """按精度截取日期值：日→YYYY-MM-DD，月→YYYY-MM，年→YYYY，年代→YYYYs。"""
    raw = time_value[:10].lstrip('+')
    if precision == 'day':
        return raw
    if precision == 'month':
        return raw[:7]
    if precision == 'year':
        return raw[:4]
    return raw[:3] + '0s'


def event_id(tconst, qid, precision, value, location, jurisdiction=None, statement=None):
    """事件标识包含实体与限定信息，保证不同来源证据不会因日期相同而被误合并。"""
    seed = '|'.join((statement or '', tconst, qid, precision, value, location or '', jurisdiction or ''))
    return 'wd-' + hashlib.sha256(seed.encode('utf-8')).hexdigest()[:20]


def normalize(batches, movies):
    """返回 (事件列表, 统计)；movies 为 movie_id → tconst 的映射。"""
    movie_of = {tconst: movie_id for movie_id, tconst in movies.items()}
    events = {}
    rows = duplicates = unknown_movie = 0
    for batch in batches:
        for row in batch['rows']:
            rows += 1
            precision = precision_of(row['precision'])
            value = value_of(row['date'], precision)
            tconst = row['tconst']
            movie_id = movie_of.get(tconst)
            if movie_id is None:
                unknown_movie += 1
                continue
            location = (row.get('location') or row.get('country') or '').rsplit('/', 1)[-1] or None
            jurisdiction = (row.get('jurisdiction') or '').rsplit('/', 1)[-1] or None
            statement = row.get('statement')
            qid = row['film'].rsplit('/', 1)[-1]
            identifier = event_id(tconst, qid, precision, value, location, jurisdiction, statement)
            if identifier in events:
                duplicates += 1
                continue
            year = int(value[:4])
            events[identifier] = dict(
                release_event_id=identifier, movie_id=movie_id, tconst=tconst,
                wikidata_qid=qid,
                statement_id=statement.rsplit('/', 1)[-1] if statement else None,
                date_precision=precision, precision_code=int(row['precision']),
                release_decade=year if precision == 'decade' else None,
                release_year=None if precision == 'decade' else year,
                release_month=int(value[5:7]) if precision in ('day', 'month') else None,
                release_date=value if precision == 'day' else None,
                location_entity=location,
                location_label=None, location_type=None, country_code=None,
                jurisdiction_entity=jurisdiction,
                release_type='unknown',
                source_name='wikidata', source_url=f"https://www.wikidata.org/wiki/{row['film'].rsplit('/', 1)[-1]}",
                source_batch=batch['batch'], retrieved_at=batch['retrieved_at'],
                confidence=CONFIDENCE.get(precision, 0.3), rule_version=RULE_VERSION)
    return list(events.values()), dict(raw_rows=rows, events=len(events),
                                      duplicates=duplicates, unknown_movie=unknown_movie)