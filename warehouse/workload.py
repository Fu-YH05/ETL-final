"""Run the course workload and keep query samples and correctness evidence in one file."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import platform

from .benchmark import Benchmark, ENGINES
from .queries import QUERIES, parameters


def main():
    parser = argparse.ArgumentParser(description='运行期末查询清单并输出用于项目报告的实测记录')
    parser.add_argument('snapshot')
    parser.add_argument('--database', default='etl')
    parser.add_argument('--spark-root', default='data/warehouse-parquet')
    parser.add_argument('--config', type=Path, default=Path('config/warehouse_workload.json'))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--repeats', type=int, default=5, choices=range(1, 16), metavar='1..15')
    parser.add_argument('--engine', action='append', choices=ENGINES,
                        help='只运行指定引擎，可重复；默认三种引擎全部运行')
    args = parser.parse_args()
    if args.output.exists():
        parser.error('输出报告已存在，请使用新路径')
    config_bytes = args.config.read_bytes()
    queries = json.loads(config_bytes.decode('utf-8'))
    ids = set()
    for entry in queries:
        if entry['id'] in ids or entry['query'] not in QUERIES:
            parser.error(f'重复或无效的查询配置 {entry["id"]}')
        ids.add(entry['id'])
        parameters(entry['query'], entry['parameters'])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    engines = list(dict.fromkeys(args.engine or ENGINES))
    with closing(Benchmark(args.database, args.snapshot, args.spark_root)) as runner:
        report = dict(snapshot=args.snapshot, engines=engines, spark_root=args.spark_root,
                      config=dict(path=str(args.config), sha256=hashlib.sha256(config_bytes).hexdigest()),
                      platform=platform.platform(),
                      python=platform.python_version(), started_at=datetime.now(timezone.utc).isoformat(), cases=[])
        for entry in queries:
            result = runner.run(entry['query'], entry['parameters'], args.repeats, engines=engines)
            report['cases'].append(dict(id=entry['id'], **result))
            print(f'{entry["id"]} 完整={result["complete"]} 一致={result["consistent"]}', flush=True)
    report['finished_at'] = datetime.now(timezone.utc).isoformat()
    with args.output.open('x', encoding='utf-8') as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write('\n')
    if not all(result['complete'] and result['consistent'] for result in report['cases']):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
