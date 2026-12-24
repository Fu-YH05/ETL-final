"""Generate cluster-5x-summary.json from raw Spark experiment results."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import statistics

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / 'docs/evidence/federation/v3-cluster-5x.json'
METADATA = ROOT / 'docs/evidence/federation/cluster-5x-run-metadata.json'
OUTPUT = ROOT / 'docs/evidence/federation/cluster-5x-summary.json'


def _rounded(value):
    value = round(value, 2)
    return int(value) if value == int(value) else value


def stats(samples):
    values = sorted(samples)
    n = len(values)
    return {
        'n': n,
        'min_ms': _rounded(values[0]),
        'q1_ms': _rounded(values[int((n - 1) * 0.25)]),
        'median_ms': _rounded(values[int((n - 1) * 0.5)]),
        'q3_ms': _rounded(values[int((n - 1) * 0.75)]),
        'max_ms': _rounded(values[-1]),
        'mean_ms': _rounded(statistics.mean(values)),
        'stdev_ms': _rounded(statistics.stdev(values)),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--evidence', type=Path, default=EVIDENCE)
    parser.add_argument('--metadata', type=Path, default=METADATA)
    parser.add_argument('--output', type=Path, default=OUTPUT)
    args = parser.parse_args(argv)
    raw = args.evidence.read_bytes()
    cases = json.loads(raw)
    meta = json.loads(args.metadata.read_text(encoding='utf-8'))
    spark = meta['spark']
    launcher = meta['launcher_driver']
    app = meta['query_app']
    summary = {
        'snapshot': cases[0]['snapshot'], 'token': cases[0]['token'],
        'repeats': cases[0]['repeats'], 'cases': len(cases),
        'result_groups': sum(len(case['results']) for case in cases),
        'samples': sum(len(result['samples_ms']) for case in cases for result in case['results']),
        'all_accepted': all(case['accepted'] is True for case in cases),
        'all_complete': all(case['complete'] is True for case in cases),
        'all_consistent': all(case['consistent'] is True for case in cases),
        'all_nonempty': all(case['nonempty'] is True for case in cases),
        'evidence_sha256': sha256(raw).hexdigest(),
        'cluster': {
            'spark_version': spark['version'], 'master_url': spark['master_url'],
            'workers': spark['workers'], 'total_cluster_cores': spark['total_cluster_cores'],
            'query_executor_cores': app['executor_cores'],
            'launcher_driver_cores': launcher['cores'],
            'app_id': app['id'], 'app_state': app['state'],
            'launcher_driver_id': launcher['id'], 'launcher_driver_state': launcher['state'],
            'jdk': meta['runtime']['jdk'],
            'launcher': 'cluster-mode Java launcher -> Python driver inside worker',
            'spark_root': meta['runtime']['spark_root'],
        },
        'stats': [],
    }
    for case in cases:
        for result in case['results']:
            summary['stats'].append({
                'id': case['id'], 'engine': result['engine'], 'profile': result['profile'],
                'rows': result['row_count'], 'speedup': result.get('speedup'),
                'serial_speedup': result.get('serial_speedup'), **stats(result['samples_ms']),
            })
    args.output.write_bytes((json.dumps(summary, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
    print(args.output)


if __name__ == '__main__':
    main()