"""Build an isolated V4 primary-title T1 candidate layer.

This is a read-only analysis of the compact ETL database.  It writes only to
the separate ``v4_candidate`` schema and report files; it never changes the
frozen ``bulk_release_v3`` snapshot or the production classification tables.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import uuid

from psycopg import connect
from psycopg.types.json import Jsonb

from etl.local_db import dsn

ROOT = Path(__file__).resolve().parents[1]
TITLES = ROOT / 'data/reports/bulk/titles.json'
MATCHES = ROOT / 'data/reports/bulk/matches.json'
WORKS = ROOT / 'data/reports/bulk/works.json'
RULE = 'v4-t1-primary-v1'
SCHEMA = 'v4_candidate'


def movie_id_for(tconst):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f'imdb:{tconst}'))


def candidate_tconsts(entries, matches, works):
    found = set()
    year_evidence = False
    for entry in entries:
        years = entry.get('years') or []
        for tconst in matches.get(entry['key'], []):
            work = works.get(tconst)
            if not work or work.get('kind') != 'movie':
                continue
            year = work.get('year')
            if year is not None and year > 2013:
                continue
            if years and year not in years:
                continue
            found.add(tconst)
            if years and year in years:
                year_evidence = True
    return found, year_evidence


def ensure_schema(conn):
    conn.execute(f'CREATE SCHEMA IF NOT EXISTS {SCHEMA}')
    conn.execute(f'DROP TABLE IF EXISTS {SCHEMA}.product_classification')
    conn.execute(f'DROP TABLE IF EXISTS {SCHEMA}.movie_candidate')
    conn.execute(f'''
        CREATE TABLE {SCHEMA}.product_classification (
            asin text PRIMARY KEY,
            classification text NOT NULL,
            entity_match_status text NOT NULL,
            tier text NOT NULL,
            tconst text,
            movie_id text,
            imdb_title text,
            imdb_year integer,
            raw_reviews bigint NOT NULL,
            valid_reviews bigint NOT NULL,
            candidate_titles jsonb NOT NULL DEFAULT '[]'::jsonb,
            candidate_tconsts jsonb NOT NULL DEFAULT '[]'::jsonb,
            evidence jsonb NOT NULL DEFAULT '{{}}'::jsonb,
            rule_version text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        )
    ''')
    conn.execute(f'''
        CREATE TABLE {SCHEMA}.movie_candidate (
            tconst text PRIMARY KEY,
            movie_id text NOT NULL,
            title text,
            year integer,
            in_snapshot boolean NOT NULL,
            candidate_products integer NOT NULL,
            candidate_valid_reviews bigint NOT NULL
        )
    ''')
    conn.execute(f'CREATE INDEX v4_product_status_idx ON {SCHEMA}.product_classification(classification, entity_match_status, tier)')
    conn.execute(f'CREATE INDEX v4_product_tconst_idx ON {SCHEMA}.product_classification(tconst)')
    conn.execute(f'CREATE INDEX v4_movie_in_snapshot_idx ON {SCHEMA}.movie_candidate(in_snapshot)')


def build(database='etl', titles_path=TITLES, matches_path=MATCHES, works_path=WORKS):
    titles = json.loads(Path(titles_path).read_text(encoding='utf-8'))
    matches = json.loads(Path(matches_path).read_text(encoding='utf-8'))
    works = json.loads(Path(works_path).read_text(encoding='utf-8'))
    with connect(dsn(database), autocommit=True) as conn:
        ensure_schema(conn)
        rows = conn.execute('''
            SELECT pe.product_id,
                   count(r.record_no)::bigint AS raw_reviews,
                   count(r.record_no) FILTER (WHERE cardinality(r.validation_errors)=0)::bigint AS valid_reviews
            FROM product_edition pe
            LEFT JOIN raw_review r ON r.asin=pe.product_id::char(10)
            WHERE pe.classification='pending'
              AND coalesce(pe.classification_evidence->>'basis','')='untitled_not_inspected'
            GROUP BY pe.product_id
            ORDER BY pe.product_id
        ''').fetchall()
        snapshot_movies = {row[0] for row in conn.execute(
            'SELECT movie_id FROM wh_bulk_release_v3.movie').fetchall()}
        records = []
        unique_title = []
        counts = Counter()
        works_agg = defaultdict(lambda: dict(products=0, valid_reviews=0))
        for asin, raw_reviews, valid_reviews in rows:
            entries = titles.get(asin, [])
            candidate_ids, year_evidence = candidate_tconsts(entries, matches, works)
            candidate_titles = sorted({entry.get('title', '') for entry in entries if entry.get('title')})
            candidate_years = sorted({year for entry in entries for year in (entry.get('years') or [])})
            evidence = dict(
                candidate_titles=candidate_titles,
                candidate_years=candidate_years,
                versions=sorted({entry.get('version', '') for entry in entries if entry.get('version')}),
            )
            if len(candidate_ids) == 1:
                tconst = next(iter(candidate_ids))
                work = works[tconst]
                movie_id = movie_id_for(tconst)
                tier = 'A' if year_evidence else 'B'
                classification = 'movie'
                status = 'high_confidence' if year_evidence else 'candidate'
                unique_title.append((asin, tconst, movie_id, work, raw_reviews, valid_reviews, tier))
                works_agg[tconst]['products'] += 1
                works_agg[tconst]['valid_reviews'] += valid_reviews
            elif len(candidate_ids) > 1:
                tconst = None
                movie_id = None
                tier = 'C'
                classification = 'movie'
                status = 'ambiguous'
            else:
                tconst = None
                movie_id = None
                tier = 'E'
                classification = 'pending'
                status = 'unresolved'
            counts[(classification, status, tier)] += 1
            records.append((asin, classification, status, tier, tconst, movie_id,
                            works.get(tconst, {}).get('title') if tconst else None,
                            works.get(tconst, {}).get('year') if tconst else None,
                            raw_reviews, valid_reviews,
                            Jsonb(candidate_titles), Jsonb(sorted(candidate_ids)),
                            Jsonb(evidence), RULE))
        with conn.cursor() as cursor:
            cursor.executemany(f'''
                INSERT INTO {SCHEMA}.product_classification
                    (asin, classification, entity_match_status, tier, tconst, movie_id,
                     imdb_title, imdb_year, raw_reviews, valid_reviews,
                     candidate_titles, candidate_tconsts, evidence, rule_version)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ''', records)
            cursor.executemany(f'''
                INSERT INTO {SCHEMA}.movie_candidate
                    (tconst, movie_id, title, year, in_snapshot, candidate_products, candidate_valid_reviews)
                VALUES (%s,%s,%s,%s,%s,%s,%s)
            ''', [
                (tconst, movie_id_for(tconst), work.get('title'), work.get('year'),
                 movie_id_for(tconst) in snapshot_movies,
                 works_agg[tconst]['products'], works_agg[tconst]['valid_reviews'])
                for tconst, work in ((t, works[t]) for t in works_agg)
            ])
        current_movie_products = conn.execute(
            "SELECT count(*) FROM product_edition WHERE classification='movie'").fetchone()[0]
        current_movie_valid = conn.execute('''
            SELECT count(r.record_no) FROM product_edition pe
            JOIN raw_review r ON r.asin=pe.product_id::char(10)
            WHERE pe.classification='movie' AND cardinality(r.validation_errors)=0
        ''').fetchone()[0]
        current_movies = conn.execute('SELECT count(*) FROM wh_bulk_release_v3.movie').fetchone()[0]
        high_products = sum(1 for row in records if row[2] == 'high_confidence')
        high_valid = sum(row[9] for row in records if row[2] == 'high_confidence')
        candidate_products = sum(1 for row in records if row[2] == 'candidate')
        candidate_valid = sum(row[9] for row in records if row[2] == 'candidate')
        ambiguous_products = sum(1 for row in records if row[2] == 'ambiguous')
        ambiguous_valid = sum(row[9] for row in records if row[2] == 'ambiguous')
        unresolved_products = sum(1 for row in records if row[2] == 'unresolved')
        unresolved_valid = sum(row[9] for row in records if row[2] == 'unresolved')
        unique_products = high_products + candidate_products
        unique_valid = high_valid + candidate_valid
        unique_works = len(works_agg)
        in_snapshot = sum(1 for t in works_agg if movie_id_for(t) in snapshot_movies)
        new_works = unique_works - in_snapshot
    summary = dict(
        generated_at=datetime.now(timezone.utc).isoformat(),
        rule_version=RULE,
        scope='pending + untitled_not_inspected，IMDb titleType=movie，年份<=2013；仅主标题匹配，未含 title.akas 别名扩展',
        pending_products=len(rows),
        current=dict(movie_products=current_movie_products, movie_entities=current_movies,
                     movie_valid_reviews=current_movie_valid),
        unique_title_candidates=dict(
            unique_products=unique_products,
            unique_works=unique_works,
            works_in_snapshot=in_snapshot,
            new_works=new_works,
            unique_valid_reviews=unique_valid,
            high_confidence_products=high_products,
            high_confidence_valid_reviews=high_valid,
            candidate_products=candidate_products,
            candidate_valid_reviews=candidate_valid,
            ambiguous_products=ambiguous_products,
            ambiguous_valid_reviews=ambiguous_valid,
            unresolved_products=unresolved_products,
            unresolved_valid_reviews=unresolved_valid,
            tiers=dict(Counter(row[6] for row in unique_title)),
            counts_by_status={f'{k[0]}/{k[1]}/{k[2]}': v for k, v in sorted(counts.items())},
        ),
        analysis_reference=dict(
            products=9801, works=9272, works_in_snapshot=523, new_works=8749,
            valid_reviews=143871,
            note='docs/evidence/analysis/classification-coverage-analysis.json 的 primary 结果；本脚本独立复算为 9,806 个商品、9,277 部作品，差异 5 个商品，需按边缘规则人工确认。',
        ),
        conditional_projection=dict(
            movie_products=current_movie_products + unique_products,
            movie_entities=current_movies + new_works,
            movie_valid_reviews=current_movie_valid + unique_valid,
            label='仅当全部唯一标题候选都通过验证时成立；当前没有新增人工确认电影',
        ),
        notes=[
            '本表位于独立 schema v4_candidate，未修改 public.product_edition 或 bulk_release_v3。',
            'entity_match_status=high_confidence 表示唯一匹配且有年份证据；candidate 表示仅标题唯一；ambiguous 表示多个候选；unresolved 表示无候选。',
            'classification=movie 只是电影类候选；只有独立人工复核后才能写成 confirmed。当前没有新增 confirmed 商品。',
            'classification 与实体匹配分开：movie 可以是 high_confidence/candidate/ambiguous，pending 可以是 unresolved。',
            'title.akas 别名扩展尚未纳入本脚本；参考分析中的 10,806/159,395 为含别名结果。',
        ],
    )
    return summary, unique_title


def write_reports(summary, unique_title, directory='data/reports/v4-candidates'):
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    (target / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    with (target / 'v4-candidate-unique-title.csv').open('w', encoding='utf-8-sig', newline='') as handle:
        import csv
        writer = csv.writer(handle)
        writer.writerow(['asin', 'tconst', 'movie_id', 'title', 'year', 'tier', 'raw_reviews', 'valid_reviews'])
        for asin, tconst, movie_id, work, raw_reviews, valid_reviews, tier in unique_title:
            writer.writerow([asin, tconst, movie_id, work.get('title'), work.get('year'), tier, raw_reviews, valid_reviews])
    with (target / 'v4-candidate-high-confidence.csv').open('w', encoding='utf-8-sig', newline='') as handle:
        import csv
        writer = csv.writer(handle)
        writer.writerow(['asin', 'tconst', 'movie_id', 'title', 'year', 'tier', 'raw_reviews', 'valid_reviews'])
        for row in unique_title:
            if row[6] == 'A':
                asin, tconst, movie_id, work, raw_reviews, valid_reviews, tier = row
                writer.writerow([asin, tconst, movie_id, work.get('title'), work.get('year'),
                                 tier, raw_reviews, valid_reviews])
    return target


def main(argv=None):
    parser = argparse.ArgumentParser(description='构建 V4 主标题 T1 候选层（独立 schema）')
    parser.add_argument('--database', default='etl')
    parser.add_argument('--titles', default=str(TITLES))
    parser.add_argument('--matches', default=str(MATCHES))
    parser.add_argument('--works', default=str(WORKS))
    parser.add_argument('--output', default='data/reports/v4-candidates')
    args = parser.parse_args(argv)
    summary, unique_title = build(args.database, args.titles, args.matches, args.works)
    target = write_reports(summary, unique_title, args.output)
    print(json.dumps(dict(output=str(target),
                          unique_products=summary['unique_title_candidates']['unique_products'],
                          unique_works=summary['unique_title_candidates']['unique_works'],
                          unique_valid_reviews=summary['unique_title_candidates']['unique_valid_reviews']),
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
