"""Neo4j 专项实验汇总（compare）的离线异常回归测试。"""
import argparse
import copy
import json

import pytest

from experiments import neo4j_optimization as neo

ROUNDS = 5
DIGEST = 'same-digest'


def variant(ms):
    times = [float(ms)] * ROUNDS
    return dict(samples_ms=times, digests=[DIGEST] * ROUNDS,
                profile=dict(db_hits=100, rows_produced=10,
                             page_cache_hits=0, page_cache_misses=0,
                             operators=['NodeIndexSeek'], plan_text='plan'))


def experiment(experiment_id, baseline_ms=20.0, optimized_ms=10.0):
    item = dict(id=experiment_id, title=f'{experiment_id} 标题',
                variants={'baseline': variant(baseline_ms),
                          'optimized': variant(optimized_ms)},
                rows_equal=True, plans_differ=True,
                plan_checks={'baseline': True, 'optimized': True},
                verification=dict(kind='expected_value', expected=1, observed=1, passed=True),
                metrics={'queries': {'baseline': 'A', 'optimized': 'B'},
                         'parameter': {'value': 1}})
    if experiment_id == 'NG-01':
        item['metrics'].update(index_dropped=True, index_present_after_create=True,
                               index_restored=True)
    return item


def record(only='core'):
    ids = neo.ALL_EXPERIMENTS if only == 'core' else (neo.ONLY_ALIASES[only],)
    return dict(snapshot='bulk_20261215_v2',
                generated_at='2026-12-19T00:00:00+00:00',
                rounds=ROUNDS, only=only,
                environment=dict(server=[{'name': 'Neo4j Kernel', 'versions': ['5.26.35'],
                                          'edition': 'community'}],
                                 snapshot=dict(token='token-1', version=2,
                                               counts='{"movie": 15063}')),
                experiments=[experiment(name) for name in ids])


def write_batch(tmp_path, records):
    for index, item in enumerate(records):
        (tmp_path / f'run-{index}.json').write_text(
            json.dumps(item, ensure_ascii=False), encoding='utf-8')
    return tmp_path


def run_compare(batch):
    neo.compare(argparse.Namespace(batch=str(batch)))


def test_valid_batch_is_written(tmp_path):
    batch = write_batch(tmp_path, [record(), record()])
    run_compare(batch)
    payload = json.loads((batch / 'comparison.json').read_text(encoding='utf-8'))
    assert payload['rounds'] == [ROUNDS]
    assert payload['experiments']['NG-01']['speedup'] == 2.0
    assert (batch / 'comparison.md').exists()


def test_missing_experiment_is_rejected(tmp_path):
    records = [record(), record()]
    for item in records:
        item['experiments'] = [case for case in item['experiments'] if case['id'] != 'NG-04']
    batch = write_batch(tmp_path, records)
    with pytest.raises(SystemExit):
        run_compare(batch)
    assert not (batch / 'comparison.json').exists()


def test_missing_token_is_rejected(tmp_path):
    records = [record(), record()]
    for item in records:
        item['environment']['snapshot'].pop('token')
    with pytest.raises(SystemExit):
        run_compare(write_batch(tmp_path, records))


def test_empty_snapshot_name_is_rejected(tmp_path):
    records = [record(), record()]
    for item in records:
        item['snapshot'] = ''
    with pytest.raises(SystemExit):
        run_compare(write_batch(tmp_path, records))


def test_failed_plan_check_is_rejected(tmp_path):
    records = [record(), record()]
    records[0]['experiments'][0]['plan_checks']['baseline'] = False
    with pytest.raises(SystemExit):
        run_compare(write_batch(tmp_path, records))


def test_short_sample_list_is_rejected(tmp_path):
    records = [record(), record()]
    records[1]['experiments'][1]['variants']['optimized']['samples_ms'].pop()
    with pytest.raises(SystemExit):
        run_compare(write_batch(tmp_path, records))


def test_failed_business_baseline_is_rejected(tmp_path):
    records = [record(), record()]
    records[0]['experiments'][2]['verification']['passed'] = False
    with pytest.raises(SystemExit):
        run_compare(write_batch(tmp_path, records))


def test_missing_optimized_variant_is_rejected(tmp_path):
    records = [record(), record()]
    for item in records:
        item['experiments'][0]['variants'].pop('optimized')
    batch = write_batch(tmp_path, records)
    with pytest.raises(SystemExit):
        run_compare(batch)
    assert not (batch / 'comparison.json').exists()


def test_variant_order_does_not_flip_speedup(tmp_path):
    records = [record(), record()]
    for item in records:
        variants = item['experiments'][0]['variants']
        item['experiments'][0]['variants'] = {'optimized': variants['optimized'],
                                              'baseline': variants['baseline']}
    batch = write_batch(tmp_path, records)
    run_compare(batch)
    payload = json.loads((batch / 'comparison.json').read_text(encoding='utf-8'))
    assert payload['experiments']['NG-01']['speedup'] == 2.0


def test_parameter_mismatch_is_rejected(tmp_path):
    records = [record(), record()]
    records[1]['experiments'][0]['metrics']['parameter'] = {'value': 2}
    with pytest.raises(SystemExit):
        run_compare(write_batch(tmp_path, records))


def test_duplicate_experiment_id_is_rejected(tmp_path):
    records = [record(), record()]
    duplicated = copy.deepcopy(records[0]['experiments'][0])
    records[0]['experiments'] = records[0]['experiments'][:-1] + [duplicated]
    with pytest.raises(SystemExit):
        run_compare(write_batch(tmp_path, records))


def test_digest_count_mismatch_does_not_crash(tmp_path):
    records = [record(), record()]
    records[0]['experiments'][0]['variants']['baseline']['digests'].pop()
    with pytest.raises(SystemExit):
        run_compare(write_batch(tmp_path, records))