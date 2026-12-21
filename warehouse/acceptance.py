"""验收记录与界面返回的离线校验。

`check_report` 不信任记录里的 `consistent` / `complete` 标记，而是自己把 6 份
实际返回结果重新比较一遍；同时核对用例清单、模板、规范化参数、引擎矩阵、
错误字段、样本数与耗时。
"""
import argparse
import json
import sys
from pathlib import Path
from statistics import median

from .queries import QUERIES, parameters

ENGINES = ('postgres', 'spark', 'neo4j')
PROFILES = ('baseline', 'optimized')
MAX_MS = 3_600_000


def load_spec(path='config/warehouse_workload.json'):
    """用例清单 → {id: (query, 规范化参数)}，任何一条配置非法都直接报错。"""
    data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    spec = {}
    for case in data:
        query = case.get('query')
        if query not in QUERIES:
            raise ValueError(f'未知查询模板 {query}')
        if case['id'] in spec:
            raise ValueError(f'重复用例 {case["id"]}')
        spec[case['id']] = (query, parameters(query, case.get('parameters') or {}))
    return spec


def expected_ids(path='config/warehouse_workload.json'):
    return list(load_spec(path))


def rows_key(rows):
    return sorted(json.dumps(row, ensure_ascii=False, sort_keys=True, default=str) for row in rows)


def check_answer(answer, year=2001, movies=542):
    """校验一次 release_year 查询：三引擎两模式、单行结果、耗时字段齐全。"""
    problems = []
    if not answer.get('complete'):
        problems.append('complete is not true')
    if not answer.get('consistent'):
        problems.append('consistent is not true')
    results = answer.get('results') or []
    if len(results) != len(ENGINES) * len(PROFILES):
        problems.append(f'expected 6 results, got {len(results)}')
    for engine in ENGINES:
        for profile in PROFILES:
            found = [item for item in results
                     if item.get('engine') == engine and item.get('profile') == profile]
            if len(found) != 1:
                problems.append(f'{engine}/{profile}: expected 1 result, got {len(found)}')
                continue
            item = found[0]
            rows = item.get('rows') or []
            if item.get('error'):
                problems.append(f'{engine}/{profile}: {item["error"]}')
            if item.get('row_count') != 1 or len(rows) != 1:
                problems.append(f'{engine}/{profile}: expected 1 row, got {len(rows)}')
            if rows and (rows[0].get('release_year') != year or rows[0].get('movie_count') != movies):
                problems.append(f'{engine}/{profile}: unexpected row {rows[0]}')
            if not isinstance(item.get('median_ms'), (int, float)) or item['median_ms'] < 0:
                problems.append(f'{engine}/{profile}: invalid median_ms')
            samples = item.get('samples_ms') or []
            if not samples or not all(isinstance(value, (int, float)) for value in samples):
                problems.append(f'{engine}/{profile}: invalid samples_ms')
    return problems


def _check_timing(name, item, repeats, problems):
    samples = item.get('samples_ms')
    if not isinstance(samples, list) or len(samples) != repeats:
        problems.append(f'{name}: samples_ms 数量应为 {repeats}，实际 {len(samples or [])}')
        return
    if not all(isinstance(value, (int, float)) and not isinstance(value, bool)
               and 0 <= value <= MAX_MS for value in samples):
        problems.append(f'{name}: samples_ms 含非法耗时')
        return
    value = item.get('median_ms')
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 <= value <= MAX_MS:
        problems.append(f'{name}: 非法 median_ms')
        return
    if abs(value - median(samples)) > 1e-6:
        problems.append(f'{name}: median_ms 与样本中位数不一致')


REQUIRED_RELEASE_CHECKS = ('token_matches_base', 'token_matches_neo4j', 'events_match_manifest',
                           'dates_match_manifest', 'selection_match_manifest',
                           'no_orphan_events', 'no_multi_movie_events')


def _check_identity(snapshot, tokens, manifest, health, problems, release=None):
    """快照身份交叉核验：manifest、健康检查、上映扩展三者互相独立比对。"""
    manifest_counts = None
    if manifest is not None:
        document = json.loads(Path(manifest).read_text(encoding='utf-8-sig'))
        expected = str(document.get('token'))
        if expected not in tokens:
            problems.append(f'用例 token 与 manifest 不一致：{sorted(tokens)} != {expected}')
        if document.get('snapshot') not in (None, snapshot):
            problems.append(f'manifest 快照为 {document.get("snapshot")}，应为 {snapshot}')
        manifest_counts = document.get('counts') or {}
        if not manifest_counts:
            problems.append('manifest 缺少基础表行数')
    health_engine_tokens = set()
    if health is not None:
        document = json.loads(Path(health).read_text(encoding='utf-8-sig'))
        if document.get('snapshot') != snapshot:
            problems.append(f'健康检查快照为 {document.get("snapshot")}，应为 {snapshot}')
        if not document.get('consistent'):
            problems.append('健康检查未通过')
        engines = document.get('engines') or {}
        if set(engines) != set(ENGINES):
            problems.append(f'健康检查引擎不全：{sorted(engines)}')
        base_rows = None
        for engine, item in engines.items():
            health_engine_tokens.add(str(item.get('token')))
            if item.get('token') not in tokens:
                problems.append(f'健康检查 {engine} token 与用例不一致')
            if not item.get('tables_match') or not item.get('manifest_matches'):
                problems.append(f'健康检查 {engine} 行数与 manifest 不一致')
            rows = item.get('rows') or {}
            if base_rows is None:
                base_rows = rows
            elif rows != base_rows:
                problems.append(f'健康检查 {engine} 表行数与其它引擎不同')
            if manifest_counts and rows != manifest_counts:
                problems.append(f'健康检查 {engine} 表行数与 manifest 逐表不一致')
        if base_rows is not None and document.get('total_rows') != sum(base_rows.values()):
            problems.append('健康检查 total_rows 与逐表行数不符')
        if manifest_counts and base_rows and set(base_rows) != set(manifest_counts):
            problems.append('健康检查与 manifest 的基础表集合不同')
    if release is not None:
        document = json.loads(Path(release).read_text(encoding='utf-8-sig'))
        if document.get('snapshot') != snapshot:
            problems.append(f'上映扩展核对快照为 {document.get("snapshot")}，应为 {snapshot}')
        checks = document.get('checks') or {}
        missing_checks = [name for name in REQUIRED_RELEASE_CHECKS if name not in checks]
        if missing_checks:
            problems.append(f'上映扩展缺少核验项：{", ".join(missing_checks)}')
        if not all(checks.get(name) for name in REQUIRED_RELEASE_CHECKS):
            problems.append('上映扩展与图关系核验未全部通过')
        exchange = document.get('release_exchange') or {}
        neo4j = document.get('neo4j') or {}
        identity = {str(document.get('base_token')), str(exchange.get('token')),
                    str(neo4j.get('token')), str(neo4j.get('release_token'))}
        identity.discard('None')
        if len(identity) > 1:
            problems.append(f'上映扩展 token 不一致：{sorted(identity)}')
        if identity and not identity <= tokens:
            problems.append('上映扩展 token 与用例不一致')
        tables = exchange.get('tables') or {}
        counts = neo4j.get('release_counts') or {}
        relationships = neo4j.get('relationships') or {}
        if not tables:
            problems.append('上映扩展缺少表行数')
        else:
            if counts.get('events') != tables.get('movie_release_event'):
                problems.append('上映事件数与交换包行数不一致')
            if counts.get('dates') != tables.get('dim_date'):
                problems.append('上映日期维度行数与交换包不一致')
            if relationships.get('HAS_RELEASE_EVENT') != tables.get('movie_release_event'):
                problems.append('HAS_RELEASE_EVENT 关系数与上映事件行数不一致')
            no_event = (document.get('notes') or {}).get('no_event_selections')
            if not isinstance(no_event, int):
                problems.append('上映扩展缺少无事件选择数')
            elif relationships.get('SELECTED_RELEASE', 0) + no_event != tables.get('movie_release_selection'):
                problems.append('SELECTED_RELEASE 关系数与无事件选择数之和与选择行数不一致')
            if counts.get('selection') != relationships.get('SELECTED_RELEASE'):
                problems.append('上映选择关系数与图内统计不一致')
        if counts.get('orphan_events') not in (0, None) or counts.get('orphan_events') is None:
            problems.append('上映扩展存在孤儿事件或未核验')
        if counts.get('multi_movie_events') not in (0, None) or counts.get('multi_movie_events') is None:
            problems.append('上映扩展存在多重归属事件或未核验')


def check_report(path, spec=None, ids=None, spark_root='hdfs://namenode:9000/warehouse',
                 snapshot='bulk_release_v3', manifest=None, health=None, release=None):
    """校验三引擎验收 JSON：用例、模板、参数、快照、引擎矩阵、计时与真实结果一致性。"""
    problems = []
    data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    cases = data.get('cases') or []
    if spec is None:
        spec = {case_id: None for case_id in ids} if ids is not None else load_spec()
    actual = [case.get('id') for case in cases]
    duplicates = sorted({case_id for case_id in actual if actual.count(case_id) > 1})
    if duplicates:
        problems.append(f'duplicate cases: {", ".join(duplicates)}')
    if len(cases) != len(spec):
        problems.append(f'expected {len(spec)} cases, got {len(cases)}')
    missing = sorted(set(spec) - set(actual))
    extra = sorted(set(actual) - set(spec))
    if missing:
        problems.append(f'missing cases: {", ".join(missing)}')
    if extra:
        problems.append(f'unexpected cases: {", ".join(extra)}')
    tokens = {case.get('token') for case in cases}
    if len(tokens) != 1 or not next(iter(tokens), None):
        problems.append(f'cases use different or empty tokens: {tokens}')
    if data.get('spark_root') != spark_root:
        problems.append(f'unexpected spark_root: {data.get("spark_root")}')
    if data.get('snapshot') != snapshot:
        problems.append(f'unexpected report snapshot: {data.get("snapshot")}')
    _check_identity(snapshot, tokens, manifest, health, problems, release=release)
    expected_matrix = {(engine, profile) for engine in ENGINES for profile in PROFILES}
    for case in cases:
        name = case.get('id')
        if case.get('snapshot') != snapshot:
            problems.append(f'{name}: unexpected snapshot {case.get("snapshot")}')
        expected_case = spec.get(name)
        if expected_case is not None:
            query, expected_parameters = expected_case
            if case.get('query') != query:
                problems.append(f'{name}: 查询模板应为 {query}，实际 {case.get("query")}')
            if case.get('parameters') != expected_parameters:
                problems.append(f'{name}: 规范化参数与清单不一致 {case.get("parameters")} != {expected_parameters}')
        else:
            query = case.get('query')
        if query not in QUERIES or not QUERIES[query].title:
            problems.append(f'{name}: 未知查询模板 {query}')
        repeats = case.get('repeats')
        if type(repeats) is not int or not 1 <= repeats <= 15:
            problems.append(f'{name}: 非法 repeats {repeats}')
            repeats = 1
        results = case.get('results') or []
        matrix = {(item.get('engine'), item.get('profile')) for item in results}
        if len(results) != len(expected_matrix):
            problems.append(f'{name}: 结果数应为 6，实际 {len(results)}')
        if matrix != expected_matrix:
            problems.append(f'{name}: 引擎矩阵不完整 {sorted(map(str, matrix))}')
        measured = []
        for engine, profile in sorted(expected_matrix):
            found = [item for item in results
                     if item.get('engine') == engine and item.get('profile') == profile]
            if len(found) != 1:
                problems.append(f'{name}: {engine}/{profile} 结果数为 {len(found)}')
                continue
            item = found[0]
            label = f'{name}: {engine}/{profile}'
            if item.get('error'):
                problems.append(f'{label}: {str(item["error"])[:200]}')
            rows = item.get('rows')
            if not isinstance(rows, list):
                problems.append(f'{label}: 缺少 rows')
                continue
            if item.get('row_count') != len(rows):
                problems.append(f'{label}: row_count 与 rows 长度不一致')
            _check_timing(label, item, repeats, problems)
            measured.append(rows_key(rows))
        computed = all(value == measured[0] for value in measured[1:]) if len(measured) > 1 else None
        if computed is not True:
            problems.append(f'{name}: 六份结果不一致（校验器独立比较）')
        if case.get('consistent') is not computed:
            problems.append(f'{name}: consistent 标记不实（记录 {case.get("consistent")}，实测 {computed}）')
        if case.get('complete') is not (len(measured) == len(expected_matrix)):
            problems.append(f'{name}: complete 标记不实')
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description='校验验收记录或界面返回')
    sub = parser.add_subparsers(dest='command', required=True)
    report = sub.add_parser('report')
    report.add_argument('path')
    report.add_argument('--config', default='config/warehouse_workload.json')
    report.add_argument('--spark-root', default='hdfs://namenode:9000/warehouse')
    report.add_argument('--snapshot', default='bulk_release_v3')
    report.add_argument('--manifest', help='正式归档的 manifest.json，用于快照身份核验')
    report.add_argument('--health', help='正式归档的 health.json，用于 token 与行数核验')
    report.add_argument('--release-health', help='正式归档的 health-release.json，用于上映扩展与图关系核验')
    answer = sub.add_parser('answer')
    answer.add_argument('path')
    args = parser.parse_args(argv)

    if args.command == 'report':
        manifest = args.manifest
        health = args.health
        release = args.release_health
        archived = Path('docs/evidence/acceptance') / args.snapshot
        if manifest is None and (archived / 'manifest.json').exists():
            manifest = str(archived / 'manifest.json')
        if health is None and (archived / 'health.json').exists():
            health = str(archived / 'health.json')
        if release is None and (archived / 'health-release.json').exists():
            release = str(archived / 'health-release.json')
        problems = check_report(args.path, spec=load_spec(args.config),
                                spark_root=args.spark_root, snapshot=args.snapshot,
                                manifest=manifest, health=health, release=release)
    else:
        problems = check_answer(json.loads(Path(args.path).read_text(encoding='utf-8-sig')))
    for problem in problems:
        print(f'[FAIL] {problem}')
    if not problems:
        print('acceptance record is valid')
    return 0 if not problems else 1


if __name__ == '__main__':
    sys.exit(main())