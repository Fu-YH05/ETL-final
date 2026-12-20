"""命令行入口：采集、离线重建与验收检查。"""
import argparse
import json
import sys
from pathlib import Path

from . import RULE_VERSION
from .collect import collect, package
from .quality import check, issues
from .report import build, export_reference, refresh_manifest, write


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m etl.release', description='电影上映日期证据流水线')
    sub = parser.add_subparsers(dest='action', required=True)
    gather = sub.add_parser('collect', help='从 Wikidata 采集 P577 语句')
    gather.add_argument('directory')
    gather.add_argument('--tconst', help='tconst 清单文件，每行一个；省略时读取数据库')
    pack = sub.add_parser('package', help='把采集目录打包为可离线构建的归档')
    pack.add_argument('directory')
    pack.add_argument('--mapping', help='movie_id → tconst 的 JSON 文件；省略时读取数据库')
    ref = sub.add_parser('reference', help='从 v2 快照导出精简参考数据')
    ref.add_argument('target')
    ref.add_argument('--exchange', default='data/warehouse-exchange/bulk_20261215_v2')
    rebuild = sub.add_parser('build', help='从归档离线重建规范化结果')
    rebuild.add_argument('--archive', default='docs/evidence/release/full-20261220')
    rebuild.add_argument('--out', default='.tmp/release-normalized')
    rebuild.add_argument('--exchange', default='data/warehouse-exchange/bulk_20261215_v2')
    rebuild.add_argument('--locations', default='docs/evidence/release/normalized-v3/locations.json',
                         help='地点实体缓存；离线重建时必须已存在')
    rebuild.add_argument('--offline', action='store_true', help='禁止访问 Wikidata')
    rebuild.add_argument('--reference', default='',
                         help='精简参考数据（电影年份与评论数）；省略时读取 v2 快照导出')
    args = parser.parse_args(argv)

    if args.action == 'collect':
        if args.tconst:
            tconsts = [line.strip() for line in open(args.tconst, encoding='utf-8') if line.strip()]
        else:
            from etl.local_db import dsn
            import psycopg
            with psycopg.connect(dsn('etl'), connect_timeout=10) as conn:
                tconsts = [value for (value,) in conn.execute(
                    "SELECT normalized_value FROM field_assertion WHERE field_name='imdb_tconst'")]
        print(collect(tconsts, args.directory), flush=True)
        return 0

    if args.action == 'package':
        if args.mapping:
            mapping = json.loads(Path(args.mapping).read_text(encoding='utf-8'))
        else:
            from etl.local_db import dsn
            import psycopg
            with psycopg.connect(dsn('etl'), connect_timeout=10) as conn:
                mapping = {movie_id: tconst for movie_id, tconst in conn.execute(
                    "SELECT entity_id, normalized_value FROM field_assertion "
                    "WHERE field_name='imdb_tconst'")}
        print(package(args.directory, mapping), flush=True)
        return 0

    if args.action == 'reference':
        print(export_reference(args.exchange, args.target), flush=True)
        return 0

    if args.action == 'build':
        summary, events, selection, locations = build(args.archive, args.out, args.exchange,
                                                      args.locations, args.offline, args.reference or None)
        write(args.out, summary, events, selection, locations)
        results = check(events, selection, summary)
        (Path(args.out) / 'quality.json').write_text(
            json.dumps(dict(rule_version=RULE_VERSION, checks=results), ensure_ascii=False, indent=2),
            encoding='utf-8')
        refresh_manifest(args.out)
        print(json.dumps(dict(summary={key: summary[key] for key in
                                      ('movies', 'movies_with_events', 'precision_movies',
                                       'selection_rules', 'review_weighted', 'conflicts',
                                       'weekday_total', 'month_total', 'quarter_total',
                                       'location_types', 'ambiguous_movies')},
                              failures=issues(results)), ensure_ascii=False, indent=2))
        return 0 if not issues(results) else 1
    return 2


if __name__ == '__main__':
    sys.exit(main())