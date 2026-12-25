"""Schema 契约一致性：契约文件必须与实际快照列、代码常量三方一致。"""
import json
from pathlib import Path

import pytest
from psycopg import OperationalError, connect

from etl.local_db import dsn
from warehouse import release, snapshot

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_DIR = ROOT / 'warehouse' / 'schema'
INDEX = SCHEMA_DIR / 'warehouse-schema.json'
SPARK_TYPES = {'': 'string', 'i': 'int', 'l': 'long', 'b': 'boolean', 'd': 'decimal'}


def spec_columns(spec):
    columns = []
    for token in spec.split():
        name, _, hint = token.partition(':')
        columns.append((name, SPARK_TYPES[hint]))
    return columns


def all_specs():
    specs = {table: spec_columns(spec) for table, spec in snapshot.TABLES.items()}
    specs.update({table: spec_columns(spec) for table, spec in release.TABLES.items()})
    return specs


def load_contracts():
    index = json.loads(INDEX.read_text(encoding='utf-8'))
    return index, {item['table']: json.loads((SCHEMA_DIR / item['file']).read_text(encoding='utf-8'))
                   for item in index['files']}


def test_contract_files_cover_all_tables():
    index, contracts = load_contracts()
    assert len(index['files']) == 11
    assert set(contracts) == set(all_specs())
    for item in index['files']:
        assert (SCHEMA_DIR / item['file']).exists()
        assert item['primary_key']


def test_contract_matches_code_constants():
    _, contracts = load_contracts()
    for table, expected in all_specs().items():
        actual = [(column['name'], column['type']) for column in contracts[table]['columns']]
        assert actual == expected, table


def test_contract_matches_live_snapshot():
    _, contracts = load_contracts()
    schema = snapshot.schema_name('bulk_release_v3')
    try:
        conn = connect(dsn('etl', allow_override=False), connect_timeout=5, autocommit=True)
    except OperationalError:
        pytest.skip('数据库不可用，跳过实库校验')
    with conn:
        for table, contract in contracts.items():
            rows = conn.execute('''
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position
            ''', (schema, table)).fetchall()
            assert [row[0] for row in rows] == [c['name'] for c in contract['columns']], table
            count = conn.execute(f'SELECT count(*) FROM {schema}.{table}').fetchone()[0]
            assert count > 0, table