"""按统计口径为每部电影选择上映事件，保证同一电影同一口径只有一个选中事件。"""
from collections import defaultdict

from . import PRIMARY_ORDER, RULE_VERSION, US


def conflict_type(primary, event_years, imdb_year):
    """年份冲突只描述日期口径，实体歧义另存 entity_match_status。"""
    if imdb_year is None or primary is None:
        return 'no_conflict'
    precision = primary[2]
    if precision == 'decade':
        return 'no_conflict' if str(imdb_year)[:3] + '0s' == primary[1] else 'all_event_year_mismatch'
    if int(primary[1][:4]) == imdb_year:
        return 'no_conflict'
    return 'selection_year_mismatch' if imdb_year in event_years else 'all_event_year_mismatch'


def select(events, movies, imdb_years=None, ambiguous=None, verified=None, canonical=None):
    """返回选择行；movies 为 movie_id → tconst，verified 为已验证的北美广泛上映日。

    canonical 为 tconst → QID；存在多实体映射时只使用已核定的实体选择默认口径。
    """
    imdb_years = imdb_years or {}
    ambiguous = ambiguous or set()
    verified = verified or {}
    canonical = canonical or {}
    grouped = defaultdict(list)
    for event in events:
        grouped[event['tconst']].append(event)

    rows = []
    for movie_id, tconst in movies.items():
        own = [event for event in grouped.get(tconst, [])
               if canonical.get(tconst) in (None, event['wikidata_qid'])]
        days = sorted((event for event in own if event['date_precision'] == 'day'),
                      key=lambda event: (event['release_date'], event['wikidata_qid'],
                                         event['release_event_id']))
        candidates = {}
        if movie_id in verified:
            candidates['verified_us_wide'] = (None, verified[movie_id][:10], 'day')
        us_days = [event for event in days if event['location_entity'] == US]
        if us_days:
            candidates['us_release_day'] = (us_days[0]['release_event_id'], us_days[0]['release_date'], 'day')
        if days:
            candidates['earliest_known_day'] = (days[0]['release_event_id'], days[0]['release_date'], 'day')
        months = sorted((event for event in own if event['date_precision'] == 'month'),
                        key=lambda event: (event['release_year'], event['release_month'],
                                           event['wikidata_qid'], event['release_event_id']))
        if months:
            candidates['month_only'] = (months[0]['release_event_id'],
                                        f"{months[0]['release_year']:04d}-{months[0]['release_month']:02d}", 'month')
        years = sorted((event for event in own if event['date_precision'] == 'year'),
                       key=lambda event: (event['release_year'], event['wikidata_qid'],
                                          event['release_event_id']))
        if years:
            candidates['year_only'] = (years[0]['release_event_id'], str(years[0]['release_year']), 'year')
        decades = sorted((event for event in own if event['date_precision'] == 'decade'),
                         key=lambda event: (event['release_decade'], event['wikidata_qid'],
                                            event['release_event_id']))
        if decades:
            candidates['decade_only'] = (decades[0]['release_event_id'],
                                         f"{decades[0]['release_decade']}s", 'decade')
        primary = next((rule for rule in PRIMARY_ORDER if rule in candidates), None)
        event_years = {event['release_year'] for event in own if event['release_year'] is not None}
        kind = conflict_type(candidates.get(primary), event_years, imdb_years.get(movie_id))
        match = 'multi_entity' if movie_id in ambiguous else 'single_entity'
        if not candidates:
            rows.append(dict(movie_id=movie_id, tconst=tconst, rule='no_event',
                             release_event_id=None, value=None, date_precision=None,
                             is_primary=False, conflict_type=kind, entity_match_status=match,
                             rule_version=RULE_VERSION))
            continue
        for rule, (identifier, value, precision) in candidates.items():
            rows.append(dict(movie_id=movie_id, tconst=tconst, rule=rule,
                             release_event_id=identifier, value=value, date_precision=precision,
                             is_primary=rule == primary, conflict_type=kind,
                             entity_match_status=match, rule_version=RULE_VERSION))
    return rows