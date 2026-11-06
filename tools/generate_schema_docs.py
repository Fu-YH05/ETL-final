"""Generate docs/ER图.md (Mermaid) and docs/字段字典.md from the LIVE compact schema.

Reads PostgreSQL catalogs (information_schema + pg_constraint + pg_description) from
the `etl` database, so the output always matches the schema the migration runner
actually produced — no SQL text parsing.  Read-only.
"""
import argparse
import sys

import psycopg
from psycopg.rows import dict_row

from etl.local_db import dsn

TYPE_REMAP = {'character varying': 'varchar', 'character': 'char',
              'timestamp with time zone': 'timestamptz', 'timestamp without time zone': 'timestamp'}


def format_type(data_type, numeric_precision, numeric_scale):
    base = TYPE_REMAP.get(data_type, data_type)
    if data_type in ('numeric', 'decimal') and numeric_precision is not None:
        base = f'{base}({numeric_precision}' + (f',{numeric_scale}' if numeric_scale else '') + ')'
    return base


def load(conn):
    tables = conn.execute("""
        SELECT table_name FROM information_schema.tables
        WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY table_name
    """).fetchall()
    columns = conn.execute("""
        SELECT table_name, column_name, data_type, is_nullable, column_default,
               numeric_precision, numeric_scale
        FROM information_schema.columns
        WHERE table_schema='public' ORDER BY table_name, ordinal_position
    """).fetchall()
    pks = conn.execute("""
        SELECT tc.table_name, kcu.column_name
        FROM information_schema.table_constraints tc
        JOIN information_schema.key_column_usage kcu
          ON tc.constraint_name=kcu.constraint_name AND tc.table_schema=kcu.table_schema
        WHERE tc.table_schema='public' AND tc.constraint_type='PRIMARY KEY'
    """).fetchall()
    fks = conn.execute("""
        SELECT tc.table_name, kcu.column_name,
               ccu.table_name AS target_table, ccu.column_name AS target_column
        FROM information_schema.table_constraints tc
        JOIN information_schema.key_column_usage kcu
          ON tc.constraint_name=kcu.constraint_name AND tc.table_schema=kcu.table_schema
        JOIN information_schema.constraint_column_usage ccu
          ON tc.constraint_name=ccu.constraint_name AND tc.table_schema=ccu.table_schema
        WHERE tc.table_schema='public' AND tc.constraint_type='FOREIGN KEY'
    """).fetchall()
    uniques = conn.execute("""
        SELECT tc.table_name, kcu.column_name, tc.constraint_name
        FROM information_schema.table_constraints tc
        JOIN information_schema.key_column_usage kcu
          ON tc.constraint_name=kcu.constraint_name AND tc.table_schema=kcu.table_schema
        WHERE tc.table_schema='public' AND tc.constraint_type='UNIQUE'
    """).fetchall()
    indexes = conn.execute("""
        SELECT tablename, indexname FROM pg_indexes WHERE schemaname='public' ORDER BY 1,2
    """).fetchall()
    comments = conn.execute("""
        SELECT c.relname AS table_name, a.attname AS column_name, d.description
        FROM pg_description d
        JOIN pg_class c ON c.oid=d.objoid
        JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum=d.objsubid
        WHERE d.objsubid > 0 ORDER BY 1,2
    """).fetchall()
    return dict(tables=[r['table_name'] for r in tables],
                columns={(r['table_name'], r['column_name']): r for r in columns},
                pks={(r['table_name'], r['column_name']) for r in pks},
                fks=[tuple(r[k] for k in ('table_name', 'column_name', 'target_table', 'target_column'))
                     for r in fks],
                uniques={r['constraint_name']: (r['table_name'], r['column_name']) for r in uniques},
                indexes=[(r['tablename'], r['indexname']) for r in indexes],
                comments={(r['table_name'], r['column_name']): r['description'] for r in comments})


def mermaid(schema):
    lines = ['# ER 图（compact 模式，由真实数据库目录生成）', '',
             '```mermaid', 'erDiagram']
    for table in schema['tables']:
        lines.append(f'  {table.upper()} {{')
        for (t, name), col in sorted(schema['columns'].items()):
            if t != table:
                continue
            kind = format_type(col['data_type'], col['numeric_precision'], col['numeric_scale'])
            key = 'PK' if (t, name) in schema['pks'] else ''
            lines.append(f'    {kind} {name} {key}'.rstrip())
        lines.append('  }')
        lines.append('')
    for table, column, target, target_col in sorted(schema['fks']):
        lines.append(f'  {table.upper()} }}o--|| {target.upper()} : "{column} → {target_col}"')
    lines.append('```')
    return '\n'.join(lines)


def dictionary(schema):
    lines = ['# 字段字典（compact 模式，由真实数据库目录生成）', '',
             f'共 {len(schema["tables"])} 张表。类型与约束来自运行中 `etl` 库的 information_schema / '
             'pg_constraint / pg_description；说明取自 SQL COMMENT。', '']
    for table in schema['tables']:
        lines.append(f'## {table}')
        lines.append('')
        lines.append('| 字段 | 类型 | 约束 | 说明 |')
        lines.append('|---|---|---|---|')
        for (t, name), col in sorted(schema['columns'].items()):
            if t != table:
                continue
            type_ = format_type(col['data_type'], col['numeric_precision'], col['numeric_scale'])
            constraint = []
            if (t, name) in schema['pks']:
                constraint.append('PK')
            if col['is_nullable'] == 'NO':
                constraint.append('NOT NULL')
            if col['column_default'] is not None:
                constraint.append('default')
            fk = next((f for f in schema['fks'] if f[0] == t and f[1] == name), None)
            if fk:
                constraint.append(f'→ {fk[2]}.{fk[3]}')
            comment = schema['comments'].get((t, name), '')
            lines.append(f'| {name} | {type_} | {", ".join(constraint)} | {comment} |')
        table_indexes = sorted({i for (tbl, i) in schema['indexes'] if tbl == table}
                               | {u for u, (tbl, _) in schema['uniques'].items() if tbl == table})
        if table_indexes:
            lines.append('')
            lines.append('索引：' + '；'.join(table_indexes))
        lines.append('')
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', default='etl')
    args = parser.parse_args()
    with psycopg.connect(dsn(args.database), autocommit=True, row_factory=dict_row) as conn:
        schema = load(conn)
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    (root / 'docs/ER图.md').write_text(mermaid(schema), encoding='utf-8')
    (root / 'docs/字段字典.md').write_text(dictionary(schema), encoding='utf-8')
    print(f'{len(schema["tables"])} tables -> docs/ER图.md + docs/字段字典.md')
    return 0


if __name__ == '__main__':
    sys.exit(main())
