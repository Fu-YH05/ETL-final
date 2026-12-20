import json
from pathlib import Path

import pytest

from warehouse.acceptance import check_answer, check_report, expected_ids

ROOT = Path(__file__).resolve().parents[1]
V8 = ROOT / 'data/reports/warehouse-three-engine-v8.json'


@pytest.fixture
def report():
    if not V8.exists():
        pytest.skip('v8 验收记录不存在')
    return json.loads(V8.read_text(encoding='utf-8'))


def write(tmp_path, data):
    path = tmp_path / 'report.json'
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    return path


def test_v8_report_passes(report):
    assert check_report(V8) == []


def test_missing_case_is_rejected(report, tmp_path):
    report['cases'] = report['cases'][:-1]
    assert any('expected 22 cases' in item for item in check_report(write(tmp_path, report)))


def test_changed_token_is_rejected(report, tmp_path):
    report['cases'][0]['token'] = 'other'
    assert any('tokens' in item for item in check_report(write(tmp_path, report)))


def test_incomplete_case_is_rejected(report, tmp_path):
    report['cases'][3]['complete'] = False
    assert any('complete is not true' in item for item in check_report(write(tmp_path, report)))


def test_row_count_mismatch_is_rejected(report, tmp_path):
    result = report['cases'][0]['results'][0]
    result['row_count'] = len(result['rows']) + 1
    assert any('row_count mismatch' in item for item in check_report(write(tmp_path, report)))


def answer(rows, row_count=None, complete=True):
    results = []
    for engine in ('postgres', 'spark', 'neo4j'):
        for profile in ('baseline', 'optimized'):
            results.append(dict(engine=engine, profile=profile, rows=rows,
                                row_count=len(rows) if row_count is None else row_count,
                                median_ms=1.5, samples_ms=[1.5]))
    return dict(complete=complete, consistent=True, results=results)


def test_single_row_answer_is_valid():
    rows = [dict(release_year=2001, movie_count=542)]
    assert check_answer(answer(rows)) == []


def test_movie_count_must_match():
    rows = [dict(release_year=2001, movie_count=541)]
    assert any('unexpected row' in item for item in check_answer(answer(rows)))


def test_incomplete_answer_is_rejected():
    rows = [dict(release_year=2001, movie_count=542)]
    assert any('complete' in item for item in check_answer(answer(rows, complete=False)))


def test_expected_ids_count():
    assert len(expected_ids(ROOT / 'config/warehouse_workload.json')) == 22