import argparse
import hashlib
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from psycopg import connect, sql

from etl.local_db import dsn


DDL = Path(__file__).resolve().parents[1] / 'sql/warehouse_snapshot.sql'
VERSION = 1
# A trailing :i or :l denotes a Spark integer or long. Unmarked columns are strings.
TABLES = {
    'movie': 'movie_id title title_key release_year:i',
    'edition': ('product_id movie_id title title_key classification media_format publication_date '
                'publication_precision publication_year:i publication_month:i publication_quarter:i '
                'publication_weekday:i crawl_status'),
    'page': 'product_id page_url',
    'credit': 'movie_id person_id person_name role',
    'genre': 'movie_id genre',
    'review': ('review_id movie_id product_id source_file_id:i record_no:i reviewer_id profile_name '
               'helpful_votes:i total_votes:i score_tenths:i review_time_unix:l summary review_text'),
    'movie_stats': 'movie_id review_count:l scored_count:l score_sum:l positive_count:l',
    'classification': 'classification product_count:l raw_review_count:l',
}


def schema_name(snapshot):
    if not re.fullmatch(r'[a-z][a-z0-9_]{0,39}', snapshot):
        raise ValueError('快照名须以小写字母开头，最多 40 个小写字母、数字或下划线')
    return f'wh_{snapshot}'


def attach(conn, snapshot):
    conn.execute(sql.SQL('SET search_path TO {}, pg_catalog').format(sql.Identifier(schema_name(snapshot))))


def manifest(conn):
    result = conn.execute('SELECT document FROM snapshot_manifest').fetchone()
    if result is None or result[0].get('version') != VERSION:
        raise ValueError('不支持此分析快照版本')
    return result[0]


def build(database, snapshot):
    with connect(dsn(database), connect_timeout=5) as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
        if conn.execute("SELECT 1 FROM public.schema_version WHERE version='compact-006'").fetchone() is None:
            raise ValueError('分析快照要求 compact-006 及评论去重映射')
        conn.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(schema_name(snapshot))))
        attach(conn, snapshot)
        conn.execute("SET LOCAL DateStyle TO 'ISO, YMD'")
        conn.execute(DDL.read_text(encoding='utf-8'))
        counts = {table: conn.execute(sql.SQL('SELECT count(*) FROM {}').format(sql.Identifier(table))).fetchone()[0]
                  for table in TABLES}
        sources = conn.execute('SELECT sha256, parser_version FROM public.source_file_version ORDER BY sha256').fetchall()
        metadata = dict(snapshot=snapshot, token=str(uuid4()), version=VERSION, counts=counts,
                        sources=[dict(sha256=sha, parser_version=parser) for sha, parser in sources],
                        created_at=conn.execute('SELECT now()').fetchone()[0].isoformat())
        conn.execute('CREATE TABLE snapshot_manifest (document jsonb NOT NULL)')
        conn.execute('INSERT INTO snapshot_manifest VALUES (%s::jsonb)', (json.dumps(metadata),))
    return metadata


def export(database, snapshot, root):
    schema_name(snapshot)
    root = Path(root).resolve()
    target = root / snapshot
    if target.exists():
        raise FileExistsError(target)
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=f'.{snapshot}-', dir=root) as temp:
        staging = Path(temp) / 'snapshot'
        staging.mkdir()
        with connect(dsn(database), connect_timeout=5) as conn:
            conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            attach(conn, snapshot)
            metadata = manifest(conn)
            metadata['sha256'] = {}
            for table in TABLES:
                digest = hashlib.sha256()
                count = 0
                with conn.cursor(name=f'export_{table}') as cursor, (staging / f'{table}.jsonl').open('wb') as handle:
                    cursor.execute(sql.SQL('SELECT row_to_json(t)::text FROM {} t').format(sql.Identifier(table)))
                    for (record,) in cursor:
                        line = (record + '\n').encode('utf-8')
                        handle.write(line)
                        digest.update(line)
                        count += 1
                if count != metadata['counts'][table]:
                    raise ValueError(f'{table} row count differs from manifest')
                metadata['sha256'][table] = digest.hexdigest()
        (staging / 'manifest.json').write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding='utf-8')
        staging.rename(target)
    return target


def read_exchange(root, snapshot):
    schema_name(snapshot)
    path = Path(root) / snapshot
    metadata = json.loads((path / 'manifest.json').read_text(encoding='utf-8'))
    if metadata['snapshot'] != snapshot or metadata['version'] != VERSION:
        raise ValueError('导出目录中的快照名或版本不匹配')
    for table in TABLES:
        digest = hashlib.sha256()
        with (path / f'{table}.jsonl').open('rb') as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b''):
                digest.update(block)
        if digest.hexdigest() != metadata['sha256'][table]:
            raise ValueError(f'交换文件校验失败 {table}')
    return path, metadata


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='从 compact ETL 构建和导出电影分析快照')
    parser.add_argument('action', choices=('build', 'export'))
    parser.add_argument('snapshot')
    parser.add_argument('--database', default='etl')
    parser.add_argument('--exchange', default='data/warehouse-exchange')
    args = parser.parse_args()
    if args.action == 'build':
        print(json.dumps(build(args.database, args.snapshot), ensure_ascii=False, indent=2))
    else:
        print(export(args.database, args.snapshot, args.exchange))
