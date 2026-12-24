"""把 normalized-v3 的上映事件与口径选择导入分析快照，并执行 PostgreSQL 验收。

用法：
    python -m etl.release.load --snapshot bulk_release_v3
    python -m etl.release.load --snapshot bulk_release_v3 --refresh --report .tmp/release-warehouse-v3.json

快照不存在时先调用 warehouse.snapshot 构建；已存在时只重建三张上映时间表。
"""
import argparse
import gzip
import hashlib
import json
from datetime import date
from pathlib import Path

from psycopg import connect, sql

from etl.local_db import dsn
from warehouse.snapshot import attach, build as build_snapshot, schema_name


ROOT = Path(__file__).resolve().parents[2]
DDL = ROOT / 'sql/release_dimensions.sql'
EVIDENCE = ROOT / 'docs/evidence/release/normalized-v3'
DIMENSION_FROM = date(1888, 1, 1)
DIMENSION_TO = date(2200, 12, 31)
BASELINE = 'bulk_20261215_v2'
RELEASE_TABLES = ('movie_release_selection', 'movie_release_event', 'dim_date')

DIMENSION_SQL = '''
INSERT INTO dim_date
SELECT (extract(year FROM d) * 10000 + extract(month FROM d) * 100 + extract(day FROM d))::integer AS date_key,
       d::date AS full_date,
       extract(year FROM d)::integer AS calendar_year,
       extract(month FROM d)::integer AS calendar_month,
       extract(quarter FROM d)::integer AS calendar_quarter,
       CASE WHEN extract(month FROM d) <= 6 THEN 1 ELSE 2 END AS half_year,
       extract(day FROM d)::integer AS day_of_month,
       extract(doy FROM d)::integer AS day_of_year,
       extract(week FROM d)::integer AS iso_week,
       extract(isoyear FROM d)::integer AS iso_year,
       extract(isodow FROM d)::integer AS iso_weekday,
       trim(to_char(d, 'Day')) AS weekday_name,
       extract(isodow FROM d) IN (6, 7) AS is_weekend,
       (mod(extract(year FROM d)::integer, 4) = 0
        AND (mod(extract(year FROM d)::integer, 100) <> 0
             OR mod(extract(year FROM d)::integer, 400) = 0)) AS is_leap_year,
       date_trunc('month', d)::date AS month_start,
       (date_trunc('month', d) + interval '1 month - 1 day')::date AS month_end,
       date_trunc('quarter', d)::date AS quarter_start,
       (date_trunc('quarter', d) + interval '3 months - 1 day')::date AS quarter_end
FROM generate_series(%s::date, %s::date, interval '1 day') d
'''

EVENT_SQL = '''
INSERT INTO movie_release_event (
    release_event_id, movie_id, imdb_id, wikidata_qid, statement_id, date_precision,
    release_decade, release_year, release_month, release_date, date_key,
    location_entity, location_label, location_type, country_code, jurisdiction_entity,
    release_type, source_name, source_url, source_batch, retrieved_at, confidence, rule_version
) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
'''

SELECTION_SQL = '''
INSERT INTO movie_release_selection (
    movie_id, rule, release_event_id, selected_value, date_precision, is_primary,
    year_conflict_type, entity_match_status, rule_version
) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
'''

WEEKDAY_SQL = '''
SELECT d.iso_weekday, count(*)
FROM movie_release_selection s
JOIN movie_release_event e ON e.release_event_id = s.release_event_id AND e.movie_id = s.movie_id
JOIN dim_date d ON d.date_key = e.date_key
WHERE s.is_primary
GROUP BY 1 ORDER BY 1
'''

MONTH_SQL = '''
SELECT coalesce(d.calendar_month, e.release_month) AS calendar_month, count(*)
FROM movie_release_selection s
JOIN movie_release_event e ON e.release_event_id = s.release_event_id AND e.movie_id = s.movie_id
LEFT JOIN dim_date d ON d.date_key = e.date_key
WHERE s.is_primary AND s.date_precision IN ('day', 'month')
GROUP BY 1 ORDER BY 1
'''

QUARTER_SQL = '''
SELECT coalesce(d.calendar_quarter, (e.release_month + 2) / 3) AS calendar_quarter, count(*)
FROM movie_release_selection s
JOIN movie_release_event e ON e.release_event_id = s.release_event_id AND e.movie_id = s.movie_id
LEFT JOIN dim_date d ON d.date_key = e.date_key
WHERE s.is_primary AND s.date_precision IN ('day', 'month')
GROUP BY 1 ORDER BY 1
'''

REVIEW_SQL = '''
SELECT (sum(t.review_count) FILTER (WHERE s.date_precision = 'day'))::bigint AS day_reviews,
       (sum(t.review_count) FILTER (WHERE s.date_precision IN ('day', 'month')))::bigint AS month_reviews,
       (SELECT sum(review_count)::bigint FROM movie_stats) AS total_reviews
FROM movie_release_selection s
JOIN movie_stats t ON t.movie_id = s.movie_id
WHERE s.is_primary
'''

# 电影精度取该电影最高精度，与 release summary 的 precision_movies 口径一致。
BEST_PRECISION_SQL = '''
WITH best AS (
    SELECT movie_id, min(CASE date_precision WHEN 'day' THEN 1 WHEN 'month' THEN 2
                                             WHEN 'year' THEN 3 ELSE 4 END) AS rank
    FROM movie_release_event GROUP BY 1)
SELECT rank, count(*) FROM best GROUP BY 1
'''


def read_jsonl(path):
    with gzip.open(path, 'rt', encoding='utf-8') as handle:
        return [json.loads(line) for line in handle]


def scalar(conn, query, params=None):
    row = conn.execute(query, params).fetchone()
    return row[0]


def baseline_token(database):
    """记录 v2 快照的 manifest token，用于确认本次导入没有改动既有快照。

    v2 只是历史保护检查，不是 v3 构建的前置条件。干净环境中没有
    ``wh_bulk_20261215_v2`` 时返回 ``None``，由验收阶段跳过 WHS-25。
    """
    with connect(dsn(database), connect_timeout=10) as conn:
        exists = conn.execute('SELECT to_regclass(%s) IS NOT NULL',
                              (f'{schema_name(BASELINE)}.snapshot_manifest',)).fetchone()[0]
        if not exists:
            return None
        attach(conn, BASELINE)
        row = conn.execute('SELECT document->>\'token\' FROM snapshot_manifest').fetchone()
        return row[0] if row else None


def ensure_snapshot(database, snapshot, refresh=False):
    with connect(dsn(database), connect_timeout=10) as conn:
        exists = scalar(conn, 'SELECT to_regclass(%s) IS NOT NULL',
                        (f'{schema_name(snapshot)}.movie',))
    if exists and not refresh:
        return False
    if exists:
        with connect(dsn(database), connect_timeout=10) as conn:
            conn.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(schema_name(snapshot))))
    return build_snapshot(database, snapshot)


def create_tables(database, snapshot):
    with connect(dsn(database), connect_timeout=10) as conn:
        attach(conn, snapshot)
        conn.execute('SET LOCAL DateStyle TO \'ISO, YMD\'')
        for table in RELEASE_TABLES:
            conn.execute(sql.SQL('DROP TABLE IF EXISTS {} CASCADE').format(sql.Identifier(table)))
        conn.execute(DDL.read_text(encoding='utf-8'))
        conn.execute(DIMENSION_SQL, (DIMENSION_FROM, DIMENSION_TO))
        return scalar(conn, 'SELECT count(*) FROM dim_date')


def load(database, snapshot, evidence=EVIDENCE):
    evidence = Path(evidence)
    events = read_jsonl(evidence / 'events.jsonl.gz')
    selection = read_jsonl(evidence / 'selection.jsonl.gz')
    with connect(dsn(database), connect_timeout=10) as conn:
        attach(conn, snapshot)
        movies = {row[0] for row in conn.execute('SELECT movie_id FROM movie')}
        missing = {row['movie_id'] for row in events} - movies
        if missing:
            raise ValueError(f'事件引用了快照中不存在的电影 {len(missing)} 部')
        missing = {row['movie_id'] for row in selection} - movies
        if missing:
            raise ValueError(f'选择记录引用了快照中不存在的电影 {len(missing)} 部')
        with conn.cursor() as cursor:
            cursor.executemany(EVENT_SQL, [(
                row['release_event_id'], row['movie_id'], row['tconst'], row['wikidata_qid'],
                row['statement_id'], row['date_precision'], row['release_decade'], row['release_year'],
                row['release_month'], row['release_date'],
                int(row['release_date'].replace('-', '')) if row['release_date'] else None,
                row['location_entity'], row['location_label'], row['location_type'],
                row['country_code'], row['jurisdiction_entity'], row['release_type'],
                row['source_name'], row['source_url'], row['source_batch'], row['retrieved_at'],
                row['confidence'], row['rule_version']) for row in events])
            cursor.executemany(SELECTION_SQL, [(
                row['movie_id'], row['rule'], row['release_event_id'], row['value'],
                row['date_precision'], row['is_primary'], row['conflict_type'],
                row['entity_match_status'], row['rule_version']) for row in selection])
        conn.execute('ANALYZE movie_release_event')
        conn.execute('ANALYZE movie_release_selection')
        conn.execute('ANALYZE dim_date')
    return len(events), len(selection)


def acceptance(database, snapshot, summary, token, expected):
    with connect(dsn(database), connect_timeout=10) as conn:
        attach(conn, snapshot)
        conn.execute('SET LOCAL DateStyle TO \'ISO, YMD\'')
        events = scalar(conn, 'SELECT count(*) FROM movie_release_event')
        selection = scalar(conn, 'SELECT count(*) FROM movie_release_selection')
        dimension = scalar(conn, 'SELECT count(*) FROM dim_date')
        rules = dict(conn.execute('''SELECT rule, count(*) FROM movie_release_selection
                                     WHERE rule = 'no_event' OR is_primary GROUP BY 1''').fetchall())
        precision = dict(conn.execute(BEST_PRECISION_SQL).fetchall())
        no_event = scalar(conn, "SELECT count(*) FROM movie_release_selection WHERE rule = 'no_event'")
        covered = scalar(conn, 'SELECT count(DISTINCT movie_id) FROM movie_release_event')
        primary = dict(conn.execute('''SELECT movie_id, count(*) FROM movie_release_selection
                                       WHERE is_primary GROUP BY 1''').fetchall())
        missing_primary = scalar(conn, '''SELECT count(*) FROM (
                SELECT DISTINCT movie_id FROM movie_release_event
                EXCEPT SELECT movie_id FROM movie_release_selection WHERE is_primary) t''')
        duplicate_primary = sum(1 for count in primary.values() if count > 1)
        cross_movie = scalar(conn, '''SELECT count(*) FROM movie_release_selection s
            WHERE s.release_event_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM movie_release_event e
                WHERE e.release_event_id = s.release_event_id AND e.movie_id = s.movie_id)''')
        duplicate_rule = scalar(conn, '''SELECT count(*) FROM (
                SELECT movie_id, rule FROM movie_release_selection
                GROUP BY 1, 2 HAVING count(*) > 1) t''')
        undated = scalar(conn, '''SELECT count(*) FROM movie_release_event
            WHERE date_precision = 'day'
              AND (release_date IS NULL OR date_key IS NULL
                   OR NOT EXISTS (SELECT 1 FROM dim_date d WHERE d.date_key = movie_release_event.date_key))''')
        malformed = scalar(conn, '''SELECT count(*) FROM movie_release_event WHERE NOT (
                (date_precision = 'day' AND release_decade IS NULL AND release_date IS NOT NULL
                    AND release_year IS NOT NULL AND release_month IS NOT NULL)
             OR (date_precision = 'month' AND release_decade IS NULL AND release_date IS NULL
                    AND release_year IS NOT NULL AND release_month IS NOT NULL)
             OR (date_precision = 'year' AND release_decade IS NULL AND release_date IS NULL
                    AND release_year IS NOT NULL AND release_month IS NULL)
             OR (date_precision = 'decade' AND release_date IS NULL AND release_year IS NULL
                    AND release_month IS NULL AND release_decade IS NOT NULL))''')
        weekday = dict(conn.execute(WEEKDAY_SQL).fetchall())
        month = dict(conn.execute(MONTH_SQL).fetchall())
        quarter = dict(conn.execute(QUARTER_SQL).fetchall())
        day_reviews, month_reviews, total_reviews = conn.execute(REVIEW_SQL).fetchone()
        multi = scalar(conn, '''SELECT count(DISTINCT movie_id) FROM movie_release_selection
                                WHERE entity_match_status = 'multi_entity' ''')
        locations = scalar(conn, '''SELECT count(DISTINCT location_entity) FROM movie_release_event
                                    WHERE location_entity IS NOT NULL''')
        span = conn.execute('SELECT min(full_date), max(full_date) FROM dim_date').fetchone()
        event_span = conn.execute('SELECT min(release_date), max(release_date) FROM movie_release_event').fetchone()
        outside = scalar(conn, '''SELECT count(*) FROM movie_release_event e
            WHERE e.date_key IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM dim_date d WHERE d.date_key = e.date_key)''')

    expected_precision = summary['precision_movies']
    expected_weekday = {int(key): value for key, value in summary['weekday'].items()}
    expected_month = {int(key): value for key, value in summary['month'].items()}
    expected_quarter = {int(key): value for key, value in summary['quarter'].items()}
    expected_days = (DIMENSION_TO - DIMENSION_FROM).days + 1
    expected_rules = {rule: count for rule, count in summary['selection_rules'].items() if count}
    checks = [
        ('WHS-01', '事件行数', expected['events'], events),
        ('WHS-02', '选择行数', expected['selection'], selection),
        ('WHS-03', 'dim_date 天数', expected_days, dimension),
        ('WHS-04', '日精度事件日期键缺失', 0, undated),
        ('WHS-05', '日精度电影数', expected_precision['day'], precision.get(1, 0)),
        ('WHS-06', '月精度电影数', expected_precision['month'], precision.get(2, 0)),
        ('WHS-07', '年精度电影数', expected_precision['year'], precision.get(3, 0)),
        ('WHS-08', '年代精度电影数', expected_precision['decade'], precision.get(4, 0)),
        ('WHS-09', '有事件的电影数', summary['movies_with_events'], covered),
        ('WHS-10', 'no_event 电影数', expected_precision['none'], no_event),
        ('WHS-11', '有事件电影缺主口径', 0, missing_primary),
        ('WHS-12', '主口径重复电影数', 0, duplicate_primary),
        ('WHS-13', '选择记录跨电影引用', 0, cross_movie),
        ('WHS-14', '同一电影同一口径重复', 0, duplicate_rule),
        ('WHS-15', '精度与字段组合违规', 0, malformed),
        ('WHS-16', '星期分布（日精度）', expected_weekday, weekday),
        ('WHS-17', '月份分布', expected_month, month),
        ('WHS-18', '季度分布', expected_quarter, quarter),
        ('WHS-19', '日精度评论数', summary['review_weighted']['day_reviews'], day_reviews),
        ('WHS-20', '月以上评论数', summary['review_weighted']['month_reviews'], month_reviews),
        ('WHS-21', '全部逻辑评论数', summary['reviews_total'], total_reviews),
        ('WHS-22', '多实体电影数', summary['ambiguous_movies'], multi),
        ('WHS-23', '地点实体数', summary['location_entities'], locations),
        ('WHS-24', '事件日期落在维度范围外', 0, outside),
    ]
    if token is not None:
        checks.append(('WHS-25', f'v2 快照 {BASELINE} 未被改动', token, baseline_token(database)))
    checks.append(('WHS-26', '默认口径分布', expected_rules, rules))
    results = [dict(code=code, label=label, expected=expected_value, actual=actual,
                    ok=expected_value == actual) for code, label, expected_value, actual in checks]
    return dict(
        snapshot=schema_name(snapshot),
        dimension=dict(rows=dimension, first=str(span[0]), last=str(span[1])),
        events=dict(rows=events, movies=covered, first_date=str(event_span[0]), last_date=str(event_span[1])),
        selection=dict(rows=selection, primary=len(primary), no_event=no_event, rules=rules),
        checks=results,
        failures=sum(1 for row in results if not row['ok']),
        baseline_checked=token is not None)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m etl.release.load', description='导入上映时间维度与证据')
    parser.add_argument('--database', default='etl')
    parser.add_argument('--snapshot', default='bulk_release_v3')
    parser.add_argument('--evidence', default=str(EVIDENCE))
    parser.add_argument('--refresh', action='store_true', help='删除并重建基础分析快照')
    parser.add_argument('--report', default=str(ROOT / '.tmp/release-warehouse-v3.json'))
    args = parser.parse_args(argv)
    schema_name(args.snapshot)

    summary = json.loads((Path(args.evidence) / 'summary.json').read_text(encoding='utf-8'))
    token = baseline_token(args.database)
    created = ensure_snapshot(args.database, args.snapshot, args.refresh)
    print(json.dumps(dict(stage='snapshot', schema=schema_name(args.snapshot), built=created)), flush=True)
    dimension = create_tables(args.database, args.snapshot)
    print(json.dumps(dict(stage='dim_date', rows=dimension)), flush=True)
    events, selection = load(args.database, args.snapshot, args.evidence)
    print(json.dumps(dict(stage='loaded', events=events, selection=selection)), flush=True)
    result = acceptance(args.database, args.snapshot, summary, token,
                        dict(events=events, selection=selection))
    result.update(built_snapshot=created, loaded=dict(events=events, selection=selection,
                                                     dimension=dimension),
                  rule_version=summary['rule_version'],
                  evidence=Path(args.evidence).as_posix(),
                  baseline_checked=token is not None,
                  ddl=dict(path='sql/release_dimensions.sql',
                           sha256=hashlib.sha256(DDL.read_bytes()).hexdigest()))
    report = Path(args.report)
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(dict(snapshot=result['snapshot'], loaded=result['loaded'],
                          checks=len(result['checks']), failures=result['failures'],
                          baseline_checked=result['baseline_checked']),
                     ensure_ascii=False, indent=2))
    return 0 if not result['failures'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
