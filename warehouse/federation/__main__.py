import argparse
from contextlib import closing
import json
from pathlib import Path

from ..benchmark import Benchmark
from .benchmark import run
from .catalog import parameters


def main():
    parser = argparse.ArgumentParser(description='运行多数据库协作查询任务')
    parser.add_argument('snapshot')
    parser.add_argument('--database', default='etl')
    parser.add_argument('--spark-root', default='data/warehouse-parquet')
    parser.add_argument('--workload', type=Path,
                        default=Path(__file__).resolve().parents[2] / 'config/federation_workload.json')
    parser.add_argument('--case', action='append', help='仅执行指定任务 ID，可重复')
    parser.add_argument('--mode', choices=('compare', 'serial', 'parallel'), default='compare')
    parser.add_argument('--repeats', type=int, choices=range(1, 16), default=3)
    parser.add_argument('--require-rows', action='store_true', help='验收时任一策略返回空结果即失败')
    args = parser.parse_args()
    cases = json.loads(args.workload.read_text(encoding='utf-8'))
    selected = [case for case in cases if not args.case or case['id'] in args.case]
    keys = {case['id'] for case in selected}
    if not keys or len(keys) != len(selected) or set(args.case or []) - keys:
        parser.error('任务列表为空、ID 重复或指定任务不存在')
    for case in selected:
        parameters(case['query'], case['parameters'])
    results = []
    with closing(Benchmark(args.database, args.snapshot, args.spark_root)) as runner:
        for case in selected:
            result = run(runner, case['query'], case['parameters'], args.repeats, args.mode)
            results.append(dict(id=case['id'], **result))
    print(json.dumps(results, ensure_ascii=False, indent=2))
    if any(not r['complete'] or r['consistent'] is False
           or (args.require_rows and any(not item['row_count'] for item in r['results']))
           for r in results):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
