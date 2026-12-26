"""新标题候选层的机器自检（不涉及人工标注）。

两项证据：
1. 双源一致性：同一 ASIN 同时被 2006 与 2023 覆盖时，分别匹配 IMDb，比较唯一作品 ID；
2. 评论正文演职员佐证：候选作品的主创/主演姓名是否出现在该商品的有效评论正文中，
   并与"换成相邻商品的作品姓名"做对照，估计偶然提及的基线，避免把巧合当命中。

只读：不写数据库任何业务表，不产生 confirmed。
"""
import argparse
import csv
import gzip
import json
import random
from collections import Counter, defaultdict
from pathlib import Path
import re

from psycopg import connect

from etl.enrich_catalog import BASICS
from etl.local_db import dsn

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / '.tmp/external_catalog_selfcheck_v2'
EVIDENCE = ROOT / '.tmp/external_catalog_v2'
PRODUCTS = EVIDENCE / 'new-title-products.csv'
RULE = 'external-catalog-selfcheck-v2'


def tsv_rows(path, wanted, key_index=0):
    with gzip.open(path, 'rt', encoding='utf-8', errors='replace', newline='') as stream:
        reader = csv.reader(stream, delimiter='\t', quoting=csv.QUOTE_NONE)
        next(reader)
        for values in reader:
            if values and values[key_index] in wanted:
                yield values


def load_products(path=PRODUCTS):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.DictReader(stream))
    for row in rows:
        row['valid_reviews'] = int(row['valid_reviews'] or 0)
        row['keys'] = [k for k in (row['keys'] or '').split(' | ') if k]
        row['candidate_tconsts'] = [t for t in (row['candidate_tconsts'] or '').split() if t]
    return rows


def dual_source_consistency(rows):
    dual = [row for row in rows if '2006+2023' in row['sources']]
    same_key = [row for row in dual if len(row['keys']) == 1]
    diff_key = [row for row in dual if len(row['keys']) > 1]
    if any('unique_tconst_2006' not in row or 'unique_tconst_2023' not in row for row in dual):
        raise ValueError('双源一致性需要 v2 逐源独立匹配明细，请先重新生成目录实验结果')
    same_work = [row for row in dual if row['unique_tconst_2006']
                 and row['unique_tconst_2006'] == row['unique_tconst_2023']]
    return dict(
        products_both_sources=len(dual),
        same_normalized_title=len(same_key),
        different_normalized_title=len(diff_key),
        same_work=len(same_work),
        same_work_rate=round(len(same_work) / len(dual), 6) if dual else None,
        same_strict_movie=sum(r['strict_status'] == 'unique_movie' for r in same_work),
        different_title_but_same_work=sum(len(r['keys']) > 1 for r in same_work),
        same_title_rate=round(len(same_key) / len(dual), 4) if dual else None,
        dual_sources_valid_reviews=sum(row['valid_reviews'] for row in dual),
    ), diff_key


def work_people(tconsts):
    """为主创/主演姓名建索引：导演 + 前 5 位演员。"""
    crew = BASICS.with_name('title.crew.tsv.gz')
    principals = BASICS.with_name('title.principals.tsv.gz')
    names_path = BASICS.with_name('name.basics.tsv.gz')
    directors = defaultdict(set)
    for values in tsv_rows(crew, tconsts):
        for person in values[1].split(','):
            if person.startswith('nm'):
                directors[values[0]].add(person)
    actors = defaultdict(set)
    for values in tsv_rows(principals, tconsts):
        if values[3] in ('actor', 'actress') and values[1].isdigit() and int(values[1]) <= 5:
            actors[values[0]].add(values[2])
    people = set().union(*directors.values(), *actors.values()) if directors or actors else set()
    name_of = {}
    for values in tsv_rows(names_path, people):
        name = values[1].casefold()
        if ' ' in name and len(name) >= 8:
            name_of[values[0]] = name
    by_work = {}
    for tconst in set(directors) | set(actors):
        labels = {name_of[p] for p in (directors.get(tconst, set()) | actors.get(tconst, set())) if p in name_of}
        if labels:
            by_work[tconst] = sorted(labels)
    return by_work


def sample_products(rows, top=150, randoms=250, seed=20261226):
    pool = [row for row in rows if row['strict_status'] == 'unique_movie' and row['imdb_tconst'] and row['valid_reviews'] > 0]
    pool.sort(key=lambda row: (-row['valid_reviews'], row['asin']))
    chosen = {row['asin']: row for row in pool[:top]}
    rest = [row for row in pool if row['asin'] not in chosen]
    random.Random(seed).shuffle(rest)
    for row in rest[:randoms]:
        chosen[row['asin']] = row
    return sorted(chosen.values(), key=lambda row: row['asin'])


def scan_mentions(conn, targets):
    """对每个商品流式扫描有效评论正文，同时评估真实姓名与对照姓名。"""
    asins = [row['asin'] for row in targets]
    truth = {row['asin']: row['names'] for row in targets}
    control = {row['asin']: row['control_names'] for row in targets}
    hit = Counter()
    seen = Counter()
    with conn.cursor(name='selfcheck_text') as cursor:
        cursor.itersize = 2000
        cursor.execute('''
            SELECT asin::text, left(coalesce(review_text,''), 4000)
            FROM raw_review
            WHERE asin = ANY(%s::char(10)[]) AND cardinality(validation_errors)=0
        ''', (asins,))
        for asin, text in cursor:
            if not text:
                continue
            body = text.casefold()
            seen[asin] += 1
            for label in truth[asin]:
                if label in body:
                    hit[(asin, 'true')] += 1
                    break
            for label in control[asin]:
                if label in body:
                    hit[(asin, 'control')] += 1
                    break
    return hit, seen


def run(db='etl', out=DEFAULT_OUT, products=PRODUCTS):
    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = load_products(Path(products))
    consistency, diff_rows = dual_source_consistency(rows)

    targets = sample_products(rows)
    tconsts = sorted({row['imdb_tconst'] for row in targets if row['imdb_tconst']})
    fingerprint = f"{len(tconsts)}:{tconsts[0] if tconsts else ''}:{tconsts[-1] if tconsts else ''}"
    cache = out_dir / 'people-cache.json'
    by_work = None
    if cache.exists():
        cached = json.loads(cache.read_text(encoding='utf-8'))
        if cached.get('fingerprint') == fingerprint:
            by_work = cached['by_work']
    if by_work is None:
        by_work = work_people(set(tconsts))
        cache.write_text(json.dumps(dict(fingerprint=fingerprint, by_work=by_work),
                                    ensure_ascii=False), encoding='utf-8')
    prepared = [row for row in targets if row['imdb_tconst'] in by_work]
    # 对照片段：用下一件商品的作品姓名作为对照
    for index, row in enumerate(prepared):
        row['names'] = by_work[row['imdb_tconst']]
        nxt = prepared[(index + 1) % len(prepared)]['imdb_tconst']
        row['control_names'] = by_work[nxt]

    def strata(row):
        if row['valid_reviews'] >= 100:
            return 'reviews_ge_100'
        if row['valid_reviews'] >= 10:
            return 'reviews_10_99'
        return 'reviews_lt_10'

    with connect(dsn(db)) as conn:
        hit, seen = scan_mentions(conn, prepared)

    detail = []
    for row in prepared:
        truth_hit = hit[(row['asin'], 'true')] > 0
        control_hit = hit[(row['asin'], 'control')] > 0
        detail.append(dict(
            asin=row['asin'], tconst=row['imdb_tconst'], imdb_title=row['imdb_title'],
            valid_reviews=row['valid_reviews'], scanned_reviews=seen[row['asin']],
            stratum=strata(row), truth_hit=truth_hit, control_hit=control_hit,
            truth_mentions=hit[(row['asin'], 'true')], control_mentions=hit[(row['asin'], 'control')],
            candidate_titles=row['candidate_titles'],
        ))
    total = len(detail)
    truth_rate = sum(1 for row in detail if row['truth_hit']) / total if total else None
    control_rate = sum(1 for row in detail if row['control_hit']) / total if total else None
    by_stratum = {}
    for key in ('reviews_ge_100', 'reviews_10_99', 'reviews_lt_10'):
        subset = [row for row in detail if row['stratum'] == key]
        if subset:
            by_stratum[key] = dict(
                products=len(subset),
                truth_hit_rate=round(sum(1 for row in subset if row['truth_hit']) / len(subset), 4),
                control_hit_rate=round(sum(1 for row in subset if row['control_hit']) / len(subset), 4),
            )
    summary = dict(
        rule_version=RULE,
        scope='只读自检：仅用双源一致性与评论正文演职员姓名佐证，不产生 confirmed，不替代人工查准率测量',
        source_file=Path(products).resolve().relative_to(ROOT).as_posix()
        if Path(products).resolve().is_relative_to(ROOT) else Path(products).name,
        dual_source=consistency,
        credit_check=dict(
            sampled_products=total,
            sampling='strict_status=unique_movie 中评论量前 150 + 随机 250（seed=20261226），仅保留能取到主创姓名的作品',
            truth_hit_products=sum(1 for row in detail if row['truth_hit']),
            control_hit_products=sum(1 for row in detail if row['control_hit']),
            truth_hit_rate=round(truth_rate, 4) if truth_rate is not None else None,
            control_hit_rate=round(control_rate, 4) if control_rate is not None else None,
            lift=round(truth_rate - control_rate, 4) if truth_rate is not None and control_rate is not None else None,
            by_stratum=by_stratum,
            scanned_reviews=sum(seen.values()),
        ),
        caveats=[
            '姓名出现在评论正文只说明"评论者提到过这位演职员"，不等于该商品就是对应作品；这是弱佐证，用于发现问题，不能作为确认依据。',
            '对照片段用相邻商品的作品姓名，量级反映偶然提及的基线。',
            '双源一致率衡量的是两个目录互相印证，不是正确性。',
        ],
    )
    (out_dir / 'selfcheck.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    with (out_dir / 'selfcheck-detail.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(detail[0]) if detail else [])
        writer.writeheader()
        writer.writerows(detail)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='新标题候选层机器自检')
    parser.add_argument('--db', default='etl')
    parser.add_argument('--out', default=DEFAULT_OUT)
    parser.add_argument('--products', type=Path, default=PRODUCTS)
    args = parser.parse_args()
    run(args.db, args.out, args.products)
