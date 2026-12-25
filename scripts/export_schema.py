"""导出分析快照的独立 Schema 契约文件。

用途：课程交付要求"分布式文件系统存储模型（schema 定义文件）"，而字段定义此前
只存在于 Python 常量中。本脚本以快照常量为唯一来源，结合数据库中实际的列类型、
可空性与主键，生成 `warehouse/schema/` 下的逐表契约与总表索引，供 HDFS/Parquet
读取方、报告与测试共同引用，避免手工维护第二套定义后长期漂移。

一致性由 `tests/test_schema_contract.py` 校验：契约文件必须与实际快照列完全一致。
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from psycopg import connect

from etl.local_db import dsn
from warehouse import release, snapshot

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / 'warehouse' / 'schema'
DEFAULT_SNAPSHOT = 'bulk_release_v3'

SPARK_TYPES = {'': 'string', 'i': 'int', 'l': 'long', 'b': 'boolean', 'd': 'decimal'}

META = {
    'movie': {'grain': '一行一部电影作品', 'primary_key': ['movie_id'],
              'source': 'public.movie（IMDb 作品层）',
              'description': '作品维度，含年份与北美院线上映的月、季度、星期派生列'},
    'edition': {'grain': '一行一个 Amazon 商品版本', 'primary_key': ['product_id'],
                'source': 'public.product_edition',
                'description': '版本维度，连接作品与评论；classification 为电影/剧集/合集/非电影/待确认'},
    'page': {'grain': '一行一条商品—网页关联', 'primary_key': ['product_id', 'page_url'],
             'source': 'public.page_evidence',
             'description': 'Amazon 商品网页证据，未采集到的版本不写行'},
    'credit': {'grain': '一行一个作品—人员—角色', 'primary_key': ['movie_id', 'person_id', 'role'],
               'source': 'public.credit',
               'description': '演职员桥表，role 区分导演与演员'},
    'genre': {'grain': '一行一个作品—类型', 'primary_key': ['movie_id', 'genre'],
              'source': 'public.genre',
              'description': '作品类型桥表'},
    'review': {'grain': '一行一条逻辑评论（去重后）', 'primary_key': ['review_id'],
               'source': 'public.raw_review + public.review_mapping',
               'description': '评论事实表，body_sentiment 为正文情感标签'},
    'movie_stats': {'grain': '一行一部作品的评论聚合', 'primary_key': ['movie_id'],
                    'source': 'review 表按 movie_id 聚合',
                    'description': '预聚合宽表，用于避免大表 Join'},
    'classification': {'grain': '一行一个商品分类', 'primary_key': ['classification'],
                       'source': 'edition 表按 classification 聚合',
                       'description': '分类分布汇总，供覆盖率查询直接读取'},
    'dim_date': {'grain': '一行一个自然日', 'primary_key': ['date_key'],
                 'source': '由上映日期派生生成',
                 'description': '日期维度，date_key 为 YYYYMMDD 整数'},
    'movie_release_event': {'grain': '一行一次上映事件', 'primary_key': ['release_event_id'],
                            'source': 'Wikidata（IMDb ID 对齐）+ IMDb 发行信息',
                            'description': '保留地区、精度与冲突证据，不改写为推断日期'},
    'movie_release_selection': {'grain': '一行一个作品的一条口径选择', 'primary_key': ['movie_id', 'rule'],
                                'source': '由 movie_release_event 按规则推导',
                                'description': '主口径与非主口径的取值，含 date_precision 与证据引用'},
}


def parse_spec(spec):
    columns = []
    for token in spec.split():
        name, _, hint = token.partition(':')
        columns.append({'name': name, 'type': SPARK_TYPES[hint]})
    return columns


def collect_specs():
    specs = {}
    for table, spec in snapshot.TABLES.items():
        specs[table] = parse_spec(spec)
    for table, spec in release.TABLES.items():
        specs[table] = parse_spec(spec)
    return specs


def live_columns(conn, schema, table):
    rows = conn.execute('''
        SELECT column_name, data_type, is_nullable
        FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s
        ORDER BY ordinal_position
    ''', (schema, table)).fetchall()
    if not rows:
        raise SystemExit(f'快照中缺少表 {schema}.{table}')
    return [{'name': name, 'pg_type': data_type, 'nullable': nullable == 'YES'}
            for name, data_type, nullable in rows]


def build(snapshot_name=DEFAULT_SNAPSHOT):
    schema = snapshot.schema_name(snapshot_name)
    specs = collect_specs()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    files = []
    with connect(dsn('etl', allow_override=False), autocommit=True) as conn:
        manifest = conn.execute(
            f'SELECT document FROM {schema}.snapshot_manifest').fetchone()[0]
        for table, spec_columns in specs.items():
            actual = live_columns(conn, schema, table)
            contract_names = [c['name'] for c in spec_columns]
            actual_names = [c['name'] for c in actual]
            if contract_names != actual_names:
                raise SystemExit(
                    f'{table} 契约与实际列不一致\n契约: {contract_names}\n实际: {actual_names}')
            count = conn.execute(f'SELECT count(*) FROM {schema}.{table}').fetchone()[0]
            types = {c['name']: c['pg_type'] for c in actual}
            nullable = {c['name']: c['nullable'] for c in actual}
            meta = META.get(table, {})
            document = {
                'table': table,
                'schema': schema,
                'snapshot': snapshot_name,
                'version': manifest['version'],
                'format': 'parquet',
                'grain': meta.get('grain'),
                'primary_key': meta.get('primary_key'),
                'source': meta.get('source'),
                'description': meta.get('description'),
                'row_count': count,
                'columns': [
                    {
                        'name': column['name'],
                        'type': column['type'],
                        'postgres_type': types.get(column['name']),
                        'nullable': nullable.get(column['name']),
                    }
                    for column in spec_columns
                ],
            }
            path = OUT_DIR / f'{table}.schema.json'
            path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding='utf-8')
            files.append({
                'table': table, 'file': path.name, 'columns': len(document['columns']),
                'row_count': count, 'primary_key': meta.get('primary_key'),
            })

    index = {
        'snapshot': snapshot_name,
        'schema': schema,
        'version': manifest['version'],
        'token': manifest.get('token'),
        'generated_from': 'warehouse/snapshot.py + warehouse/release.py + information_schema',
        'files': files,
    }
    (OUT_DIR / 'warehouse-schema.json').write_text(
        json.dumps(index, ensure_ascii=False, indent=2), encoding='utf-8')
    (OUT_DIR / 'README.md').write_text(
        '# 分析快照 Schema 契约\n\n'
        f'快照：`{snapshot_name}`（schema `{schema}`，version {manifest["version"]}）\n\n'
        '每个 `.schema.json` 描述一张表：粒度、业务主键、数据来源、每列的类型与可空性。\n'
        '字段顺序与类型以 `warehouse/snapshot.py`、`warehouse/release.py` 为唯一来源，\n'
        '由 `scripts/export_schema.py` 导出，并由 `tests/test_schema_contract.py` 校验一致性。\n\n'
        '| 表 | 粒度 | 主键 | 行数 | 列数 |\n'
        '|---|---|---|---:|---:|\n'
        + '\n'.join(
            f"| {item['table']} | {META.get(item['table'], {}).get('grain', '')} | "
            f"{', '.join(item['primary_key'] or [])} | {item['row_count']:,} | {item['columns']} |"
            for item in files)
        + '\n',
        encoding='utf-8')
    print(json.dumps({'out': str(OUT_DIR), 'tables': len(files),
                      'token': manifest.get('token')}, ensure_ascii=False))


if __name__ == '__main__':
    build(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_SNAPSHOT)