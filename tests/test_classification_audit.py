"""分类评估脚本的输入校验与统计口径测试。"""
import csv
import json

import pytest

from experiments import classification_audit as audit


def make_case(tmp_path, labels, header=('标注A(单一电影/电视剧或剧集/电影合集/其他商品/证据不足)', '标注B(复核)')):
    """构造一个最小抽样框，并按给定标注写出标注文件。"""
    design = {
        'population': {'confirmed_movie': 100, 'confirmed_series': 50, 'confirmed_other': 20,
                       'pending_high': 10, 'pending_mid': 10, 'pending_tail': 10},
        'sample_total': 6, 'seed': audit.SEED,
    }
    (tmp_path / 'design.json').write_text(json.dumps(design, ensure_ascii=False), encoding='utf-8')
    rows = [
        ('S0001', 'confirmed_movie'), ('S0002', 'confirmed_movie'), ('S0003', 'confirmed_series'),
        ('S0004', 'pending_high'), ('S0005', 'pending_mid'), ('S0006', 'pending_tail'),
    ]
    with (tmp_path / 'key.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['sample_id', 'stratum', 'asin', 'system_label', 'raw_reviews'])
        for sid, stratum in rows:
            writer.writerow([sid, stratum, 'B00000000' + sid[-1], stratum, 100])
    path = tmp_path / 'labels.csv'
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['sample_id', header[0], header[1]])
        for sid, label in zip([row[0] for row in rows], labels):
            writer.writerow([sid, label, ''])
    return path


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, 'OUT_DIR', tmp_path)
    monkeypatch.setattr(audit, 'EVIDENCE', tmp_path)


def test_reads_header_with_parentheses(tmp_path):
    path = make_case(tmp_path, ['单一电影', '单一电影', '电视剧或剧集', '单一电影', '其他商品', '单一电影'])
    audit.analyze(path)
    report = json.loads((tmp_path / 'audit.json').read_text(encoding='utf-8'))
    assert report['labeled'] == 6
    assert report['strata']['confirmed_movie']['precision_movie'] == 1.0
    assert report['strata']['confirmed_series']['precision_series'] == 1.0


def test_reads_plain_header(tmp_path):
    path = make_case(tmp_path, ['单一电影'] * 6, header=('标注A', '标注B'))
    audit.analyze(path)
    report = json.loads((tmp_path / 'audit.json').read_text(encoding='utf-8'))
    assert report['labeled'] == 6


def test_rejects_duplicate_ids(tmp_path):
    path = make_case(tmp_path, ['单一电影'] * 6)
    text = path.read_text(encoding='utf-8-sig').replace('S0006', 'S0005')
    path.write_text(text, encoding='utf-8-sig')
    with pytest.raises(ValueError, match='重复'):
        audit.analyze(path)


def test_rejects_unknown_label(tmp_path):
    path = make_case(tmp_path, ['单一电影', '也许是电影', '电视剧或剧集', '单一电影', '其他商品', '单一电影'])
    with pytest.raises(ValueError, match='无法识别'):
        audit.analyze(path)


def test_rejects_empty_labels(tmp_path):
    path = make_case(tmp_path, [''] * 6)
    with pytest.raises(ValueError, match='未读取到任何有效标注'):
        audit.analyze(path)


def test_insufficient_bounds_and_missing_stratum(tmp_path):
    path = make_case(tmp_path, ['单一电影', '证据不足', '证据不足', '证据不足', '证据不足', '证据不足'])
    audit.analyze(path)
    report = json.loads((tmp_path / 'audit.json').read_text(encoding='utf-8'))
    movie = report['strata']['confirmed_movie']
    assert movie['decisive'] == 1
    assert movie['movie_share_lower'] == 0.5
    assert movie['movie_share_upper'] == 1.0
    pending = report['pending']
    assert pending['all_strata_estimable'] is False
    assert pending['note']
    assert pending['control_totals']['pending_raw_reviews_known'] == 7_102_938
    lower, upper = pending['estimated_movie_products_bounds']
    assert lower <= pending['estimated_movie_products'] <= upper