"""执行计划模块的纯函数测试（不连接数据库）。"""
import pytest

from warehouse import plans
from warehouse.benchmark import Benchmark


def test_explain_rejects_queries_outside_allowlist():
    runner = Benchmark('etl', 'bulk_release_v3', 'data/warehouse-parquet')
    with pytest.raises(ValueError, match='未开放执行计划分析'):
        runner.explain('genres', {})


def test_postgres_walker_extracts_scans_and_times():
    node = {
        'Node Type': 'Hash Join', 'Join Type': 'Inner', 'Actual Rows': 100, 'Plan Rows': 90,
        'Total Cost': 12.5, 'Actual Total Time': 3.2,
        'Plans': [
            {'Node Type': 'Seq Scan', 'Relation Name': 'movie', 'Actual Rows': 40,
             'Plan Rows': 40, 'Total Cost': 2.0, 'Actual Total Time': 0.4},
            {'Node Type': 'Index Scan', 'Index Name': 'review_pkey', 'Actual Rows': 60,
             'Plan Rows': 60, 'Total Cost': 5.0, 'Actual Total Time': 1.1},
        ],
    }
    lines, summary = [], []
    plans._walk_postgres(node, 0, lines, summary)
    assert lines[0].startswith('Hash Join')
    assert [item['operator'] for item in summary] == ['Hash Join', 'Seq Scan', 'Index Scan']
    assert summary[1]['object'] == 'movie'
    assert summary[1]['actual_ms'] == 0.4
    assert any(item['scan'] for item in summary)


def test_neo4j_walker_reads_db_hits():
    plan = {'operatorType': 'ProduceResults', 'dbHits': 0, 'rows': 5, 'args': {},
            'children': [{'operatorType': 'NodeIndexSeek', 'dbHits': 12, 'rows': 5,
                          'args': {'Index': 'movie_title_key'}, 'children': []}]}
    lines, summary = [], []
    plans._walk_neo4j(plan, 0, lines, summary)
    assert summary[0]['operator'] == 'ProduceResults'
    assert summary[1]['db_hits'] == 12
    assert 'NodeIndexSeek' in lines[1]


def test_describe_reports_engine_specific_findings():
    payload = {'engines': {
        'postgres': {'index_used': False, 'seq_scan': True},
        'spark': {'shuffle': True, 'broadcast_join': True, 'pushed_filters': True},
        'neo4j': {'index_seek': True, 'expand': False},
    }}
    text = plans.describe(payload)
    assert '全表扫描' in text and 'Shuffle' in text and '索引查找' in text