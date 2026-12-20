"""验收记录与界面返回的离线校验。"""
import argparse
import json
import sys
from pathlib import Path

ENGINES = ('postgres', 'spark', 'neo4j')
PROFILES = ('baseline', 'optimized')


def expected_ids(path='config/warehouse_workload.json'):
    data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    return [case['id'] for case in data]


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


def check_report(path, ids=None, spark_root='hdfs://namenode:9000/warehouse',
                 snapshot='bulk_20261215_v2'):
    """校验三引擎验收 JSON：用例集合、快照、token、引擎矩阵和计时字段。"""
    problems = []
    data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    cases = data.get('cases') or []
    expected = ids if ids is not None else expected_ids()
    actual_ids = [case.get('id') for case in cases]
    if len(cases) != len(expected):
        problems.append(f'expected {len(expected)} cases, got {len(cases)}')
    missing = sorted(set(expected) - set(actual_ids))
    extra = sorted(set(actual_ids) - set(expected))
    if missing:
        problems.append(f'missing cases: {", ".join(missing)}')
    if extra:
        problems.append(f'unexpected cases: {", ".join(extra)}')
    tokens = {case.get('token') for case in cases}
    if len(tokens) != 1 or not next(iter(tokens), None):
        problems.append(f'cases use different or empty tokens: {tokens}')
    if data.get('spark_root') != spark_root:
        problems.append(f'unexpected spark_root: {data.get("spark_root")}')
    for case in cases:
        name = case.get('id')
        if case.get('snapshot') != snapshot:
            problems.append(f'{name}: unexpected snapshot {case.get("snapshot")}')
        if not case.get('complete'):
            problems.append(f'{name}: complete is not true')
        if not case.get('consistent'):
            problems.append(f'{name}: consistent is not true')
        results = case.get('results') or []
        for engine in ENGINES:
            for profile in PROFILES:
                found = [item for item in results
                         if item.get('engine') == engine and item.get('profile') == profile]
                if len(found) != 1:
                    problems.append(f'{name}: {engine}/{profile} count is {len(found)}')
                    continue
                item = found[0]
                if item.get('row_count') != len(item.get('rows') or []):
                    problems.append(f'{name}: {engine}/{profile} row_count mismatch')
                if not isinstance(item.get('median_ms'), (int, float)) or item['median_ms'] < 0:
                    problems.append(f'{name}: {engine}/{profile} invalid median_ms')
                if len(item.get('samples_ms') or []) < 1:
                    problems.append(f'{name}: {engine}/{profile} has no samples')
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description='校验验收记录或界面返回')
    sub = parser.add_subparsers(dest='command', required=True)
    report = sub.add_parser('report')
    report.add_argument('path')
    report.add_argument('--spark-root', default='hdfs://namenode:9000/warehouse')
    report.add_argument('--snapshot', default='bulk_20261215_v2')
    answer = sub.add_parser('answer')
    answer.add_argument('path')
    args = parser.parse_args(argv)

    if args.command == 'report':
        problems = check_report(args.path, spark_root=args.spark_root, snapshot=args.snapshot)
    else:
        problems = check_answer(json.loads(Path(args.path).read_text(encoding='utf-8-sig')))
    for problem in problems:
        print(f'[FAIL] {problem}')
    if not problems:
        print('acceptance record is valid')
    return 0 if not problems else 1


if __name__ == '__main__':
    sys.exit(main())