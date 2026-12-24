import hashlib
import json
from pathlib import Path

from warehouse.acceptance import check_answer, check_report, load_spec
from warehouse.queries import QUERIES

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / 'docs/evidence/acceptance'
V3_DIR = EVIDENCE / 'bulk_release_v3'
V2_DIR = EVIDENCE / 'bulk_20261215_v2'
CURRENT = V3_DIR / 'acceptance.json'
V3_MANIFEST = V3_DIR / 'manifest.json'
V3_HEALTH = V3_DIR / 'health.json'
V8 = V2_DIR / 'acceptance.json'
V2_HEALTH = V2_DIR / 'health.json'
LIVE = ROOT / 'config/warehouse_workload.json'
CONFIG_V2 = ROOT / 'config/warehouse_workload-v2.json'
CONFIG_V3 = ROOT / 'config/warehouse_workload-v3.json'


def read(path):
    assert path.exists(), f'正式验收证据缺失：{path}'
    return json.loads(path.read_text(encoding='utf-8-sig'))


def write(tmp_path, data, name='report.json'):
    path = tmp_path / name
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    return path


def test_live_config_matches_frozen_v3():
    assert json.loads(LIVE.read_text(encoding='utf-8')) == json.loads(CONFIG_V3.read_text(encoding='utf-8'))


def test_v3_config_archive_and_report_hash_match():
    config_bytes = CONFIG_V3.read_bytes()
    archived = V3_DIR / 'workload-v3.json'
    assert archived.read_bytes() == config_bytes
    report = read(CURRENT)
    assert report['config']['path'] == 'config/warehouse_workload-v3.json'
    assert report['config']['sha256'] == hashlib.sha256(config_bytes).hexdigest()


def test_frozen_baseline_digest_matches_working_files():
    digest = read(V3_DIR / 'frozen-baseline-sha256.json')
    assert digest['snapshot_token'] == '4ec836e5-cda4-48a9-ad6f-f6824b35929b'
    for path in ('config/warehouse_workload-v3.json',
                 'docs/evidence/acceptance/bulk_release_v3/acceptance.json'):
        assert digest['files'][path]['working_sha256'] == \
            hashlib.sha256((ROOT / path).read_bytes()).hexdigest()


def test_frozen_v3_covers_every_template():
    assert {query for query, _ in load_spec(CONFIG_V3).values()} == set(QUERIES)
    assert len(load_spec(CONFIG_V3)) == 31


def test_frozen_v2_is_historical_twenty_two():
    assert len(load_spec(CONFIG_V2)) == 22


def test_v8_archive_passes_with_frozen_v2_spec():
    # 预期用例集合来自冻结的 v2 清单与正式归档，不读被检查文件自身的用例集合。
    assert check_report(V8, spec=load_spec(CONFIG_V2), snapshot='bulk_20261215_v2',
                        health=V2_HEALTH) == []


def test_current_archive_passes_with_identity_cross_check():
    assert check_report(CURRENT, spec=load_spec(CONFIG_V3), manifest=V3_MANIFEST,
                        health=V3_HEALTH, release=V3_DIR / 'health-release.json') == []


def test_missing_case_is_rejected(tmp_path):
    report = read(CURRENT)
    report['cases'] = report['cases'][:-1]
    problems = check_report(write(tmp_path, report), spec=load_spec(CONFIG_V3))
    assert any('expected 31 cases' in item for item in problems)


def test_changed_single_token_is_rejected(tmp_path):
    report = read(CURRENT)
    report['cases'][0]['token'] = 'other'
    assert any('tokens' in item for item in check_report(write(tmp_path, report), spec=load_spec(CONFIG_V3)))


def test_wrong_token_batch_is_rejected(tmp_path):
    """31 个 case 的 token 全改成 wrong，必须靠 manifest/health 交叉核验拦下来。"""
    report = read(CURRENT)
    for case in report['cases']:
        case['token'] = 'wrong'
    problems = check_report(write(tmp_path, report), spec=load_spec(CONFIG_V3),
                            manifest=V3_MANIFEST, health=V3_HEALTH)
    assert any('manifest' in item and 'token' in item for item in problems)
    assert any('健康检查' in item and 'token' in item for item in problems)


def test_tampered_manifest_token_is_rejected(tmp_path):
    manifest = read(V3_MANIFEST)
    manifest['token'] = 'wrong'
    problems = check_report(CURRENT, spec=load_spec(CONFIG_V3),
                            manifest=write(tmp_path, manifest, 'manifest.json'), health=V3_HEALTH)
    assert any('manifest' in item and 'token' in item for item in problems)


def test_tampered_health_rows_are_rejected(tmp_path):
    health = read(V3_HEALTH)
    health['engines']['neo4j']['rows']['movie'] = 1
    problems = check_report(CURRENT, spec=load_spec(CONFIG_V3),
                            manifest=V3_MANIFEST, health=write(tmp_path, health, 'health.json'))
    assert any('行数' in item for item in problems)


def test_tampered_release_health_is_rejected(tmp_path):
    release = read(V3_DIR / 'health-release.json')
    release['checks']['no_orphan_events'] = False
    problems = check_report(CURRENT, spec=load_spec(CONFIG_V3), manifest=V3_MANIFEST,
                            health=V3_HEALTH,
                            release=write(tmp_path, release, 'health-release.json'))
    assert any('上映扩展' in item for item in problems)


def test_manifest_row_count_mismatch_is_rejected(tmp_path):
    manifest = read(V3_MANIFEST)
    manifest['counts']['movie'] = 1
    problems = check_report(CURRENT, spec=load_spec(CONFIG_V3),
                            manifest=write(tmp_path, manifest, 'manifest.json'), health=V3_HEALTH)
    assert any('逐表不一致' in item for item in problems)


def test_release_token_mismatch_is_rejected(tmp_path):
    release = read(V3_DIR / 'health-release.json')
    release['neo4j']['release_token'] = 'wrong'
    problems = check_report(CURRENT, spec=load_spec(CONFIG_V3), manifest=V3_MANIFEST,
                            health=V3_HEALTH,
                            release=write(tmp_path, release, 'health-release.json'))
    assert any('token 不一致' in item for item in problems)


def test_release_relationship_count_mismatch_is_rejected(tmp_path):
    release = read(V3_DIR / 'health-release.json')
    release['neo4j']['relationships']['HAS_RELEASE_EVENT'] = 0
    problems = check_report(CURRENT, spec=load_spec(CONFIG_V3), manifest=V3_MANIFEST,
                            health=V3_HEALTH,
                            release=write(tmp_path, release, 'health-release.json'))
    assert any('HAS_RELEASE_EVENT' in item for item in problems)


def test_empty_release_checks_are_rejected(tmp_path):
    release = read(V3_DIR / 'health-release.json')
    release['checks'] = {}
    problems = check_report(CURRENT, spec=load_spec(CONFIG_V3), manifest=V3_MANIFEST,
                            health=V3_HEALTH,
                            release=write(tmp_path, release, 'health-release.json'))
    assert any('缺少核验项' in item for item in problems)


def test_incomplete_case_is_rejected(tmp_path):
    report = read(CURRENT)
    report['cases'][3]['complete'] = False
    assert any('complete 标记不实' in item
               for item in check_report(write(tmp_path, report), spec=load_spec(CONFIG_V3)))


def test_row_count_mismatch_is_rejected(tmp_path):
    report = read(CURRENT)
    result = report['cases'][0]['results'][0]
    result['row_count'] = len(result['rows']) + 1
    assert any('row_count' in item for item in check_report(write(tmp_path, report), spec=load_spec(CONFIG_V3)))


def test_tampered_rows_with_consistent_flag_are_rejected(tmp_path):
    """只改一份结果、保留 consistent=true，校验器必须自己比较出来。"""
    report = read(CURRENT)
    case = report['cases'][0]
    victim = case['results'][1]
    victim['rows'] = list(victim['rows']) + [{'tampered': True}]
    victim['row_count'] = len(victim['rows'])
    assert case['consistent'] is True
    problems = check_report(write(tmp_path, report), spec=load_spec(CONFIG_V3))
    assert any('六份结果不一致' in item for item in problems)
    assert any('consistent 标记不实' in item for item in problems)


def test_missing_engine_is_rejected(tmp_path):
    report = read(CURRENT)
    report['cases'][0]['results'] = report['cases'][0]['results'][:-1]
    problems = check_report(write(tmp_path, report), spec=load_spec(CONFIG_V3))
    assert any('引擎矩阵不完整' in item for item in problems)


def test_error_field_is_rejected(tmp_path):
    report = read(CURRENT)
    report['cases'][0]['results'][0]['error'] = '查询失败（RuntimeError: timeout）'
    assert any('查询失败' in item for item in check_report(write(tmp_path, report), spec=load_spec(CONFIG_V3)))


def test_sample_count_must_match_repeats(tmp_path):
    report = read(CURRENT)
    result = report['cases'][0]['results'][0]
    result['samples_ms'] = result['samples_ms'] + [1.0]
    assert any('samples_ms 数量' in item for item in check_report(write(tmp_path, report), spec=load_spec(CONFIG_V3)))


def test_median_must_match_samples(tmp_path):
    report = read(CURRENT)
    report['cases'][0]['results'][0]['median_ms'] = 9999.0
    assert any('median_ms 与样本中位数不一致' in item
               for item in check_report(write(tmp_path, report), spec=load_spec(CONFIG_V3)))


def test_parameters_must_match_checklist(tmp_path):
    report = read(CURRENT)
    case = next(item for item in report['cases'] if item['parameters'])
    key = next(iter(case['parameters']))
    case['parameters'][key] = 'changed' if isinstance(case['parameters'][key], str) else 999
    assert any('规范化参数' in item for item in check_report(write(tmp_path, report), spec=load_spec(CONFIG_V3)))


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
