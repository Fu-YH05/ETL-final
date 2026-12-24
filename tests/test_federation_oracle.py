import copy
import json

import pytest

from experiments import federation_oracle as oracle


def load_manifest():
    saved = json.loads(oracle.EVIDENCE.read_text(encoding='utf-8'))
    workload = json.loads(oracle.WORKLOAD.read_text(encoding='utf-8'))
    return saved, workload, saved[0]['token']


def test_default_evidence_manifest_is_complete():
    saved, workload, token = load_manifest()
    assert oracle.validate_evidence(saved, workload, token) == []
    assert len(saved) == 6
    assert sum(len(case['results']) for case in saved) == 24


def test_cluster_evidence_manifest_and_pinned_parameters_pass():
    path = oracle.ROOT / 'docs/evidence/federation/v3-cluster-5x.json'
    saved = json.loads(path.read_text(encoding='utf-8'))
    workload = json.loads(oracle.WORKLOAD.read_text(encoding='utf-8'))
    assert oracle.validate_evidence(saved, workload, saved[0]['token']) == []
    assert saved[0]['repeats'] == 5
    assert sum(len(case['results']) for case in saved) == 24


def test_empty_or_partial_evidence_is_rejected():
    saved, workload, token = load_manifest()
    assert oracle.validate_evidence([], workload, token)
    partial = saved[:-1]
    assert any('cases' in error for error in oracle.validate_evidence(partial, workload, token))


def test_missing_duplicate_or_unknown_result_group_is_rejected():
    saved, workload, token = load_manifest()
    missing = copy.deepcopy(saved)
    missing[0]['results'].pop()
    assert any('result groups' in error for error in oracle.validate_evidence(missing, workload, token))
    duplicate = copy.deepcopy(saved)
    duplicate[0]['results'].append(copy.deepcopy(duplicate[0]['results'][0]))
    assert any('duplicate' in error for error in oracle.validate_evidence(duplicate, workload, token))
    unknown = copy.deepcopy(saved)
    unknown[0]['results'][0]['engine'] = 'sqlite'
    assert any('unexpected result group' in error for error in oracle.validate_evidence(unknown, workload, token))


def test_token_mismatch_empty_rows_and_row_mismatch_are_rejected():
    saved, workload, token = load_manifest()
    wrong_token = copy.deepcopy(saved)
    wrong_token[0]['token'] = 'wrong-token'
    assert any('token mismatch' in error for error in oracle.validate_evidence(wrong_token, workload, token))
    empty = copy.deepcopy(saved)
    empty[0]['results'][0]['rows'] = []
    empty[0]['results'][0]['row_count'] = 0
    assert any('empty rows' in error for error in oracle.validate_evidence(empty, workload, token))
    expected = {case['id']: case['results'][0]['rows'] for case in saved}
    expected[saved[0]['id']] = copy.deepcopy(expected[saved[0]['id']])
    expected[saved[0]['id']][0]['movie_count'] += 1
    errors = oracle.validate_evidence(saved, workload, token, expected)
    assert any('independent oracle mismatch' in error for error in errors)


def test_default_workload_requires_all_six_ids():
    saved, workload, token = load_manifest()
    changed = copy.deepcopy(workload[:-1])
    assert any('workload' in error for error in oracle.validate_evidence(saved, changed, token))


def test_changed_default_limit_or_extra_filter_is_rejected_even_if_rows_shrink():
    saved, workload, token = load_manifest()
    changed = copy.deepcopy(saved)
    changed[0]['parameters']['limit'] = 1
    for result in changed[0]['results']:
        result['rows'] = result['rows'][:1]
        result['row_count'] = 1
    expected = {case['id']: case['results'][0]['rows'] for case in changed}
    errors = oracle.validate_evidence(changed, workload, token, expected)
    assert any('full query parameters' in error for error in errors)

    extra_filter = copy.deepcopy(saved)
    extra_filter[0]['parameters']['start'] = 2000
    errors = oracle.validate_evidence(extra_filter, workload, token)
    assert any('full query parameters' in error for error in errors)

    changed_workload = copy.deepcopy(workload)
    changed_workload[0]['parameters']['limit'] = 1
    errors = oracle.validate_evidence(saved, changed_workload, token)
    assert any('parameter limit' in error for error in errors)
    errors = oracle.validate_evidence(changed, changed_workload, token, expected)
    assert any('full query parameters' in error for error in errors)