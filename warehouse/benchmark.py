import argparse
from contextlib import ExitStack, closing
import json
import logging
from statistics import median
from time import perf_counter_ns

from .backends import Neo4j, Postgres, Spark, neo_driver, spark_session
from . import plans
from .queries import QUERIES, TIME_QUERIES, parameters, statement
from .snapshot import schema_name


ENGINES = ('postgres', 'spark', 'neo4j')
PROFILES = ('baseline', 'optimized')
LOG = logging.getLogger(__name__)


def rows_key(rows):
    return sorted(json.dumps(row, ensure_ascii=False, sort_keys=True) for row in rows)


class Benchmark:
    def __init__(self, database, snapshot, spark_root):
        schema_name(snapshot)
        self.database = database
        self.snapshot = snapshot
        self.spark_root = spark_root
        self.spark = None
        self.driver = None
        self.verified = {}

    def close(self):
        if self.driver is not None:
            self.driver.close()
        if self.spark is not None:
            self.spark.stop()

    def verified_backend(self, stack, postgres, engine, query_id=None):
        token = postgres.metadata['token']
        if engine == 'postgres':
            backend = postgres
        elif engine == 'spark':
            if self.spark is None:
                self.spark = spark_session()
            backend = Spark(self.spark, self.spark_root, self.snapshot)
        else:
            if self.driver is None:
                self.driver = neo_driver()
            backend = stack.enter_context(closing(Neo4j(self.driver, self.snapshot)))
        if (backend.metadata['version'] != postgres.metadata['version'] or backend.metadata['token'] != token):
            raise ValueError('快照版本或标识与 PostgreSQL 不一致')
        if query_id in TIME_QUERIES and not getattr(backend, 'release', True):
            raise ValueError(f'{engine} 缺少上映扩展快照，无法执行时间查询')
        expected = postgres.metadata.get('counts')
        if not expected:
            raise ValueError('PostgreSQL manifest 缺少记录数')
        if backend.metadata.get('counts') != expected:
            raise ValueError('快照记录数缺失或与 PostgreSQL 不一致')
        if self.verified.get(engine) != token:
            actual = backend.table_counts()
            if actual != expected:
                raise ValueError(f'{engine} 实际记录数与 manifest 不一致')
            self.verified[engine] = token
        return backend

    def run(self, query_id, supplied, repeats=3, engines=ENGINES, profiles=PROFILES):
        if query_id not in QUERIES:
            raise ValueError('请选择已定义的查询')
        if type(repeats) is not int or not 1 <= repeats <= 15:
            raise ValueError('重复次数须为 1 至 15 之间的整数')
        values = parameters(query_id, supplied)
        results = []
        with ExitStack() as stack:
            # Read the authoritative generation before accepting any replica timings.
            postgres = stack.enter_context(closing(Postgres(self.database, self.snapshot)))
            token = postgres.metadata['token']
            for engine in engines:
                try:
                    backend = self.verified_backend(stack, postgres, engine, query_id)
                except Exception as exc:
                    LOG.error('%s unavailable (%s: %s)', engine, type(exc).__name__, str(exc)[:500])
                    results.append(dict(engine=engine, error=f'连接或快照校验失败（{type(exc).__name__}: {str(exc)[:300]}）'))
                    continue
                for profile in profiles:
                    try:
                        query = statement(query_id, engine, profile, values)
                        warm = rows_key(backend.fetch(query, values))
                        samples = []
                        for _ in range(repeats):
                            start = perf_counter_ns()
                            rows = backend.fetch(query, values)
                            samples.append((perf_counter_ns() - start) / 1_000_000)
                            if rows_key(rows) != warm:
                                raise ValueError('重复执行结果发生变化')
                        results.append(dict(engine=engine, profile=profile, rows=rows, samples_ms=samples,
                                            median_ms=median(samples), row_count=len(rows),
                                            statement=query))
                    except Exception as exc:
                        LOG.error('%s %s %s failed (%s: %s)', engine, profile, query_id, type(exc).__name__, str(exc)[:500])
                        LOG.debug('Query failure details', exc_info=True)
                        results.append(dict(engine=engine, profile=profile, error=f'查询失败（{type(exc).__name__}: {str(exc)[:300]}）'))
        row_sets = [rows_key(entry['rows']) for entry in results if 'rows' in entry]
        consistent = (all(rows == row_sets[0] for rows in row_sets[1:]) if len(row_sets) > 1 else None)
        complete = len(row_sets) == len(engines) * len(profiles)
        return dict(snapshot=self.snapshot, token=token, query=query_id, parameters=values,
                    repeats=repeats, consistent=consistent, complete=complete, results=results)

    def explain(self, query_id, supplied):
        """采集三引擎执行计划。与计时分离，结果不参与任何性能结论。"""
        if query_id not in QUERIES:
            raise ValueError('请选择已定义的查询')
        if query_id not in plans.PLAN_QUERIES:
            raise ValueError('该查询未开放执行计划分析，仅支持：' + '、'.join(plans.PLAN_QUERIES))
        values = parameters(query_id, supplied)
        payload = dict(snapshot=self.snapshot, query=query_id, parameters=values,
                       engines={}, errors={})
        with ExitStack() as stack:
            postgres = stack.enter_context(closing(Postgres(self.database, self.snapshot)))
            for engine in ENGINES:
                try:
                    backend = self.verified_backend(stack, postgres, engine, query_id)
                    query = statement(query_id, engine, 'optimized', values)
                    payload['engines'][engine] = getattr(plans, engine)(backend, query, values)
                except Exception as exc:
                    LOG.error('%s plan failed (%s: %s)', engine, type(exc).__name__, str(exc)[:300])
                    payload['errors'][engine] = f'执行计划获取失败（{type(exc).__name__}: {str(exc)[:200]}）'
        payload['summary'] = plans.describe(payload)
        return payload


def main():
    parser = argparse.ArgumentParser(description='执行同一分析快照的跨引擎查询和计时')
    parser.add_argument('snapshot')
    parser.add_argument('query', choices=QUERIES)
    parser.add_argument('--parameters', default='{}', help='JSON 对象')
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--engine', action='append', choices=ENGINES)
    parser.add_argument('--profile', action='append', choices=PROFILES)
    parser.add_argument('--database', default='etl')
    parser.add_argument('--spark-root', default='data/warehouse-parquet')
    parser.add_argument('--debug', action='store_true')
    args = parser.parse_args()
    if args.debug:
        LOG.setLevel(logging.DEBUG)
        LOG.addHandler(logging.StreamHandler())
    supplied = json.loads(args.parameters)
    if not isinstance(supplied, dict):
        parser.error('--parameters 须为 JSON 对象')
    with closing(Benchmark(args.database, args.snapshot, args.spark_root)) as runner:
        result = runner.run(args.query, supplied, args.repeats, list(dict.fromkeys(args.engine or ENGINES)),
                            list(dict.fromkeys(args.profile or PROFILES)))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result['consistent'] is False or not result['complete']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
