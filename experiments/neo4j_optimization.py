"""Neo4j 图查询专项优化实验 NG-01～NG-04。

实验纪律：
1. 不修改正式快照的数据与已有索引；NG-01 的临时索引带 `exp_` 前缀，用 try/finally 保证删除，
   实验前若已存在同名索引则直接中止，不删除来源不明的索引；
2. 每个样本重新提交查询，正式计时前预热 2 轮，同组变体按正序 / 逆序交替；
3. 每轮保存返回结果摘要，跨轮、跨方案、跨记录必须完全一致，否则退出码为 1；
4. 另用独立基准校验业务结果：NG-01/02/04 对照冻结快照的期望值，NG-03 对照 PostgreSQL 同口径执行；
5. PROFILE 单独执行、只用于采集 DB Hits / Rows / 算子序列，与计时分开，不混入样本；
6. 记录优化前后实际命中的物理算子，确认两者确实走了不同计划；
7. 结果写入 docs/evidence/neo4j/run-<时间戳>.json，文件名不可覆盖。
"""
import argparse
import json
import os
import statistics
import time
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from warehouse.backends import Postgres, neo_driver
from warehouse.queries import parameters, statement

SNAPSHOT = os.getenv('WAREHOUSE_SNAPSHOT', 'bulk_20261215_v2')
EVIDENCE = Path('docs/evidence/neo4j')
INDEX = 'exp_movie_release_year'
YEAR = 2005
ACTOR = 'John Wayne'
GENRE = 'Action'
RATINGS = parameters('ratings', {'minimum': 30, 'positive': 0, 'limit': 50})

# 冻结快照上的业务基准值，用于校验查询口径而不只是比较两个变体是否互相一致。
# NG-02：John Wayne 共 64 条 CREDIT（starring 60 / cast 1 / director 3），去重后 61 部电影。
EXPECTED = {'NG-01': 613, 'NG-02': 4169, 'NG-04': 157072}
ALL_EXPERIMENTS = ('NG-01', 'NG-02', 'NG-03', 'NG-04')
ONLY_ALIASES = {'ng01': 'NG-01', 'ng02': 'NG-02', 'ng03': 'NG-03', 'ng04': 'NG-04'}
BASELINE, OPTIMIZED = 'baseline', 'optimized'

YEAR_QUERY = '''MATCH (m:Movie {snapshot:$snapshot}) WHERE m.release_year = $year
                RETURN count(*) AS n'''
MOVIE_FIRST = '''MATCH (m:Movie {snapshot:$snapshot})<-[:REVIEWS]-(r:Review)
                 WITH m, count(r) AS n
                 MATCH (p:Person {snapshot:$snapshot, person_name:$name})-[c:CREDIT]->(m)
                 WHERE c.role IN ['cast','starring']
                 WITH DISTINCT m, n
                 RETURN sum(n) AS n'''
ACTOR_FIRST = '''MATCH (p:Person {snapshot:$snapshot, person_name:$name})-[c:CREDIT]->(m:Movie {snapshot:$snapshot})
                 WHERE c.role IN ['cast','starring']
                 WITH DISTINCT m
                 MATCH (m)<-[:REVIEWS]-(r:Review)
                 RETURN count(r) AS n'''
GENRE_AFTER = '''MATCH (m:Movie {snapshot:$snapshot})<-[:REVIEWS]-(r:Review)
                 WITH m, count(r) AS n
                 MATCH (m)-[:IN_GENRE]->(g:Genre {snapshot:$snapshot, genre:$genre})
                 RETURN sum(n) AS n'''
GENRE_FIRST = '''MATCH (g:Genre {snapshot:$snapshot, genre:$genre})<-[:IN_GENRE]-(m:Movie {snapshot:$snapshot})
                 MATCH (m)<-[:REVIEWS]-(r:Review)
                 RETURN count(r) AS n'''


# ---------- 采集 ----------

def digest(rows):
    data = [[str(value) for value in row.values()] for row in rows]
    return sha256(json.dumps(data, ensure_ascii=False).encode('utf-8')).hexdigest()


def execute(session, text, params):
    start = time.perf_counter()
    rows = session.run(text, snapshot=SNAPSHOT, **params).data()
    elapsed = (time.perf_counter() - start) * 1000
    return dict(ms=round(elapsed, 3), rows=len(rows), digest=digest(rows))


def flatten(node, depth=0, parent=None, out=None):
    """把 PROFILE 计划树压平成算子列表，保留深度与父算子以便还原嵌套关系。"""
    out = [] if out is None else out
    operator = node.get('operatorType', '?').split('@')[0]
    out.append(dict(operator=operator, parent=parent, depth=depth,
                    db_hits=node.get('dbHits') or 0,
                    rows=node.get('rows') or 0,
                    page_cache_hits=node.get('pageCacheHits') or 0,
                    page_cache_misses=node.get('pageCacheMisses') or 0))
    for child in node.get('children', []):
        flatten(child, depth + 1, operator, out)
    return out


def profile(session, text, params):
    """单独执行一次 PROFILE，采集每算子的 DB Hits / Rows / Page Cache。"""
    result = session.run('PROFILE ' + text, snapshot=SNAPSHOT, **params)
    rows = result.data()
    plan = result.consume().metadata.get('profile') or {}
    operators = flatten(plan)
    return dict(rows=len(rows), digest=digest(rows),
                db_hits=sum(item['db_hits'] for item in operators),
                rows_produced=sum(item['rows'] for item in operators),
                page_cache_hits=sum(item['page_cache_hits'] for item in operators),
                page_cache_misses=sum(item['page_cache_misses'] for item in operators),
                operators=[item['operator'] for item in operators],
                operators_detail=operators,
                plan_text=(plan.get('args') or {}).get('string-representation', ''))


def time_rounds(session, text, params, rounds, warmup=2):
    for _ in range(warmup):
        execute(session, text, params)
    return [execute(session, text, params) for _ in range(rounds)]


def measure(session, builders, rounds, warmup=2):
    """两个变体交替顺序计时，避免单一方案总是获得更好的缓存状态。"""
    for _ in range(warmup):
        for text, params in builders.values():
            execute(session, text, params)
    samples = {name: [] for name in builders}
    names = list(builders)
    for index in range(rounds):
        for name in (names if index % 2 == 0 else list(reversed(names))):
            samples[name].append(execute(session, *builders[name]))
    return samples


def stats(samples, profile_record):
    times = [item['ms'] for item in samples]
    return dict(samples_ms=times,
                median_ms=round(statistics.median(times), 3),
                mean_ms=round(statistics.fmean(times), 3),
                stdev_ms=round(statistics.pstdev(times), 3),
                min_ms=round(min(times), 3), max_ms=round(max(times), 3),
                rounds=len(times),
                digests=[item['digest'] for item in samples],
                rows=samples[-1]['rows'],
                profile=profile_record)


def same_results(samples):
    return len({item['digest'] for values in samples.values() for item in values}) == 1


def plan_checks(variants, rules):
    """按算子名确认变体走到了预期计划：必须出现 required，且不得出现 forbidden。"""
    result = {}
    for name, (required, forbidden) in rules.items():
        operators = variants[name]['profile']['operators']
        result[name] = (all(marker in operators for marker in required)
                        and not any(marker in operators for marker in forbidden))
    return result


def plans_differ(variants):
    shapes = {name: tuple(value['profile']['operators']) for name, value in variants.items()}
    return len(set(shapes.values())) == len(shapes)


def single_value(session, text, params):
    rows = session.run(text, snapshot=SNAPSHOT, **params).data()
    if len(rows) != 1 or len(rows[0]) != 1:
        raise SystemExit(f'业务基准校验失败：结果不是单行单列：{rows[:3]}')
    return list(rows[0].values())[0]


def postgres_digest(text, params):
    """用 PostgreSQL 同口径执行一次，作为 Neo4j 结果的独立基准。"""
    backend = Postgres('etl', SNAPSHOT)
    try:
        return digest(backend.fetch(text, params))
    finally:
        backend.close()


def verification(experiment_id, observed):
    expected = EXPECTED[experiment_id]
    return dict(kind='expected_value', expected=expected, observed=observed,
                passed=observed == expected)


# ---------- 环境 ----------

def index_names(session):
    return sorted(row['name'] for row in
                  session.run('SHOW INDEXES YIELD name RETURN name').data())


def environment(session):
    version = session.run('CALL dbms.components() YIELD name, versions, edition '
                          'RETURN name, versions, edition').data()
    counts = session.run('''MATCH (w:WarehouseSnapshot {id:$snapshot, ready:true})
                            RETURN w.token AS token, w.version AS version, w.counts AS counts''',
                         snapshot=SNAPSHOT).data()
    return dict(server=version, snapshot=counts[0] if counts else {},
                indexes=index_names(session))


# ---------- 实验 ----------

def ng01(session, rounds):
    """属性索引：同一查询在建索引前后对比，临时索引用 try/finally 保证删除。"""
    before = index_names(session)
    if INDEX in before:
        raise SystemExit(f'已存在同名索引 {INDEX}，来源不明，实验中止（不自动删除）')

    created = False
    try:
        baseline_samples = time_rounds(session, YEAR_QUERY, {'year': YEAR}, rounds)
        baseline_profile = profile(session, YEAR_QUERY, {'year': YEAR})

        start = time.perf_counter()
        session.run(f'CREATE INDEX {INDEX} FOR (m:Movie) ON (m.snapshot, m.release_year)').consume()
        created = True
        session.run('CALL db.awaitIndexes(600)').consume()
        build_ms = round((time.perf_counter() - start) * 1000, 3)
        after_create = index_names(session)

        optimized_samples = time_rounds(session, YEAR_QUERY, {'year': YEAR}, rounds)
        optimized_profile = profile(session, YEAR_QUERY, {'year': YEAR})
    finally:
        if created:
            session.run(f'DROP INDEX {INDEX} IF EXISTS').consume()
    after_drop = index_names(session)

    samples = {'baseline': baseline_samples, 'optimized': optimized_samples}
    variants = {'baseline': stats(baseline_samples, baseline_profile),
                'optimized': stats(optimized_samples, optimized_profile)}
    return dict(id='NG-01', title='电影年份属性索引：无索引与有索引',
                variants=variants,
                rows_equal=same_results(samples),
                plan_checks=plan_checks(variants, {
                    'baseline': (['NodeByLabelScan', 'Filter'], ['NodeIndexSeek']),
                    'optimized': (['NodeIndexSeek'], ['NodeByLabelScan'])}),
                plans_differ=plans_differ(variants),
                verification=verification('NG-01', single_value(session, YEAR_QUERY, {'year': YEAR})),
                metrics={'parameter': {'release_year': YEAR},
                         'index': INDEX,
                         'index_build_ms': build_ms,
                         'index_present_after_create': INDEX in after_create,
                         'index_dropped': INDEX not in after_drop,
                         'index_restored': after_drop == before,
                         'queries': {'baseline': YEAR_QUERY, 'optimized': YEAR_QUERY},
                         'indexes_before': before, 'indexes_after': after_drop})


def ng02(session, rounds):
    """图遍历起点：从全部电影聚合评论 vs 从演员直接展开。

    `CREDIT` 的 role 含 cast / starring / director，同一人物可在同一部电影上拥有
    多条关系，因此两个变体都限定演员角色并按电影去重，避免重复累计评论。
    """
    builders = {'baseline': (MOVIE_FIRST, {'name': ACTOR}),
                'optimized': (ACTOR_FIRST, {'name': ACTOR})}
    samples = measure(session, builders, rounds)
    variants = {name: stats(values, profile(session, *builders[name]))
                for name, values in samples.items()}
    return dict(id='NG-02', title='图遍历起点：电影出发与演员出发',
                variants=variants,
                rows_equal=same_results(samples),
                plan_checks=plan_checks(variants, {
                    'baseline': (['NodeByLabelScan', 'OrderedAggregation'], []),
                    'optimized': (['NodeIndexSeek', 'Distinct'], ['NodeByLabelScan'])}),
                plans_differ=plans_differ(variants),
                verification=verification('NG-02', single_value(session, ACTOR_FIRST, {'name': ACTOR})),
                metrics={'parameter': {'person_name': ACTOR},
                         'role_filter': "['cast','starring']",
                         'note': '两个变体统计同一演员参演电影的评论总数，按电影去重',
                         'queries': {'baseline': MOVIE_FIRST, 'optimized': ACTOR_FIRST}})


def ng03(session, rounds):
    """预聚合：实时遍历评论 vs 读取电影节点上的预聚合属性。"""
    builders = {'baseline': (statement('ratings', 'neo4j', 'baseline'), RATINGS),
                'optimized': (statement('ratings', 'neo4j', 'optimized'), RATINGS)}
    samples = measure(session, builders, rounds)
    variants = {name: stats(values, profile(session, *builders[name]))
                for name, values in samples.items()}
    neo_rows = session.run(builders['optimized'][0], snapshot=SNAPSHOT, **RATINGS).data()
    pg_digest = postgres_digest(statement('ratings', 'postgres', 'optimized'), RATINGS)
    return dict(id='NG-03', title='实时遍历评论与预聚合属性',
                variants=variants,
                rows_equal=same_results(samples),
                plan_checks=plan_checks(variants, {
                    'baseline': (['OptionalExpand(All)'], []),
                    'optimized': (['NodeByLabelScan'],
                                  ['Expand(All)', 'Expand(Into)', 'OptionalExpand(All)'])}),
                plans_differ=plans_differ(variants),
                verification=dict(kind='cross_engine_digest', expected=pg_digest,
                                  observed=digest(neo_rows),
                                  passed=digest(neo_rows) == pg_digest),
                metrics={'parameter': RATINGS,
                         'query': 'ratings（电影评分与高分评论）',
                         'aggregate_property': 'movie_stats: review_count / scored_count / score_sum / positive_count',
                         'queries': {'baseline': builders['baseline'][0],
                                     'optimized': builders['optimized'][0]}})


def ng04(session, rounds):
    """类型过滤位置：先遍历全部评论再按类型过滤 vs 先约束类型再遍历评论。"""
    builders = {'baseline': (GENRE_AFTER, {'genre': GENRE}),
                'optimized': (GENRE_FIRST, {'genre': GENRE})}
    samples = measure(session, builders, rounds)
    variants = {name: stats(values, profile(session, *builders[name]))
                for name, values in samples.items()}
    return dict(id='NG-04', title='类型过滤位置：先遍历后过滤与先过滤后遍历',
                variants=variants,
                rows_equal=same_results(samples),
                plan_checks=plan_checks(variants, {
                    'baseline': (['NodeByLabelScan', 'OrderedAggregation'], []),
                    'optimized': (['NodeUniqueIndexSeek'], ['NodeByLabelScan'])}),
                plans_differ=plans_differ(variants),
                verification=verification('NG-04', single_value(session, GENRE_FIRST, {'genre': GENRE})),
                metrics={'parameter': {'genre': GENRE},
                         'note': '两个变体统计同一类型的评论总数',
                         'queries': {'baseline': GENRE_AFTER, 'optimized': GENRE_FIRST}})


# ---------- 运行与对比 ----------

def run(args):
    driver = neo_driver()
    session = driver.session()
    try:
        experiments = []
        if args.only in ('core', 'ng01'):
            experiments.append(ng01(session, args.rounds))
        if args.only in ('core', 'ng02'):
            experiments.append(ng02(session, args.rounds))
        if args.only in ('core', 'ng03'):
            experiments.append(ng03(session, args.rounds))
        if args.only in ('core', 'ng04'):
            experiments.append(ng04(session, args.rounds))

        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        output = Path(args.output) if args.output else EVIDENCE / f'run-{stamp}.json'
        if output.exists():
            raise SystemExit(f'拒绝覆盖已有实验记录：{output}')
        output.parent.mkdir(parents=True, exist_ok=True)
        result = dict(snapshot=SNAPSHOT,
                      generated_at=datetime.now(timezone.utc).isoformat(),
                      rounds=args.rounds, only=args.only,
                      environment=environment(session),
                      experiments=experiments)
        result['environment']['indexes'] = index_names(session)
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')

        failed = False
        for item in experiments:
            summary = {name: value['median_ms'] for name, value in item['variants'].items()}
            checks = item.get('plan_checks') or {}
            print(item['id'], item['title'], 'rows_equal=', item['rows_equal'],
                  'plan_ok=', all(checks.values()), 'plans_differ=', item['plans_differ'],
                  summary)
            check = item['verification']
            print(f'  业务基准 {check["kind"]}: expected={check["expected"]} '
                  f'observed={check["observed"]} passed={check["passed"]}')
            if item['id'] == 'NG-01':
                print('  index build ms=', item['metrics']['index_build_ms'],
                      'dropped=', item['metrics']['index_dropped'],
                      'restored=', item['metrics']['index_restored'])
            failed = (failed or item['rows_equal'] is False or not all(checks.values())
                      or not item['plans_differ'] or not check['passed']
                      or (item['id'] == 'NG-01' and not item['metrics']['index_restored']))
        print('record:', output)
        if failed:
            raise SystemExit(1)
    finally:
        session.close()
        driver.close()


def intended_experiments(runs):
    """按每份记录的 --only 声明，得出本批次应当包含的实验编号。"""
    declared = set()
    for run in runs:
        only = run.get('only', 'core')
        declared.update(ALL_EXPERIMENTS if only == 'core' else (ONLY_ALIASES[only],))
    return declared


def validate_batch(runs):
    """批次级校验：快照身份、引擎版本、行数、轮数。"""
    issues = []
    environments = [run.get('environment') or {} for run in runs]
    snapshots = {run.get('snapshot') for run in runs}
    tokens = {(environment.get('snapshot') or {}).get('token') for environment in environments}
    counts = {json.dumps((environment.get('snapshot') or {}).get('counts'), sort_keys=True)
              for environment in environments}
    versions = {json.dumps(environment.get('server'), sort_keys=True) for environment in environments}
    rounds = {run.get('rounds') for run in runs}
    if len(snapshots) != 1 or not all(isinstance(name, str) and name.strip() for name in snapshots):
        issues.append(f'快照名称缺失或不一致：{sorted(map(str, snapshots))}')
    if len(tokens) != 1 or not all(isinstance(token, str) and token.strip() for token in tokens):
        issues.append(f'快照 token 缺失或不一致：{sorted(map(str, tokens))}')
    if len(counts) != 1 or counts <= {'null', '{}', '""'}:
        issues.append('各记录的快照行数缺失、为空或不一致')
    if len(versions) != 1 or versions <= {'null'}:
        issues.append('数据库版本缺失或不一致')
    if len(rounds) != 1 or min(rounds) < 5:
        issues.append(f'轮数不一致或少于 5 轮：{sorted(rounds)}')
    return issues


def validate_record(name, record, issues):
    """单份记录校验：实验编号不重复，且与自身 --only 声明一致。"""
    ids = [item.get('id') for item in record.get('experiments') or []]
    if len(ids) != len(set(ids)):
        issues.append(f'{name} 存在重复实验编号：{ids}')
    declared = intended_experiments([record])
    if set(ids) != declared:
        issues.append(f'{name} 的实验集合与声明不一致：实测 {sorted(map(str, ids))}，'
                      f'声明 {sorted(declared)}')


def compare(args):
    batch = Path(args.batch) if args.batch else EVIDENCE
    files = sorted(batch.glob('run-*.json'))
    if not files:
        raise SystemExit(f'没有找到实验记录：{batch}')
    runs = [json.loads(path.read_text(encoding='utf-8')) for path in files]

    issues = validate_batch(runs)
    collected = {}
    for path, record in zip(files, runs):
        validate_record(path.name, record, issues)
        for item in record['experiments']:
            collected.setdefault(item['id'], []).append((path.name, record, item))

    missing = intended_experiments(runs) - set(collected)
    if missing:
        issues.append(f'缺少实验：{sorted(missing)}')

    summary = {}
    for experiment_id, entries in collected.items():
        samples = {}
        digests = set()
        profiles = {}
        for _, record, item in entries:
            checks = item.get('plan_checks') or {}
            if not checks or not all(checks.values()):
                issues.append(f'{experiment_id} 执行计划校验失败：{checks}')
            if not item.get('plans_differ'):
                issues.append(f'{experiment_id} 两个变体计划相同')
            if set(item.get('variants') or {}) != {BASELINE, OPTIMIZED}:
                issues.append(f'{experiment_id} 变体不完整：'
                              f'{sorted(map(str, (item.get("variants") or {})))}')
            for name, value in item['variants'].items():
                times = value.get('samples_ms') or []
                sample_digests = value.get('digests') or []
                if len(times) != record['rounds'] or len(sample_digests) != record['rounds']:
                    issues.append(f'{experiment_id} {name} 样本数与声明轮数不一致'
                                  f'（耗时 {len(times)}，摘要 {len(sample_digests)}，'
                                  f'声明 {record["rounds"]}）')
                if not all(isinstance(ms, (int, float)) and ms > 0 for ms in times):
                    issues.append(f'{experiment_id} {name} 存在非正耗时样本')
                profile = value.get('profile') or {}
                if not profile.get('db_hits'):
                    issues.append(f'{experiment_id} {name} 缺少 PROFILE 的 DB Hits')
                if len(times) != len(sample_digests):
                    continue
                samples.setdefault(name, []).extend(
                    {'ms': ms, 'digest': sample_digests[index]}
                    for index, ms in enumerate(times))
                digests.update(sample_digests)
                profiles[name] = value.get('profile') or {}
        if set(samples) != {BASELINE, OPTIMIZED}:
            issues.append(f'{experiment_id} 缺少 baseline 或 optimized 变体')
            continue
        raw = {}
        variants = {}
        for name, values in samples.items():
            times = [item['ms'] for item in values]
            raw[name] = times
            variants[name] = dict(median_ms=round(statistics.median(times), 3),
                                  mean_ms=round(statistics.fmean(times), 3),
                                  stdev_ms=round(statistics.pstdev(times), 3),
                                  min_ms=round(min(times), 3), max_ms=round(max(times), 3),
                                  samples=len(times), sample_ms=times,
                                  db_hits=profiles[name]['db_hits'],
                                  rows_produced=profiles[name]['rows_produced'],
                                  page_cache_hits=profiles[name]['page_cache_hits'],
                                  page_cache_misses=profiles[name]['page_cache_misses'],
                                  operators=profiles[name]['operators'],
                                  plan_text=profiles[name]['plan_text'])
        baseline, optimized = BASELINE, OPTIMIZED
        # 加速比用未舍入的原始中位数计算，避免二次舍入
        speedup = round(statistics.median(raw[baseline]) / statistics.median(raw[optimized]), 3)
        hits_ratio = round(variants[baseline]['db_hits'] / variants[optimized]['db_hits'], 3)
        queries = {json.dumps(item['metrics'].get('queries'), sort_keys=True)
                   for _, _, item in entries}
        params = {json.dumps(item['metrics'].get('parameter'), sort_keys=True)
                  for _, _, item in entries}
        checks_list = [item.get('verification') or {} for _, _, item in entries]
        verified = all(check.get('passed') for check in checks_list)
        if len(entries) < 2:
            issues.append(f'{experiment_id} 只有 {len(entries)} 份独立记录')
        if len(queries) != 1:
            issues.append(f'{experiment_id} 各记录使用的查询文本不一致')
        if len(params) != 1:
            issues.append(f'{experiment_id} 各记录使用的查询参数不一致：{sorted(params)}')
        if not verified:
            issues.append(f'{experiment_id} 业务基准校验未通过')
        summary[experiment_id] = dict(
            title=entries[0][2]['title'],
            runs=sorted({name for name, _, _ in entries}),
            variants=variants, baseline=baseline, optimized=optimized,
            speedup=speedup, db_hits_ratio=hits_ratio,
            consistent=len(digests) == 1,
            digests=sorted(digests),
            verification=entries[0][2].get('verification') or {},
            verified=verified,
            plan_checks=[item['plan_checks'] for _, _, item in entries],
            plans_differ=all(item['plans_differ'] for _, _, item in entries),
            metrics=[item['metrics'] for _, _, item in entries])

    for run in runs:
        for item in run['experiments']:
            metrics = item['metrics']
            if item['id'] == 'NG-01' and not (metrics.get('index_dropped')
                                              and metrics.get('index_present_after_create')
                                              and metrics.get('index_restored')):
                issues.append('NG-01 临时索引状态异常')

    failed = any(not item['consistent'] or not item['plans_differ'] or not item['verified']
                 for item in summary.values())
    if issues or failed:
        for problem in issues:
            print('问题：', problem)
        print('校验未通过，汇总文件未写入，保留上一份有效结果')
        raise SystemExit(1)

    rounds = sorted({run['rounds'] for run in runs})
    payload = dict(generated_at=datetime.now(timezone.utc).isoformat(),
                   snapshot=runs[-1]['snapshot'],
                   series=[json.dumps(run['environment']['server'], sort_keys=True)
                           for run in runs[:1]],
                   rounds=rounds,
                   batch=str(batch),
                   source=[path.name for path in files],
                   issues=issues,
                   experiments=summary)
    batch.mkdir(parents=True, exist_ok=True)
    (batch / 'comparison.json').write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')

    lines = ['# Neo4j 专项实验汇总', '',
             f'- 快照：`{payload["snapshot"]}`',
             f'- 实验批次：`{batch}`',
             f'- 数据来源：{len(files)} 份独立记录（{", ".join(path.name for path in files)}）',
             f'- 汇总时间：{payload["generated_at"]}', '',
             '| 编号 | 实验 | 对照中位数 ms | 优化中位数 ms | 加速比 | DB Hits 降幅 | 结果一致 | 业务基准 |',
             '|---|---|---:|---:|---:|---:|---|---|']
    for experiment_id, item in summary.items():
        baseline = item['variants'][item['baseline']]
        optimized = item['variants'][item['optimized']]
        lines.append(f'| {experiment_id} | {item["title"]} | {baseline["median_ms"]} | '
                     f'{optimized["median_ms"]} | {item["speedup"]}× | '
                     f'{item["db_hits_ratio"]}× | {"✅" if item["consistent"] else "❌"} | '
                     f'{"✅" if item["verified"] else "❌"} |')
    lines.append('')
    for experiment_id, item in summary.items():
        lines.append(f'## {experiment_id} {item["title"]}')
        lines.append('')
        lines.append('| 方案 | 样本数 | 中位数 ms | 均值 ms | 标准差 ms | DB Hits | 计划产出 Rows | Page Cache 命中/未命中 |')
        lines.append('|---|---:|---:|---:|---:|---:|---:|---:|')
        for name, value in item['variants'].items():
            cache = ('N/A' if not value['page_cache_hits'] and not value['page_cache_misses']
                     else f'{value["page_cache_hits"]}/{value["page_cache_misses"]}')
            lines.append(f'| {name} | {value["samples"]} | {value["median_ms"]} | '
                         f'{value["mean_ms"]} | {value["stdev_ms"]} | {value["db_hits"]} | '
                         f'{value["rows_produced"]} | {cache} |')
        lines.append('')
        check = item['verification']
        if check.get('kind') == 'cross_engine_digest':
            detail = (f'PostgreSQL 摘要 `{check["expected"][:16]}…` vs '
                      f'Neo4j `{check["observed"][:16]}…`')
        elif check:
            detail = f'期望 {check["expected"]}，实测 {check["observed"]}'
        else:
            detail = '记录中没有基准校验字段'
        lines.append(f'- 业务基准校验：{"通过" if item["verified"] else "失败"}（{detail}）')
        lines.append(f'- 计划差异：{"是" if item["plans_differ"] else "否"}；'
                     f'结果摘要 {"一致" if item["consistent"] else "不一致"}'
                     f'（共 {len(item["digests"])} 种）')
        lines.append(f'- 参与记录：{", ".join(item["runs"])}')
        lines.append('')
    (batch / 'comparison.md').write_text('\n'.join(lines), encoding='utf-8')

    for experiment_id, item in summary.items():
        print(experiment_id, 'consistent=', item['consistent'],
              'plans_differ=', item['plans_differ'], 'verified=', item['verified'],
              {name: value['median_ms'] for name, value in item['variants'].items()})
    print('checks:', 'all passed')
    print('comparison:', batch / 'comparison.json')


def main():
    parser = argparse.ArgumentParser(description='运行 Neo4j 专项优化实验')
    parser.add_argument('mode', choices=['run', 'compare'])
    parser.add_argument('--rounds', type=int, default=5)
    parser.add_argument('--only', default='core', choices=['core', 'ng01', 'ng02', 'ng03', 'ng04'])
    parser.add_argument('--output', default='')
    parser.add_argument('--batch', default='', help='compare 读取的批次目录，默认 docs/evidence/neo4j')
    args = parser.parse_args()
    if args.mode == 'run':
        run(args)
    else:
        compare(args)


if __name__ == '__main__':
    main()