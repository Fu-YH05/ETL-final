"""PostgreSQL 专项优化实验 PG-01～PG-04，全部在独立 Schema exp_pg 内完成。"""
import argparse
import json
import statistics
import time
from datetime import datetime, timezone

from psycopg import connect

from etl.local_db import dsn

SCHEMA = 'exp_pg'
SNAPSHOT = 'wh_bulk_20261215_v2'


def explain(conn, sql, params=None):
    rows = conn.execute('EXPLAIN (ANALYZE, BUFFERS, FORMAT TEXT) ' + sql, params).fetchall()
    return '\n'.join(row[0] for row in rows)


def measure(conn, sql, params=None):
    start = time.perf_counter()
    rows = conn.execute(sql, params).fetchall()
    return (time.perf_counter() - start) * 1000, rows


def summary(samples):
    return dict(samples_ms=[round(value, 3) for value in samples],
                median_ms=round(statistics.median(samples), 3),
                mean_ms=round(statistics.fmean(samples), 3),
                stdev_ms=round(statistics.pstdev(samples), 3),
                min_ms=round(min(samples), 3), max_ms=round(max(samples), 3),
                rounds=len(samples))


def setup(conn):
    conn.execute(f'DROP SCHEMA IF EXISTS {SCHEMA} CASCADE')
    conn.execute(f'CREATE SCHEMA {SCHEMA}')
    conn.execute(f'''CREATE TABLE {SCHEMA}.review AS
        SELECT review_id, movie_id, score_tenths, review_time_unix, body_sentiment
        FROM {SNAPSHOT}.review''')
    conn.execute(f'''CREATE TABLE {SCHEMA}.movie AS
        SELECT movie_id, title, release_year FROM {SNAPSHOT}.movie''')
    conn.execute(f'''CREATE TABLE {SCHEMA}.genre AS
        SELECT movie_id, genre FROM {SNAPSHOT}.genre''')
    conn.execute(f'ANALYZE {SCHEMA}.review')
    conn.execute(f'ANALYZE {SCHEMA}.movie')
    conn.execute(f'ANALYZE {SCHEMA}.genre')
    conn.execute(f'''CREATE TABLE {SCHEMA}.review_month AS
        SELECT date_trunc('month', to_timestamp(review_time_unix)) AS month,
               count(*) AS reviews, avg(score_tenths) AS avg_score
        FROM {SCHEMA}.review GROUP BY 1''')
    conn.execute(f'''CREATE TABLE {SCHEMA}.movie_genre_stats AS
        SELECT m.movie_id, m.title, m.release_year, g.genre,
               count(*) AS reviews, avg(r.score_tenths) AS avg_score
        FROM {SCHEMA}.review r
        JOIN {SCHEMA}.movie m ON m.movie_id = r.movie_id
        JOIN {SCHEMA}.genre g ON g.movie_id = m.movie_id
        GROUP BY 1, 2, 3, 4''')
    conn.execute(f'ANALYZE {SCHEMA}.review_month')
    conn.execute(f'ANALYZE {SCHEMA}.movie_genre_stats')


def pg04(conn, rounds):
    movie_id = conn.execute(f'''SELECT movie_id FROM {SCHEMA}.review
        GROUP BY 1 ORDER BY count(*) DESC LIMIT 1''').fetchone()[0]
    baseline_sql = (f'SELECT count(*) FROM {SCHEMA}.review '
                    'WHERE movie_id = %s AND score_tenths = 50')
    samples = {'baseline': [], 'single_index': [], 'composite_index': []}
    result_rows = {}
    measure(conn, baseline_sql, (movie_id,))
    for _ in range(rounds):
        conn.execute(f'DROP INDEX IF EXISTS {SCHEMA}.idx_review_movie')
        conn.execute(f'DROP INDEX IF EXISTS {SCHEMA}.idx_review_movie_score')
        elapsed, rows = measure(conn, baseline_sql, (movie_id,))
        samples['baseline'].append(elapsed)
        result_rows['baseline'] = rows
        conn.execute(f'CREATE INDEX idx_review_movie ON {SCHEMA}.review (movie_id)')
        conn.execute(f'ANALYZE {SCHEMA}.review')
        elapsed, rows = measure(conn, baseline_sql, (movie_id,))
        samples['single_index'].append(elapsed)
        result_rows['single_index'] = rows
        conn.execute(f'CREATE INDEX idx_review_movie_score ON {SCHEMA}.review (movie_id, score_tenths)')
        conn.execute(f'ANALYZE {SCHEMA}.review')
        elapsed, rows = measure(conn, baseline_sql, (movie_id,))
        samples['composite_index'].append(elapsed)
        result_rows['composite_index'] = rows
    plans = {'composite_index': explain(conn, baseline_sql, (movie_id,))}
    conn.execute(f'DROP INDEX IF EXISTS {SCHEMA}.idx_review_movie')
    conn.execute(f'DROP INDEX IF EXISTS {SCHEMA}.idx_review_movie_score')
    plans['baseline'] = explain(conn, baseline_sql, (movie_id,))
    conn.execute(f'CREATE INDEX idx_review_movie ON {SCHEMA}.review (movie_id)')
    plans['single_index'] = explain(conn, baseline_sql, (movie_id,))
    conn.execute(f'CREATE INDEX idx_review_movie_score ON {SCHEMA}.review (movie_id, score_tenths)')
    return dict(id='PG-04', title='单列索引与复合索引',
                parameter=dict(movie_id=movie_id),
                variants={name: summary(values) for name, values in samples.items()},
                plans=plans,
                rows_equal=(len({tuple(map(tuple, rows)) for rows in result_rows.values()}) == 1),
                baseline_sql=baseline_sql)


def pg01(conn, rounds):
    cases = [('PG-01', '选择性等值查询与 B-tree 索引', 'score_tenths = 10',
              '评分 10（约 5.8 万行）选择性较高，索引应明显占优。'),
             ('PG-01B', '高频等值查询与 B-tree 索引（对照）', 'score_tenths = 50',
              '评分 50 占 33 万行，索引不再占优，保留为负面对照。')]
    items = []
    for code, title, predicate, note in cases:
        baseline_sql = f'SELECT count(*) FROM {SCHEMA}.review WHERE {predicate}'
        samples = {'baseline': [], 'btree': []}
        result_rows = {}
        measure(conn, baseline_sql)
        for _ in range(rounds):
            conn.execute(f'DROP INDEX IF EXISTS {SCHEMA}.idx_review_score')
            elapsed, rows = measure(conn, baseline_sql)
            samples['baseline'].append(elapsed)
            result_rows['baseline'] = rows
            conn.execute(f'CREATE INDEX idx_review_score ON {SCHEMA}.review (score_tenths)')
            conn.execute(f'ANALYZE {SCHEMA}.review')
            elapsed, rows = measure(conn, baseline_sql)
            samples['btree'].append(elapsed)
            result_rows['btree'] = rows
        plans = {'btree': explain(conn, baseline_sql)}
        conn.execute(f'DROP INDEX IF EXISTS {SCHEMA}.idx_review_score')
        plans['baseline'] = explain(conn, baseline_sql)
        conn.execute(f'CREATE INDEX idx_review_score ON {SCHEMA}.review (score_tenths)')
        items.append(dict(id=code, title=title, note=note,
                          variants={name: summary(values) for name, values in samples.items()},
                          plans=plans,
                          rows_equal=(len({tuple(map(tuple, rows)) for rows in result_rows.values()}) == 1),
                          baseline_sql=baseline_sql))
    return items


def pg02(conn, rounds):
    baseline_sql = f'''SELECT date_trunc('month', to_timestamp(review_time_unix)) AS month,
               count(*) AS reviews, avg(score_tenths) AS avg_score
        FROM {SCHEMA}.review GROUP BY 1 ORDER BY 1'''
    optimized_sql = f'SELECT month, reviews, avg_score FROM {SCHEMA}.review_month ORDER BY 1'
    samples = {'baseline': [], 'preaggregated': []}
    result_rows = {}
    measure(conn, baseline_sql)
    measure(conn, optimized_sql)
    for index in range(rounds):
        order = ('baseline', 'preaggregated') if index % 2 == 0 else ('preaggregated', 'baseline')
        for name in order:
            sql = baseline_sql if name == 'baseline' else optimized_sql
            elapsed, rows = measure(conn, sql)
            samples[name].append(elapsed)
            result_rows[name] = rows
    return dict(id='PG-02', title='实时聚合与预聚合',
                variants={name: summary(values) for name, values in samples.items()},
                plans={'baseline': explain(conn, baseline_sql),
                       'preaggregated': explain(conn, optimized_sql)},
                rows_equal=(result_rows['baseline'] == result_rows['preaggregated']),
                baseline_sql=baseline_sql, optimized_sql=optimized_sql)


def pg03(conn, rounds):
    baseline_sql = f'''SELECT m.movie_id, m.title, g.genre, count(*) AS reviews,
               round(avg(r.score_tenths)::numeric, 4) AS avg_score
        FROM {SCHEMA}.review r
        JOIN {SCHEMA}.movie m ON m.movie_id = r.movie_id
        JOIN {SCHEMA}.genre g ON g.movie_id = m.movie_id
        WHERE g.genre = 'Drama' AND m.release_year >= 2000
        GROUP BY 1, 2, 3 ORDER BY reviews DESC, m.movie_id LIMIT 20'''
    optimized_sql = f'''SELECT movie_id, title, genre, reviews,
               round(avg_score::numeric, 4) AS avg_score
        FROM {SCHEMA}.movie_genre_stats
        WHERE genre = 'Drama' AND release_year >= 2000
        ORDER BY reviews DESC, movie_id LIMIT 20'''
    samples = {'baseline': [], 'denormalized': []}
    result_rows = {}
    measure(conn, baseline_sql)
    measure(conn, optimized_sql)
    for index in range(rounds):
        order = ('baseline', 'denormalized') if index % 2 == 0 else ('denormalized', 'baseline')
        for name in order:
            sql = baseline_sql if name == 'baseline' else optimized_sql
            elapsed, rows = measure(conn, sql)
            samples[name].append(elapsed)
            result_rows[name] = rows
    return dict(id='PG-03', title='多表关联与反规范化',
                variants={name: summary(values) for name, values in samples.items()},
                plans={'baseline': explain(conn, baseline_sql),
                       'denormalized': explain(conn, optimized_sql)},
                rows_equal=(result_rows['baseline'] == result_rows['denormalized']),
                baseline_sql=baseline_sql, optimized_sql=optimized_sql)


def storage(conn):
    def size(name):
        return conn.execute('SELECT pg_size_pretty(pg_total_relation_size(%s))',
                            (name,)).fetchone()[0]
    return {name: size(name) for name in (
        f'{SCHEMA}.review', f'{SCHEMA}.movie', f'{SCHEMA}.genre',
        f'{SCHEMA}.review_month', f'{SCHEMA}.movie_genre_stats')}


def render(result):
    lines = ['# PostgreSQL 专项优化实验', '',
             f"- 快照：`{result['snapshot']}`", f"- 实验 Schema：`{result['schema']}`",
             f"- 轮数：{result['rounds']}（每轮先预热）", f"- PostgreSQL：{result['version']}", '']
    for item in result['experiments']:
        lines += [f"## {item['id']} {item['title']}", '']
        if item.get('note'):
            lines += [item['note'], '']
        lines += ['| 变体 | 中位数 ms | 均值 ms | 标准差 ms | 最小 | 最大 |',
                  '|---|---:|---:|---:|---:|---:|']
        for name, stats in item['variants'].items():
            lines.append(f"| {name} | {stats['median_ms']} | {stats['mean_ms']} | "
                         f"{stats['stdev_ms']} | {stats['min_ms']} | {stats['max_ms']} |")
        lines += ['', f"结果一致：`{item['rows_equal']}`", '', '### 执行计划', '', '```text']
        for name, plan in item['plans'].items():
            lines += [f'--- {name} ---', plan, '']
        lines += ['```', '']
    lines += ['## 存储占用', '', '| 对象 | 大小 |', '|---|---|']
    for name, value in result['storage'].items():
        lines.append(f'| {name} | {value} |')
    return '\n'.join(lines) + '\n'


def main():
    parser = argparse.ArgumentParser(description='运行 PostgreSQL 专项优化实验')
    parser.add_argument('--rounds', type=int, default=5)
    parser.add_argument('--output', default='.tmp/pg-optimization.json')
    parser.add_argument('--markdown', default='.tmp/pg-optimization.md')
    args = parser.parse_args()

    conn = connect(dsn(), autocommit=True)
    version = conn.execute('SHOW server_version').fetchone()[0]
    setup(conn)
    experiments = [pg04(conn, args.rounds)] + pg01(conn, args.rounds) + [
        pg02(conn, args.rounds), pg03(conn, args.rounds)]
    result = dict(snapshot=SNAPSHOT, schema=SCHEMA, rounds=args.rounds, version=version,
                  generated_at=datetime.now(timezone.utc).isoformat(),
                  experiments=experiments, storage=storage(conn))
    from pathlib import Path
    Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    Path(args.markdown).write_text(render(result), encoding='utf-8')
    for item in experiments:
        print(item['id'], item['title'], 'rows_equal=', item['rows_equal'],
              {name: stats['median_ms'] for name, stats in item['variants'].items()})
    conn.close()


if __name__ == '__main__':
    main()