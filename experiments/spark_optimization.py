"""Spark SQL 专项优化实验 SP-01～SP-05。

实验纪律：
1. 只复用底层 DataFrame，每个样本重新构建执行计划（复用的聚合 DataFrame 会被 Spark 走极快路径）；
2. 缓存实验严格隔离：clearCache → 不缓存 → 缓存明细 → unpersist → 缓存聚合结果；
3. 每轮保存结果摘要，跨轮、跨方案必须完全一致，否则进程退出码为 1；
4. 每个方案保存执行后的最终计划、实际读取字节、Shuffle 字节与任务数；
5. 结果写入 docs/evidence/spark/run-<时间戳>.json，文件名不可覆盖。
"""
import argparse
import json
import statistics
import time
import urllib.request
import uuid
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from pyspark import StorageLevel
from pyspark.sql import functions as F
from pyspark.sql.types import IntegerType, LongType, StringType, StructField, StructType

from warehouse.backends import spark_session

BASE = 'hdfs://namenode:9000/warehouse/bulk_20261215_v2'
ROOT = 'hdfs://namenode:9000/warehouse/experiments/spark'
SLIM = f'{ROOT}/review-slim'
JSON = f'{ROOT}/review-json'
PART = f'{ROOT}/review-partitioned'
MOVIE = f'{ROOT}/movie-slim'
EVIDENCE = Path('docs/evidence/spark')
MASTER_JSON = 'http://spark-master:8080/json/'
SCHEMA = StructType([
    StructField('movie_id', StringType()),
    StructField('score_tenths', IntegerType()),
    StructField('review_time_unix', LongType()),
    StructField('body_sentiment', StringType()),
])


# ---------- HDFS ----------

def size(spark, uri):
    path = spark._jvm.org.apache.hadoop.fs.Path(uri)
    fs = path.getFileSystem(spark._jsc.hadoopConfiguration())
    return int(fs.getContentSummary(path).getLength())


def exists(spark, uri):
    path = spark._jvm.org.apache.hadoop.fs.Path(uri)
    return path.getFileSystem(spark._jsc.hadoopConfiguration()).exists(path)


def files_under(spark, uri):
    path = spark._jvm.org.apache.hadoop.fs.Path(uri)
    fs = path.getFileSystem(spark._jsc.hadoopConfiguration())
    return [item.getPath().getName() for item in fs.listStatus(path)
            if not item.isDirectory() and not item.getPath().getName().startswith('_')]


def prepare(spark):
    if not exists(spark, SLIM):
        (spark.read.parquet(f'{BASE}/review')
         .select('movie_id', 'score_tenths', 'review_time_unix', 'body_sentiment')
         .write.mode('overwrite').parquet(SLIM))
    if not exists(spark, MOVIE):
        (spark.read.parquet(f'{BASE}/movie')
         .select('movie_id', 'release_year')
         .write.mode('overwrite').parquet(MOVIE))
    if not exists(spark, JSON):
        spark.read.parquet(SLIM).write.mode('overwrite').json(JSON)
    if not exists(spark, PART):
        spark.read.parquet(SLIM).write.mode('overwrite').partitionBy('score_tenths').parquet(PART)


# ---------- 指标采集 ----------

def http_json(url, timeout=15):
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read().decode('utf-8'))


def cluster_info(spark):
    """真实集群拓扑与 Executor 分配，不依赖命令行标签。"""
    context = spark.sparkContext
    info = {'master': context.master, 'app_id': context.applicationId,
            'default_parallelism': context.defaultParallelism}
    try:
        alive = [item for item in http_json(MASTER_JSON).get('workers', [])
                 if item.get('state') == 'ALIVE']
        info.update(alive_workers=len(alive),
                    total_cores=sum(item['cores'] for item in alive),
                    worker_memory_mb=sum(item['memory'] for item in alive))
    except Exception as error:
        info['master_error'] = repr(error)
    try:
        executors = [item for item in http_json(
            f'{context.uiWebUrl}/api/v1/applications/{context.applicationId}/executors')
            if item.get('id') != 'driver']
        info.update(executor_count=len(executors),
                    executor_cores=sum(item.get('totalCores', 0) for item in executors),
                    executor_memory_mb=round(sum(item.get('maxMemory', 0) for item in executors) / 1048576, 1))
    except Exception as error:
        info['executor_error'] = repr(error)
    return info


def stage_metrics(spark, group):
    """通过 Spark REST API 读取该次执行的 stage 指标（真实读取字节、Shuffle 字节、任务数）。"""
    context = spark.sparkContext
    tracker = context.statusTracker()
    stage_ids = set()
    for job_id in tracker.getJobIdsForGroup(group):
        job = tracker.getJobInfo(job_id)
        if job is not None:
            stage_ids.update(job.stageIds)
    if not stage_ids or not context.uiWebUrl:
        return {}
    try:
        payload = http_json(f'{context.uiWebUrl}/api/v1/applications/{context.applicationId}/stages')
    except Exception as error:
        return {'stage_error': repr(error)}
    picked = [item for item in payload if item['stageId'] in stage_ids]
    return {'tasks': sum(item.get('numTasks', 0) for item in picked),
            'input_bytes': sum(item.get('inputBytes', 0) for item in picked),
            'shuffle_read_bytes': sum(item.get('shuffleReadBytes', 0) for item in picked),
            'shuffle_write_bytes': sum(item.get('shuffleWriteBytes', 0) for item in picked),
            'executor_run_ms': sum(item.get('executorRunTime', 0) for item in picked)}


def digest(rows, ordered=True):
    data = [[str(value) for value in row] for row in rows]
    if not ordered:
        data = sorted(data)
    return sha256(json.dumps(data, ensure_ascii=False).encode('utf-8')).hexdigest()


def execute(spark, build, ordered=True, with_metrics=True):
    """构建计划并执行一次：返回耗时、结果摘要、最终执行计划与运行指标。"""
    frame = build()
    group = f'exp-{uuid.uuid4().hex[:10]}'
    context = spark.sparkContext
    context.setJobGroup(group, group)
    start = time.perf_counter()
    rows = [tuple(row) for row in frame.collect()]
    elapsed = (time.perf_counter() - start) * 1000
    context.setJobGroup('', '')
    record = dict(ms=round(elapsed, 3), rows=len(rows), digest=digest(rows, ordered),
                  plan=frame._jdf.queryExecution().executedPlan().toString())
    if with_metrics:
        runtime = stage_metrics(spark, group)
        if runtime:
            record['runtime'] = runtime
    return record


def measure(spark, builders, rounds, warmup=2, ordered=True):
    """按变体交替顺序计时，返回每个变体的原始样本列表。"""
    for _ in range(warmup):
        for build in builders.values():
            execute(spark, build, ordered, with_metrics=False)
    samples = {name: [] for name in builders}
    names = list(builders)
    for index in range(rounds):
        for name in (names if index % 2 == 0 else list(reversed(names))):
            samples[name].append(execute(spark, builders[name], ordered))
    return samples


def stats(samples):
    times = [item['ms'] for item in samples]
    return dict(samples_ms=times,
                median_ms=round(statistics.median(times), 3),
                mean_ms=round(statistics.fmean(times), 3),
                stdev_ms=round(statistics.pstdev(times), 3),
                min_ms=round(min(times), 3), max_ms=round(max(times), 3),
                rounds=len(times),
                digests=[item['digest'] for item in samples],
                rows=samples[-1]['rows'],
                plan=samples[-1]['plan'],
                runtime=samples[-1].get('runtime', {}))


def same_results(samples):
    digests = {item['digest'] for values in samples.values() for item in values}
    return len(digests) == 1


def plan_matches(variants, rules):
    """确认每个变体真的走了预期的物理算子，而不是优化器自动改写。"""
    return {name: all(marker in variants[name]['plan'] for marker in markers)
            for name, markers in rules.items()}


# ---------- 实验 ----------

def sp01(spark, rounds):
    json_base = spark.read.schema(SCHEMA).json(JSON)
    parquet_base = spark.read.parquet(SLIM)

    def scan(base):
        return base.groupBy('score_tenths').count().orderBy('score_tenths')

    samples = measure(spark, {'json': lambda: scan(json_base), 'parquet': lambda: scan(parquet_base)}, rounds)
    variants = {name: stats(values) for name, values in samples.items()}
    return dict(id='SP-01', title='JSON 与 Parquet 列式存储',
                variants=variants,
                rows_equal=same_results(samples),
                plan_checks=plan_matches(variants, {'json': ['FileScan json'],
                                                    'parquet': ['FileScan parquet']}),
                metrics={'json_bytes': size(spark, JSON), 'parquet_bytes': size(spark, SLIM),
                         'json_files': len(json_base.inputFiles()),
                         'parquet_files': len(parquet_base.inputFiles()),
                         'parquet_codec': spark.conf.get('spark.sql.parquet.compression.codec')})


def sp02(spark, rounds):
    full_base = spark.read.parquet(SLIM)
    part_base = spark.read.parquet(PART)

    def scan(base):
        return base.filter(F.col('score_tenths') == 10).groupBy().count()

    samples = measure(spark, {'full_scan': lambda: scan(full_base),
                              'partition_pruned': lambda: scan(part_base)}, rounds)
    variants = {name: stats(values) for name, values in samples.items()}
    partition = f'{PART}/score_tenths=10'
    return dict(id='SP-02', title='Parquet 分区裁剪',
                variants=variants,
                rows_equal=same_results(samples),
                plan_checks=plan_matches(variants, {
                    'full_scan': ['FileScan parquet', 'PartitionFilters: []'],
                    'partition_pruned': ['FileScan parquet', 'PartitionFilters: [isnotnull(score_tenths']}),
                metrics={'files_full_scan': len(full_base.inputFiles()),
                         'files_pruned': len(files_under(spark, partition)),
                         'stored_bytes_full_scan': size(spark, SLIM),
                         'stored_bytes_pruned': size(spark, partition),
                         'stored_bytes_partitioned_table': size(spark, PART)})


def sp03(spark, rounds):
    review_base = spark.read.parquet(SLIM)
    movie_base = spark.read.parquet(MOVIE)

    def build(join):
        return join.groupBy('release_year').count().orderBy('release_year')

    builders = {
        'shuffle_join': lambda: build(review_base.hint('merge').join(movie_base, 'movie_id')),
        'default_join': lambda: build(review_base.join(movie_base, 'movie_id')),
        'broadcast_join': lambda: build(review_base.join(F.broadcast(movie_base), 'movie_id')),
    }
    samples = measure(spark, builders, rounds)
    variants = {name: stats(values) for name, values in samples.items()}
    return dict(id='SP-03', title='Shuffle、默认与 Broadcast Join',
                variants=variants,
                rows_equal=same_results(samples),
                plan_checks=plan_matches(variants, {
                    'shuffle_join': ['SortMergeJoin'],
                    'default_join': ['BroadcastHashJoin'],
                    'broadcast_join': ['BroadcastHashJoin']}),
                metrics={'movie_bytes': size(spark, MOVIE),
                         'broadcast_threshold': spark.conf.get('spark.sql.autoBroadcastJoinThreshold')})


def sp04(spark, rounds):
    def monthly(frame):
        return (frame.groupBy(F.date_trunc('month', F.timestamp_seconds('review_time_unix')).alias('month'))
                .count().orderBy('month'))

    def cached_bytes(spark_context):
        entries = list(spark_context._jsc.sc().getRDDStorageInfo())
        return int(sum(item.memSize() + item.diskSize() for item in entries))

    for _ in range(2):
        spark.catalog.clearCache()
        execute(spark, lambda: monthly(spark.read.parquet(SLIM)), ordered=False, with_metrics=False)

    records = {'uncached': [], 'detail_cached': [], 'result_cached': []}
    build_ms = {'detail_cached': [], 'result_cached': []}
    cache_size = {}
    for _ in range(rounds):
        spark.catalog.clearCache()
        records['uncached'].append(execute(spark, lambda: monthly(spark.read.parquet(SLIM)),
                                          ordered=False, with_metrics=False))

        detail = spark.read.parquet(SLIM).persist(StorageLevel.MEMORY_AND_DISK)
        start = time.perf_counter()
        detail.count()
        build_ms['detail_cached'].append(round((time.perf_counter() - start) * 1000, 3))
        cache_size['detail_cached'] = cached_bytes(spark.sparkContext)
        records['detail_cached'].append(execute(spark, lambda: monthly(detail),
                                                ordered=False, with_metrics=False))
        detail.unpersist(blocking=True)

        spark.catalog.clearCache()
        materialized = monthly(spark.read.parquet(SLIM)).repartition(4).persist(StorageLevel.MEMORY_AND_DISK)
        start = time.perf_counter()
        materialized.count()
        build_ms['result_cached'].append(round((time.perf_counter() - start) * 1000, 3))
        cache_size['result_cached'] = cached_bytes(spark.sparkContext)
        records['result_cached'].append(execute(spark, lambda: materialized,
                                                ordered=False, with_metrics=False))
        materialized.unpersist(blocking=True)

    variants = {name: stats(values) for name, values in records.items()}
    uncached = variants['uncached']['median_ms']
    break_even = {}
    for name, values in build_ms.items():
        gain = uncached - variants[name]['median_ms']
        break_even[name] = (dict(build_median_ms=round(statistics.median(values), 3),
                                 build_samples_ms=values,
                                 queries=round(statistics.median(values) / gain, 3) if gain > 0 else None))
    return dict(id='SP-04', title='未缓存与 Cache/Persist',
                variants=variants,
                rows_equal=same_results(records),
                plan_checks=plan_matches(variants, {
                    'uncached': ['FileScan parquet'],
                    'detail_cached': ['InMemoryTableScan'],
                    'result_cached': ['InMemoryTableScan']}),
                metrics={'cache_size_bytes': cache_size, 'break_even': break_even,
                         'result_partitions': 4,
                         'default_parallelism': spark.sparkContext.defaultParallelism})


def sp05(spark, rounds, label):
    review_base = spark.read.parquet(SLIM)
    movie_base = spark.read.parquet(MOVIE)

    def query():
        return (review_base.join(F.broadcast(movie_base), 'movie_id')
                .groupBy('release_year').count().orderBy('release_year'))

    samples = measure(spark, {label: query}, rounds, warmup=3)
    return dict(id='SP-05', title='固定计算资源下的 Worker 拓扑对照',
                label=label,
                variants={label: stats(samples[label])},
                rows_equal=None,
                metrics=cluster_info(spark))


# ---------- 运行与对比 ----------

def run(args):
    spark = spark_session()
    spark.sparkContext.setLogLevel('WARN')
    prepare(spark)
    experiments = []
    if args.only in ('core', 'sp01'):
        experiments.append(sp01(spark, args.rounds))
    if args.only in ('core', 'sp02'):
        experiments.append(sp02(spark, args.rounds))
    if args.only in ('core', 'sp03'):
        experiments.append(sp03(spark, args.rounds))
    if args.only in ('core', 'sp04'):
        experiments.append(sp04(spark, args.rounds))
    if args.only == 'sp05':
        if not args.label:
            raise SystemExit('SP-05 需要 --label 指明拓扑')
        experiments.append(sp05(spark, args.rounds, args.label))

    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    output = Path(args.output) if args.output else EVIDENCE / f'run-{stamp}.json'
    if output.exists():
        raise SystemExit(f'拒绝覆盖已有实验记录：{output}')
    output.parent.mkdir(parents=True, exist_ok=True)
    result = dict(snapshot='bulk_20261215_v2',
                  generated_at=datetime.now(timezone.utc).isoformat(),
                  rounds=args.rounds, only=args.only, label=args.label,
                  cluster=cluster_info(spark), experiments=experiments,
                  sizes={'json': size(spark, JSON), 'slim_parquet': size(spark, SLIM),
                         'partitioned_parquet': size(spark, PART), 'movie_parquet': size(spark, MOVIE)})
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')

    failed = False
    for item in experiments:
        summary = {name: value['median_ms'] for name, value in item['variants'].items()}
        checks = item.get('plan_checks') or {}
        print(item['id'], item['title'], 'rows_equal=', item['rows_equal'],
              'plan_ok=', all(checks.values()) if checks else None, summary)
        failed = failed or item['rows_equal'] is False or (bool(checks) and not all(checks.values()))
    print('record:', output)
    spark.stop()
    if failed:
        raise SystemExit(1)


def compare(args):
    files = sorted(EVIDENCE.glob('run-*.json'))
    if not files:
        raise SystemExit(f'没有找到实验记录：{EVIDENCE}')
    runs = [json.loads(path.read_text(encoding='utf-8')) for path in files]
    experiments = {}
    for path, record in zip(files, runs):
        for item in record['experiments']:
            experiments.setdefault(item['id'], []).append((path.name, item))

    summary = {}
    for experiment_id, entries in experiments.items():
        samples = {}
        digests = set()
        plans = {}
        runtime = {}
        for _, item in entries:
            for name, value in item['variants'].items():
                samples.setdefault(name, []).extend(
                    {'ms': ms, 'digest': value['digests'][index]} for index, ms in enumerate(value['samples_ms']))
                digests.update(value['digests'])
                plans[name] = value['plan']
                runtime[name] = value['runtime']
        variants = {}
        for name, values in samples.items():
            times = [item['ms'] for item in values]
            variants[name] = dict(median_ms=round(statistics.median(times), 3),
                                  mean_ms=round(statistics.fmean(times), 3),
                                  stdev_ms=round(statistics.pstdev(times), 3),
                                  samples=len(times),
                                  sample_ms=times,
                                  runtime=runtime.get(name, {}))
        summary[experiment_id] = dict(title=entries[0][1]['title'],
                                      runs=sorted({name for name, _ in entries}),
                                      labels=sorted({item.get('label', '') for _, item in entries}),
                                      variants=variants,
                                      consistent=len(digests) == 1,
                                      digests=sorted(digests),
                                      plans=plans,
                                      metrics=[item['metrics'] for _, item in entries])

    output = EVIDENCE / 'comparison.json'
    payload = dict(generated_at=datetime.now(timezone.utc).isoformat(),
                   source=[path.name for path in files],
                   experiments=summary)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')

    lines = ['# Spark 专项实验汇总', '',
             f'- 数据来源：{len(files)} 份独立记录（{", ".join(path.name for path in files)}）',
             f'- 汇总时间：{payload["generated_at"]}', '']
    for experiment_id, item in summary.items():
        lines.append(f'## {experiment_id} {item["title"]}')
        lines.append('')
        lines.append('| 方案 | 样本数 | 中位数 ms | 均值 ms | 标准差 ms |')
        lines.append('|---|---:|---:|---:|---:|')
        for name, value in item['variants'].items():
            lines.append(f'| {name} | {value["samples"]} | {value["median_ms"]} | '
                         f'{value["mean_ms"]} | {value["stdev_ms"]} |')
        status = '一致' if item['consistent'] else '不一致'
        lines.append('')
        lines.append(f'- 结果摘要：{status}（共 {len(item["digests"])} 种结果摘要）')
        lines.append(f'- 参与记录：{", ".join(item["runs"])}')
        lines.append('')
    (EVIDENCE / 'comparison.md').write_text('\n'.join(lines), encoding='utf-8')

    for experiment_id, item in summary.items():
        print(experiment_id, 'consistent=', item['consistent'],
              {name: value['median_ms'] for name, value in item['variants'].items()})
    print('comparison:', output)

    failed = any(not item['consistent'] for item in summary.values())
    if 'SP-05' in summary and len(summary['SP-05']['labels']) < 2:
        print('SP-05 只有一种拓扑，无法对照')
        failed = True
    if failed:
        raise SystemExit(1)


def main():
    parser = argparse.ArgumentParser(description='运行 Spark 专项优化实验')
    parser.add_argument('mode', choices=['run', 'compare'])
    parser.add_argument('--rounds', type=int, default=5)
    parser.add_argument('--only', default='core', choices=['core', 'sp01', 'sp02', 'sp03', 'sp04', 'sp05'])
    parser.add_argument('--label', default='')
    parser.add_argument('--output', default='')
    args = parser.parse_args()
    if args.mode == 'run':
        run(args)
    else:
        compare(args)


if __name__ == '__main__':
    main()