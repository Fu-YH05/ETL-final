import copy
import json

import pytest

from experiments.federation_cluster import cluster_driver
from experiments.federation_cluster import summarize_cluster_5x as summary_tool


def test_stats_handles_even_and_single_samples():
    even = summary_tool.stats([100, 200])
    assert even['median_ms'] == 150
    assert even['q1_ms'] == 125
    assert even['q3_ms'] == 175
    assert even['stdev_ms'] == 70.71
    four = summary_tool.stats([100, 200, 300, 400])
    assert four['median_ms'] == 250
    single = summary_tool.stats([100])
    assert single['median_ms'] == 100
    assert single['stdev_ms'] is None
    assert single['q1_ms'] == single['q3_ms'] == 100
    with pytest.raises(ValueError):
        summary_tool.stats([])


def test_summary_regenerates_archived_summary_byte_for_byte(tmp_path):
    out = tmp_path / 'summary.json'
    summary_tool.main(['--output', str(out)])
    assert out.read_bytes() == summary_tool.OUTPUT.read_bytes()


def test_summary_refuses_to_overwrite_without_force(tmp_path):
    out = tmp_path / 'summary.json'
    out.write_text('existing', encoding='utf-8')
    with pytest.raises(SystemExit):
        summary_tool.main(['--output', str(out)])
    assert out.read_text(encoding='utf-8') == 'existing'


def test_summary_reads_execution_mode_and_optional_launcher_from_metadata(tmp_path):
    meta = json.loads(summary_tool.METADATA.read_text(encoding='utf-8'))
    meta['execution_mode'] = 'client container -> Spark Standalone executors (client mode)'
    meta['launcher_driver'] = None
    meta['query_app'] = dict(meta['query_app'], id=None, state='not_recorded')
    metadata = tmp_path / 'metadata.json'
    metadata.write_text(json.dumps(meta), encoding='utf-8')
    out = tmp_path / 'summary.json'
    summary_tool.main(['--metadata', str(metadata), '--output', str(out)])
    result = json.loads(out.read_text(encoding='utf-8'))
    assert result['cluster']['launcher'] == meta['execution_mode']
    assert result['cluster']['launcher_driver_cores'] is None
    assert result['cluster']['app_id'] is None


def test_summary_rejects_metadata_without_execution_mode(tmp_path):
    meta = json.loads(summary_tool.METADATA.read_text(encoding='utf-8'))
    meta.pop('execution_mode')
    metadata = tmp_path / 'metadata.json'
    metadata.write_text(json.dumps(meta), encoding='utf-8')
    with pytest.raises(SystemExit):
        summary_tool.main(['--metadata', str(metadata), '--output', str(tmp_path / 'summary.json')])


def _workload():
    return [
        {'id': 'pairs', 'query': 'popular_cast'},
        {'id': 'triples', 'query': 'popular_cast'},
        {'id': 'two-hop', 'query': 'actor_network'},
        {'id': 'recommend', 'query': 'recommendation'},
        {'id': 'trend', 'query': 'director_trend'},
        {'id': 'quality', 'query': 'quality_network'},
    ]


def _results(workload):
    return [dict(id=case['id'], accepted=True, results=[{}] * (8 if case['query'] == 'popular_cast' else 2)) for case in workload]


def test_experiment_accepted_requires_all_cases_accepted_and_all_groups():
    workload = _workload()
    good = _results(workload)
    assert cluster_driver.experiment_accepted(good, workload)
    rejected = copy.deepcopy(good)
    rejected[0]['accepted'] = False
    assert not cluster_driver.experiment_accepted(rejected, workload)
    missing = good[:-1]
    assert not cluster_driver.experiment_accepted(missing, workload)
    missing_group = copy.deepcopy(good)
    missing_group[0]['results'].pop()
    assert not cluster_driver.experiment_accepted(missing_group, workload)


def test_exit_code_is_nonzero_for_rejected_or_unsaved_results():
    assert cluster_driver.exit_code({'ok': True}, True) == 0
    assert cluster_driver.exit_code({'ok': False}, True) == 1
    assert cluster_driver.exit_code({'ok': True}, False) == 1
    assert cluster_driver.exit_code({'ok': False}, False) == 1
