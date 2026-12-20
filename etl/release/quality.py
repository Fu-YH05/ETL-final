"""上映日期证据的自动化验收检查，基准与规则版本绑定。"""
from collections import Counter

# 归档基准：规则或实体核查改变统计口径时，应作为新版本重新登记，旧基准保留。
BASELINE = {
    'release-normalize-v2': dict(
        movies=15063, batches=252, raw_rows=31156, events=31152, duplicates=4,
        day_movies=6280, month_movies=64, year_movies=7439, decade_movies=1,
        no_event_movies=1279, review_weighted_month=0.7916, ambiguous_movies=4),
    'release-normalize-v3': dict(
        movies=15063, batches=252, raw_rows=31156, events=31153, duplicates=3,
        day_movies=6280, month_movies=64, year_movies=7439, decade_movies=1,
        no_event_movies=1279, review_weighted_month=0.7916, ambiguous_movies=4),
}


def check(events, selection, summary):
    baseline = BASELINE[summary['rule_version']]
    results = []

    def record(code, expected, actual, ok):
        results.append(dict(code=code, expected=expected, actual=actual, ok=bool(ok)))

    precision = summary['precision_movies']
    primary = Counter(row['movie_id'] for row in selection if row['is_primary'])
    covered_movies = {event['movie_id'] for event in events}
    missing_primary = covered_movies - set(primary)
    duplicate_primary = {movie_id for movie_id, count in primary.items() if count > 1}
    identifiers = Counter(event['release_event_id'] for event in events)
    event_pairs = {(event['movie_id'], event['release_event_id']) for event in events}
    stray_selection = [row for row in selection
                       if row['release_event_id'] and row['rule'] != 'verified_us_wide'
                       and (row['movie_id'], row['release_event_id']) not in event_pairs]
    rule_keys = Counter((row['movie_id'], row['rule']) for row in selection)
    duplicated_rules = [key for key, count in rule_keys.items() if count > 1]
    missing_events = {row['movie_id'] for row in selection if row['rule'] != 'no_event'} - covered_movies

    record('REL-01', baseline['movies'], summary['movies'], summary['movies'] == baseline['movies'])
    record('REL-02', baseline['batches'], summary['batches'], summary['batches'] == baseline['batches'])
    record('REL-03', baseline['raw_rows'], summary['raw']['raw_rows'],
           summary['raw']['raw_rows'] == baseline['raw_rows'])
    record('REL-05', 0, sum(1 for event in events
                            if event['date_precision'] != 'day' and event['release_date'] is not None),
           not any(event['date_precision'] != 'day' and event['release_date'] is not None for event in events))
    record('REL-06', 0, len(missing_primary) + len(duplicate_primary),
           not missing_primary and not duplicate_primary)
    record('REL-07', baseline['day_movies'], precision['day'], precision['day'] == baseline['day_movies'])
    record('REL-08', baseline['month_movies'], precision['month'], precision['month'] == baseline['month_movies'])
    record('REL-09', baseline['decade_movies'], precision['decade'],
           precision['decade'] == baseline['decade_movies'])
    record('REL-10', baseline['no_event_movies'], precision['none'],
           precision['none'] == baseline['no_event_movies'])
    record('REL-11', baseline['review_weighted_month'], summary['review_weighted']['month_or_better'],
           abs(summary['review_weighted']['month_or_better'] - baseline['review_weighted_month']) < 0.0001)
    record('REL-12', baseline['ambiguous_movies'], summary['ambiguous_movies'],
           summary['ambiguous_movies'] == baseline['ambiguous_movies'])
    record('REL-13', precision['day'], summary['weekday_total'], summary['weekday_total'] == precision['day'])
    record('REL-14', precision['day'] + precision['month'], summary['quarter_total'],
           summary['quarter_total'] == precision['day'] + precision['month'])
    record('REL-19', 0, sum(1 for count in identifiers.values() if count > 1),
           all(count == 1 for count in identifiers.values()))
    record('REL-20', 0, len(missing_events), not missing_events)
    record('REL-21', 0, len(stray_selection), not stray_selection)
    record('REL-22', 0, sum(1 for event in events
                            if event['date_precision'] == 'decade'
                            and (event['release_year'] is not None or event['release_month'] is not None)),
           not any(event['date_precision'] == 'decade'
                   and (event['release_year'] is not None or event['release_month'] is not None)
                   for event in events))
    record('REL-23', baseline['events'], len(events), len(events) == baseline['events'])
    record('REL-24', baseline['duplicates'], summary['raw']['duplicates'],
           summary['raw']['duplicates'] == baseline['duplicates'])
    record('REL-27', 0, len(duplicated_rules), not duplicated_rules)
    return results


def issues(results):
    return [row for row in results if not row['ok']]