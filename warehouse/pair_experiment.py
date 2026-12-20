"""Compare the generic and two-person actor-combination statements on one snapshot."""
import argparse
from contextlib import closing
import json
from pathlib import Path
from statistics import median
from time import perf_counter_ns

from .backends import Postgres
from .queries import parameters, statement


def benchmark(database, snapshot, repeats):
    values = parameters('popular_cast', {'size': 2})
    variants = {
        'generic': statement('popular_cast', 'postgres', 'optimized', None),
        'pair': statement('popular_cast', 'postgres', 'optimized', values),
    }
    measured = {}
    with closing(Postgres(database, snapshot)) as backend:
        for name, text in variants.items():
            warm = backend.fetch(text, values)
            samples = []
            for _ in range(repeats):
                start = perf_counter_ns()
                rows = backend.fetch(text, values)
                samples.append((perf_counter_ns() - start) / 1_000_000)
                if rows != warm:
                    raise ValueError(f'{name} 返回结果在重复执行中发生变化')
            measured[name] = dict(samples_ms=samples, median_ms=median(samples), rows=rows)
    same = measured['generic']['rows'] == measured['pair']['rows']
    return dict(snapshot=snapshot, repeats=repeats, equal_rows=same,
                generic=measured['generic'], pair=measured['pair'],
                speedup=measured['generic']['median_ms'] / measured['pair']['median_ms'])


def main():
    parser = argparse.ArgumentParser(description='对比演员两人组合的通用查询与专用查询')
    parser.add_argument('snapshot')
    parser.add_argument('--database', default='etl')
    parser.add_argument('--repeats', type=int, default=5, choices=range(1, 16), metavar='1..15')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    result = benchmark(args.database, args.snapshot, args.repeats)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({key: value for key, value in result.items() if key != 'generic' and key != 'pair'} |
                     {'generic_ms': result['generic']['median_ms'], 'pair_ms': result['pair']['median_ms']},
                     ensure_ascii=False, indent=2))
    if not result['equal_rows']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()