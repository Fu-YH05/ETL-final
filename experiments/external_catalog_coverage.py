"""外部商品目录补全实验（2026-12-26）。

只读实验：不修改 public.product_edition、不修改 bulk_release_v3，不写入 confirmed，
不改动任何已发布快照。新增标题只作为"候选标题证据"，全部仍需 IMDb 匹配与人工复核。

流程：
1. 从数据库复算待确认层（pending + untitled_not_inspected）与 143,264 个无候选标题商品；
2. 解析 2006 SNAP 全量目录与 2023 Amazon Reviews 元数据，按 ASIN 求交集；
3. 新增标题统一走 IMDb 主标题匹配，按 电影 / TV / 电影与TV冲突 / 多作品歧义 / 零匹配 分列；
4. 统计新增商品、标题覆盖评论、电影候选评论、新增唯一评论身份；
5. 输出四数据源对照表与联合去重结果，附来源校验值与运行参数。
"""
import argparse
import csv
import gzip
import hashlib
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
import re
import textwrap
from uuid import NAMESPACE_URL, uuid5

from psycopg import connect

from etl.classify_products import MOVIE_TYPES, SERIES_TYPES
from etl.enrich_catalog import BASICS, imdb_candidates, title_parts
from etl.local_db import dsn

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / '.tmp/external_catalog_v2'
TITLES = ROOT / 'data/reports/bulk/titles.json'
CATALOG_2006 = ROOT / 'data/external/amazon2006_meta.txt.gz'
CATALOG_2023 = ROOT / 'data/external/amazon2023_meta_Movies_and_TV.jsonl'
RULE = 'external-catalog-probe-v2'
MAX_YEAR = 2013

POPULATION_SQL = '''
SELECT pe.product_id::text,
       count(r.record_no)::bigint AS raw_reviews,
       count(r.record_no) FILTER (WHERE cardinality(r.validation_errors)=0)::bigint AS valid_reviews
FROM product_edition pe
LEFT JOIN raw_review r ON r.asin=pe.product_id::char(10)
WHERE pe.classification='pending'
  AND coalesce(pe.classification_evidence->>'basis','')='untitled_not_inspected'
GROUP BY pe.product_id
ORDER BY pe.product_id
'''

# PostgreSQL diagnostic only. The published increments use offline-python-v1.
IDENTITY_SQL = """jsonb_build_array(
    NULLIF(r.reviewer_id, ''), r.text_norm_hash, r.review_time_unix, r.score,
    CASE WHEN NULLIF(r.reviewer_id, '') IS NULL OR r.text_norm_hash IS NULL
         THEN jsonb_build_array(r.source_file_id, r.record_no) END)"""


def sha256_file(path, block=1024 * 1024):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(block), b''):
            digest.update(chunk)
    return digest.hexdigest()


def evidence(path):
    """读取项目下载器写入的校验值证据。"""
    side = Path(str(path) + '.download.json')
    if side.exists():
        return json.loads(side.read_text(encoding='utf-8'))
    return {}


def load_population(conn, titles_path=TITLES):
    rows = conn.execute(POPULATION_SQL).fetchall()
    titles = json.loads(Path(titles_path).read_text(encoding='utf-8'))
    population = {}
    for asin, raw, valid in rows:
        entries = titles.get(asin, [])
        population[asin] = dict(
            asin=asin, raw_reviews=int(raw), valid_reviews=int(valid),
            has_catalog_title=bool(entries),
            versions=sorted({entry.get('version') for entry in entries if entry.get('version')}),
            keys=sorted({entry['key'] for entry in entries if entry.get('key')}),
        )
    return population


def parse_2006(path, wanted):
    """解析 SNAP 2006 amazon-meta 文本块格式，只保留目标 ASIN。"""
    hits = defaultdict(list)
    stats = Counter()
    current = {}
    with gzip.open(path, 'rt', encoding='utf-8', errors='replace', newline='') as stream:
        for line_no, line in enumerate(stream, 1):
            stripped = line.strip()
            if line.startswith('Id:'):
                if current.get('asin'):
                    stats['products'] += 1
                    stats['with_title'] += 1 if current.get('title') else 0
                    if current['asin'] in wanted and current.get('title'):
                        hits[current['asin']].append(current)
                current = {'line_no': line_no}
            elif line.startswith('ASIN:'):
                current['asin'] = line.split(':', 1)[1].strip()
            elif stripped.startswith('title:'):
                current['title'] = stripped.split(':', 1)[1].strip()
            elif stripped.startswith('group:'):
                current['group'] = stripped.split(':', 1)[1].strip()
    if current.get('asin'):
        stats['products'] += 1
        stats['with_title'] += 1 if current.get('title') else 0
        if current['asin'] in wanted and current.get('title'):
            hits[current['asin']].append(current)
    by_asin = {}
    for asin, records in hits.items():
        record = max(records, key=lambda row: len(row.get('title') or ''))
        by_asin[asin] = dict(
            title=record['title'].strip(),
            group=record.get('group') or '',
            line_no=record['line_no'],
            source='snap2006',
        )
    return by_asin, stats, hits


def parse_2023(path, wanted):
    """流式解析 2023 元数据（裸 JSONL，非 gzip 容器），按 asin 与 parent_asin 双向匹配。"""
    by_asin = {}
    by_parent = defaultdict(list)
    stats = Counter()
    categories = Counter()
    with Path(path).open('r', encoding='utf-8', errors='replace') as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                continue
            stats['items'] += 1
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                stats['invalid_json'] += 1
                continue
            title = row.get('title')
            if not isinstance(title, str) or not title.strip():
                stats['items_without_title'] += 1
                continue
            stats['items_with_title'] += 1
            categories[row.get('main_category') or ''] += 1
            asin, parent = row.get('asin'), row.get('parent_asin')
            payload = dict(title=title.strip(), group=row.get('main_category') or '',
                           line_no=line_no, source='amazon2023', parent_asin=parent, asin=asin)
            if asin in wanted and asin not in by_asin:
                by_asin[asin] = dict(payload, match='asin')
            if parent and parent in wanted:
                by_parent[parent].append(payload)
    stats['main_category_top'] = categories.most_common(8)
    return by_asin, by_parent, stats


def merge_titles(asin, records):
    """同一 ASIN 多来源标题合并；返回去重后的候选标题与规范化键。"""
    merged = []
    seen = set()
    for record in records:
        key = title_parts(record['title'])[1]
        if not key or (key, record['source']) in seen:
            continue
        seen.add((key, record['source']))
        merged.append(dict(record, key=key))
    return merged


STRICT_TV = {'tvSeries', 'tvMiniSeries'}
NOISE = re.compile(
    r'\b(gift|set|pack|combo|digital|copy|edition|includes|widescreen|fullscreen|'
    r'disc|blu|ray|dvd|vhs|ultimate|special|anniversary|collector|collectors|'
    r'remastered|bonus|footage|unrated|collection|box)\b')
SERIES_LIKE = re.compile(
    r'\b(?:seasons?|episodes?|complete[\s-]+series|tv[\s-]+series|mini[\s-]*series|s\d{1,2}e\d{1,3})\b',
    re.I)


def relaxed_keys(key):
    """去掉尾部版本/媒质噪声词，用于估计"零匹配里还能救回多少"，不进入主口径。"""
    tokens = key.split()
    variants = set()
    while tokens and NOISE.fullmatch(tokens[-1]):
        tokens = tokens[:-1]
        if tokens:
            variants.add(' '.join(tokens))
    return variants


def classify(entries, matches, works):
    """按项目既有口径把候选标题收敛结果分成电影 / TV / 冲突 / 歧义 / 零匹配。

    关键口径：TV 证据只取 tvSeries/tvMiniSeries；tvEpisode 的单集名与片名大量同名，
    不能作为 TV 证据，否则 Cars、Iron Man 这类电影会被误判为电影与 TV 冲突。
    """
    movie_ids, series_ids, episode_ids, other_ids = set(), set(), set(), set()
    year_conflict = False
    for entry in entries:
        years = set(entry.get('years') or [])
        for tconst in matches.get(entry['key'], {}):
            work = works.get(tconst)
            if not work:
                continue
            if years and work['year'] is not None and work['year'] not in years:
                year_conflict = True
                continue
            kind = work['kind']
            if kind in MOVIE_TYPES:
                movie_ids.add(tconst)
            elif kind in STRICT_TV:
                series_ids.add(tconst)
            elif kind == 'tvEpisode':
                episode_ids.add(tconst)
            else:
                other_ids.add(tconst)
    strict_movie = {t for t in movie_ids if works[t]['kind'] == 'movie'}
    if movie_ids and series_ids:
        status = 'movie_series_conflict'
    elif len(movie_ids) == 1:
        status = 'unique_movie'
    elif len(movie_ids) > 1:
        status = 'multi_movie_ambiguous'
    elif len(series_ids) == 1:
        status = 'unique_tv'
    elif len(series_ids) > 1:
        status = 'multi_tv_ambiguous'
    elif episode_ids or other_ids:
        status = 'episode_or_other_only'
    else:
        status = 'zero_match'
    candidates = movie_ids | series_ids | episode_ids | other_ids
    series_like = any(SERIES_LIKE.search(e.get('raw_title') or e.get('title') or e['key'])
                      for e in entries)
    if year_conflict:
        strict_status = 'year_conflict'
    elif series_like:
        strict_status = 'series_marker'
    elif not strict_movie:
        strict_status = 'no_strict_movie'
    elif series_ids:
        strict_status = 'movie_series_conflict'
    elif len(candidates) != 1:
        strict_status = 'ambiguous'
    else:
        strict_status = 'unique_movie'
    return dict(
        status=status,
        strict_status=strict_status,
        series_like=series_like,
        unique_tconst=next(iter(candidates)) if len(candidates) == 1 and not year_conflict else '',
        candidate_tconsts=sorted(candidates),
        movie_tconsts=sorted(movie_ids),
        series_tconsts=sorted(series_ids),
        episode_tconsts=sorted(episode_ids),
        other_tconsts=sorted(other_ids),
        strict_movie_tconsts=sorted(strict_movie),
        year_conflict=year_conflict,
    )


def match_product(entries, matches, works):
    """共享 IMDb 索引，逐源独立判定。放宽后缀只作诊断，不能填充原始字段。"""
    verdict = classify(entries, matches, works)
    by_source = {}
    for version in ('2006', '2023'):
        subset = [e for e in entries if e['version'] == version]
        if subset:
            by_source[version] = classify(subset, matches, works)
    relaxed = ''
    if verdict['status'] == 'zero_match':
        variants = {k for e in entries for k in relaxed_keys(e['key'])}
        relaxed = classify([dict(key=k) for k in sorted(variants)], matches, works)['status']
    return verdict, by_source, relaxed


def review_metrics(conn, asins, status_of):
    """评论覆盖与唯一评论身份；全部在数据库内计算，便于复算。"""
    result = {}
    if not asins:
        return result, []
    conn.execute('CREATE TEMP TABLE IF NOT EXISTS probe_asin(asin text PRIMARY KEY, status text)')
    conn.execute('TRUNCATE probe_asin')
    with conn.cursor() as cursor:
        cursor.executemany('INSERT INTO probe_asin(asin,status) VALUES (%s,%s)',
                           [(asin, status_of.get(asin, '')) for asin in asins])
    movie_status = ('unique_movie',)
    sql_scope = f'''
        SELECT count(*) AS valid_reviews,
               count(*) FILTER (WHERE p.status = ANY(%s)) AS movie_candidate_reviews,
               count(DISTINCT {IDENTITY_SQL}) AS unique_identities,
               count(DISTINCT {IDENTITY_SQL}) FILTER (WHERE p.status = ANY(%s)) AS movie_unique_identities
        FROM raw_review r
        JOIN probe_asin p ON p.asin = r.asin::text
        WHERE cardinality(r.validation_errors)=0
    '''
    scope = conn.execute(sql_scope, (list(movie_status), list(movie_status))).fetchone()
    result.update(valid_reviews=scope[0], movie_candidate_reviews=scope[1],
                  unique_identities=scope[2], movie_unique_identities=scope[3])

    sql_new_identity = f'''
        WITH pool AS (
            SELECT DISTINCT {IDENTITY_SQL} AS identity
            FROM raw_review r JOIN product_edition pe ON pe.product_id::text = r.asin::text
            WHERE pe.classification = %s AND cardinality(r.validation_errors)=0
        ), target AS (
            SELECT DISTINCT {IDENTITY_SQL} AS identity
            FROM raw_review r JOIN probe_asin p ON p.asin = r.asin::text
            WHERE cardinality(r.validation_errors)=0 AND p.status = ANY(%s)
        )
        SELECT count(*) AS identities,
               count(*) FILTER (WHERE t.identity NOT IN (SELECT identity FROM pool)) AS new_identities
        FROM target t
    '''
    movie_pool = conn.execute(sql_new_identity, ('movie', list(movie_status))).fetchone()
    result.update(movie_identities=movie_pool[0], new_vs_movie_pool=movie_pool[1])
    sql_classified = f'''
        WITH pool AS (
            SELECT DISTINCT {IDENTITY_SQL} AS identity
            FROM raw_review r JOIN product_edition pe ON pe.product_id::text = r.asin::text
            WHERE pe.classification IN ('movie','series','boxset') AND cardinality(r.validation_errors)=0
        ), target AS (
            SELECT DISTINCT {IDENTITY_SQL} AS identity
            FROM raw_review r JOIN probe_asin p ON p.asin = r.asin::text
            WHERE cardinality(r.validation_errors)=0 AND p.status = ANY(%s)
        )
        SELECT count(*) AS identities,
               count(*) FILTER (WHERE t.identity NOT IN (SELECT identity FROM pool)) AS new_identities
        FROM target t
    '''
    classified = conn.execute(sql_classified, (list(movie_status),)).fetchone()
    result.update(classified_identities=classified[0], new_vs_classified_pool=classified[1])
    return result, [textwrap.dedent(POPULATION_SQL), textwrap.dedent(sql_scope),
                    textwrap.dedent(sql_new_identity), textwrap.dedent(sql_classified)]


def add_matching_summary(summary, rows):
    # 只对唯一作品归类，避免把歧义行重复分配给多种类型。
    summary['imdb_matching']['unique_work_type_products'] = dict(Counter(
        r['imdb_kind'] for r in rows if r['imdb_tconst']))
    for version in ('2006', '2023', 'joint'):
        suffix = '' if version == 'joint' else '_' + version
        subset = [r for r in rows if r['status' + suffix]]
        counts = Counter(r['status' + suffix] for r in subset)
        strict = [r for r in subset if r['strict_status' + suffix] == 'unique_movie']
        section = summary['imdb_matching'] if not suffix else summary['per_source'][version]
        section.update(
            status_counts=dict(counts),
            strict_status_counts=dict(Counter(r['strict_status' + suffix] for r in subset)),
            strict_movie_products=len(strict),
            strict_movie_valid_reviews=sum(r['valid_reviews'] for r in strict),
            strict_movie_works=len({r['unique_tconst' + suffix] if suffix else r['imdb_tconst']
                                    for r in strict}),
        )
        if suffix:
            section.update(new_products_with_normalized_key=len(subset),
                           new_products_with_any_imdb_candidate=len(subset) - counts['zero_match'],
                           new_products_unique_movie=len(strict))
    summary['imdb_matching']['rule'] = (
        'status 为历史宽口径诊断。电影候选仅取 strict_status=unique_movie，'
        '要求唯一作品且类型为 movie，无年份冲突或剧集标志。放宽匹配不参与。')


def write_comparison(out, summary):
    sources = summary['per_source']
    joint = summary['joint']
    matching = summary['imdb_matching']
    sections = [sources['2006'], sources['2023'], matching]
    with (out / 'source-comparison.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['指标', '2014 目录', '2018 目录', '2006 SNAP', '2023 Reviews',
                         '联合（2006∪2023）', '四源并集（2014∪2018∪2006∪2023）'])
        writer.writerow(['命中待确认商品数', *(sources[v]['hits']['products']
                         for v in ('2014', '2018', '2006', '2023')),
                         joint.get('hits_union_2006_2023', '—'), joint['hits_union_all_sources']])
        for label, field, union in [('新增标题商品数', 'new_products', 'new_products_union'),
                                    ('新增标题覆盖有效评论', 'new_valid_reviews', 'new_valid_reviews_union')]:
            writer.writerow([label, 0, 0, sources['2006'][field], sources['2023'][field], joint[union], '—'])
        for label, field in [('严格电影候选商品', 'strict_movie_products'),
                             ('严格电影候选有效评论（未跨商品去重）', 'strict_movie_valid_reviews')]:
            writer.writerow([label, '—', '—', *(section[field] for section in sections), '—'])
        for label, field in [('唯一电影', 'unique_movie'), ('唯一 TV', 'unique_tv'),
                             ('电影与 TV 冲突', 'movie_series_conflict'),
                             ('多电影歧义', 'multi_movie_ambiguous'), ('多 TV 歧义', 'multi_tv_ambiguous'),
                             ('仅单集或其他类型', 'episode_or_other_only'), ('零匹配', 'zero_match')]:
            writer.writerow(['宽口径诊断·' + label, '—', '—',
                             *(section['status_counts'].get(field, 0) for section in sections), '—'])
        for label, count in [('放宽后缀后唯一电影（仅诊断）', matching['relaxed_recovery'].get('unique_movie', 0)),
                             ('标题含剧集标志', matching['series_like_products']),
                             ('跨源规范化标题不同', joint['new_products_title_conflict_across_sources'])]:
            writer.writerow([label, '—', '—', '—', '—', count, '—'])


def write_products(out, detail_rows):
    with (out / 'new-title-products.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        fields = ['asin', 'sources', 'catalog_year_conflict', 'status', 'strict_status',
                  'relaxed_status', 'series_like',
                  'candidate_titles', 'keys', 'imdb_tconst', 'imdb_title', 'imdb_kind', 'imdb_year',
                  'candidate_tconsts', 'raw_reviews', 'valid_reviews']
        if any('parent_conflict_records' in row for row in detail_rows):
            fields.append('parent_conflict_records')
        fields.extend(f'{field}_{version}' for version in ('2006', '2023')
                      for field in ('status', 'strict_status', 'unique_tconst'))
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(sorted(detail_rows, key=lambda row: -row['valid_reviews']))


def match_catalogs(population, no_title, snap_2006, snap_2023, parent_2023):
    # 2023 目录按 parent_asin 匹配，不推断子商品映射
    parent_hits = {}
    conflicts = {}
    for asin, records in parent_2023.items():
        if asin in snap_2023 or not records:
            continue
        signatures = {(key, tuple(sorted(years)), bool(SERIES_LIKE.search(row['title'])))
                      for row in records for _, key, years in [title_parts(row['title'])]}
        if len(signatures) > 1:
            conflicts[asin] = records
            parent_hits[asin] = records
        else:
            parent_hits[asin] = records[:1]

    def hits_for(asin):
        records = []
        if asin in snap_2006:
            records.append(dict(snap_2006[asin], version='2006'))
        if asin in snap_2023:
            records.append(dict(snap_2023[asin], version='2023'))
        elif asin in parent_hits:
            records.extend(dict(row, version='2023') for row in parent_hits[asin])
        return records

    new_title_asins = [a for a in no_title if hits_for(a)]
    merged = {}
    keys = set()
    relax_of = {}
    for asin in new_title_asins:
        entries = []
        for record in hits_for(asin):
            title, key, years = title_parts(record['title'])
            if not key:
                continue
            entries.append(dict(title=title, key=key, years=sorted(years),
                                source=record['source'], version=record['version'],
                                group=record.get('group') or '', line_no=record['line_no'],
                                raw_title=record['title']))
            keys.add(key)
            relax_of.setdefault(asin, set()).update(relaxed_keys(key))
        if entries:
            merged[asin] = entries
    matched = set(merged)
    relaxed_all = set().union(*relax_of.values()) if relax_of else set()

    basics = BASICS if Path(BASICS).is_absolute() else ROOT / BASICS
    print(json.dumps({'stage': 'imdb_scan', 'keys': len(keys), 'relaxed_keys': len(relaxed_all)}), flush=True)
    matches, works = imdb_candidates(basics, keys | relaxed_all, set()) if keys else ({}, {})
    print(json.dumps({'stage': 'imdb_done', 'matched_keys': len(matches),
                      'works': len(works)}), flush=True)

    detail_rows = []
    for asin in sorted(matched):
        verdict, sources, relaxed_status = match_product(merged[asin], matches, works)
        if asin in conflicts:
            for result in (verdict, sources.get('2023', {})):
                result.update(status='parent_title_conflict', strict_status='parent_title_conflict',
                              unique_tconst='')
            relaxed_status = ''
        source_fields = {}
        for version in ('2006', '2023'):
            source = sources.get(version, {})
            for field in ('status', 'strict_status', 'unique_tconst'):
                source_fields[f'{field}_{version}'] = source.get(field, '')
        top = works.get(verdict['unique_tconst'])
        detail_rows.append(dict(
            asin=asin, valid_reviews=population[asin]['valid_reviews'],
            raw_reviews=population[asin]['raw_reviews'], status=verdict['status'],
            strict_status=verdict['strict_status'],
            relaxed_status=relaxed_status, **source_fields,
            series_like=verdict['series_like'],
            candidate_titles=' | '.join(entry['title'] for entry in merged[asin]),
            sources='+'.join(sorted({entry['version'] for entry in merged[asin]})),
            keys=' | '.join(sorted({entry['key'] for entry in merged[asin]})),
            catalog_year_conflict=verdict['year_conflict'],
            imdb_tconst='' if not top else top['tconst'],
            imdb_title='' if not top else top['title'],
            imdb_kind='' if not top else top['kind'],
            imdb_year='' if not top else top['year'],
            candidate_tconsts=' '.join(verdict['candidate_tconsts']),
        ))
        if asin in conflicts:
            detail_rows[-1]['parent_conflict_records'] = json.dumps(conflicts[asin], ensure_ascii=False)

    return detail_rows, len(works)



def run(db='etl', out_dir=DEFAULT_OUT):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    produced_at = datetime.now(timezone.utc).isoformat()

    with connect(dsn(db), autocommit=True) as conn:
        population = load_population(conn)
        no_title = {a for a, row in population.items() if not row['has_catalog_title']}
        with_title = {a for a, row in population.items() if row['has_catalog_title']}
        print(json.dumps({'stage': 'population', 'products': len(population),
                          'with_title': len(with_title), 'no_title': len(no_title)}), flush=True)

        snap_2006, stats_2006, _ = parse_2006(CATALOG_2006, set(population))
        print(json.dumps({'stage': 'snap2006', 'items': stats_2006.get('products'),
                          'target_hits': len(snap_2006)}), flush=True)
        snap_2023, parent_2023, stats_2023 = parse_2023(CATALOG_2023, set(population))
        print(json.dumps({'stage': 'amazon2023', 'items': stats_2023.get('items'),
                          'target_hits': len(snap_2023),
                          'parent_hits': len(parent_2023)}), flush=True)
        conn.commit()

        detail_rows, works_considered = match_catalogs(population, no_title, snap_2006, snap_2023, parent_2023)
        parent_hits = parent_2023
        matched = {r['asin'] for r in detail_rows}
        status_of = {r['asin']: r['status'] for r in detail_rows}
        strict_of = {r['asin']: r['strict_status'] for r in detail_rows}
        unique_movie_tconst = {r['asin']: r['imdb_tconst'] for r in detail_rows
                               if r['strict_status'] == 'unique_movie'}
        relaxed_recover = Counter(r['relaxed_status'] for r in detail_rows if r['relaxed_status'])
        series_like = {r['asin'] for r in detail_rows if r['series_like']}
        metrics, sql_seen = review_metrics(conn, sorted(matched), strict_of)
        print(json.dumps({'stage': 'review_metrics', **{k: str(v) for k, v in metrics.items()}}), flush=True)
        snapshot_ids = {row[0] for row in conn.execute(
            'SELECT movie_id::text FROM wh_bulk_release_v3.movie').fetchall()}
        unique_movie_works = set(unique_movie_tconst.values())
        snapshot_works = {tconst for tconst in unique_movie_works
                          if str(uuid5(NAMESPACE_URL, f'imdb:{tconst}')) in snapshot_ids}

    # 四数据源对照：2014/2018 来自既有候选标题文件，2006/2023 为本轮实测
    def counts(asin_set):
        subset = [population[a] for a in asin_set]
        return dict(products=len(subset), valid_reviews=sum(row['valid_reviews'] for row in subset),
                    raw_reviews=sum(row['raw_reviews'] for row in subset))

    hit_2014 = {a for a in with_title if '2014' in population[a]['versions']}
    hit_2018 = {a for a in with_title if '2018' in population[a]['versions']}
    hit_2006 = {a for a in population if a in snap_2006}
    hit_2023 = {a for a in population if a in snap_2023 or a in parent_hits}
    new_2006 = {a for a in no_title if a in snap_2006}
    new_2023 = {a for a in no_title if a in snap_2023 or a in parent_hits}
    new_2023_parent = {a for a in no_title if a not in snap_2023 and a in parent_hits}
    union_new = new_2006 | new_2023

    status_counts = Counter(status_of.values())
    valid_by_status = Counter()
    for asin, status in status_of.items():
        valid_by_status[status] += population[asin]['valid_reviews']

    conflict_asins = [r['asin'] for r in detail_rows if ' | ' in r['keys']]

    summary = dict(
        generated_at=produced_at,
        rule_version=RULE,
        scope='只读实验：pending + untitled_not_inspected；未修改 public / bulk_release_v3；不写入 confirmed',
        params=dict(max_year=MAX_YEAR, movie_types=sorted(MOVIE_TYPES),
                    series_types=sorted(SERIES_TYPES),
                    tv_evidence_types=sorted(STRICT_TV),
                    tv_evidence_note='TV 证据只取 tvSeries/tvMiniSeries；宽口径忽略单集同名，严格候选排除所有同名作品歧义',
                    identity_rule='postgres-probe-v2: reviewer_id, text_norm_hash, review_time_unix, score; '
                                  'missing reviewer/hash isolated by source_file_id and record_no. '
                                  'Diagnostic only, separate from offline-python-v1.',
                    title_normalization='etl.enrich_catalog.title_parts + etl.parse_reviews.norm'),
        sources={
            '2014': dict(path='data/external/amazon2014.gz', role='既有候选标题（已入 V3 判定链路）'),
            '2018': dict(path='data/external/ucsd2018_movies_metadata.json.gz', role='既有候选标题（已入 V3 判定链路）'),
            '2006': dict(path='data/external/amazon2006_meta.txt.gz', size_bytes=CATALOG_2006.stat().st_size,
                         sha256=sha256_file(CATALOG_2006),
                         url=evidence(CATALOG_2006).get('url'),
                         last_modified=evidence(CATALOG_2006).get('last_modified'),
                         role='本轮新增：历史 DVD/VHS 标题补充'),
            '2023': dict(path='data/external/amazon2023_meta_Movies_and_TV.jsonl', size_bytes=CATALOG_2023.stat().st_size,
                         sha256=sha256_file(CATALOG_2023),
                         url=evidence(CATALOG_2023).get('url'),
                         container='plain JSONL（非 gzip；HTTP Range 可独立取用）',
                         role='本轮新增：asin/parent_asin → title'),
        },
        population=dict(
            pending_untitled_products=len(population),
            pending_untitled_valid_reviews=sum(row['valid_reviews'] for row in population.values()),
            with_old_catalog_title=len(with_title),
            no_old_catalog_title=len(no_title),
            no_old_catalog_title_valid_reviews=sum(population[a]['valid_reviews'] for a in no_title),
        ),
        catalog_stats=dict(
            snap2006=dict(items=stats_2006.get('products', 0),
                          items_with_title=stats_2006.get('with_title', 0),
                          target_asin_hits=len(snap_2006)),
            amazon2023=dict(items=stats_2023.get('items', 0),
                            items_with_title=stats_2023.get('items_with_title', 0),
                            items_without_title=stats_2023.get('items_without_title', 0),
                            invalid_json=stats_2023.get('invalid_json', 0),
                            main_category_top=stats_2023.get('main_category_top', []),
                            target_asin_hits=len(snap_2023),
                            target_parent_asin_hits=len(parent_hits)),
        ),
        per_source={
            '2014': dict(hits=counts(hit_2014), new_products=0, new_valid_reviews=0),
            '2018': dict(hits=counts(hit_2018), new_products=0, new_valid_reviews=0),
            '2006': dict(hits=counts(hit_2006), new_products=len(new_2006),
                         new_valid_reviews=sum(population[a]['valid_reviews'] for a in new_2006),
                         new_group_top=Counter(snap_2006[a].get('group') or '' for a in new_2006).most_common(8)),
            '2023': dict(hits=counts(hit_2023), new_products=len(new_2023),
                         new_valid_reviews=sum(population[a]['valid_reviews'] for a in new_2023),
                         new_via_parent_asin=len(new_2023_parent),
                         new_group_top=Counter(
                             (snap_2023.get(a) or (parent_hits[a][0] if a in parent_hits else {})).get('group') or ''
                             for a in new_2023).most_common(8)),
        },
        joint=dict(
            new_products_union=len(union_new),
            new_valid_reviews_union=sum(population[a]['valid_reviews'] for a in union_new),
            overlap_2006_2023=len(new_2006 & new_2023),
            only_2006=len(new_2006 - new_2023),
            only_2023=len(new_2023 - new_2006),
            new_products_with_normalized_key=len(matched),
            new_products_title_conflict_across_sources=len(conflict_asins),
            hits_union_2006_2023=len(hit_2006 | hit_2023),
            hits_union_all_sources=len(hit_2006 | hit_2023 | hit_2014 | hit_2018),
        ),
        imdb_matching=dict(
            products=len(matched),
            status_counts=dict(status_counts),
            status_valid_reviews=dict(valid_by_status),
            works_considered=works_considered,
            strict_movie_products=sum(1 for value in strict_of.values() if value == 'unique_movie'),
            unique_movie_works=len(unique_movie_works),
            unique_movie_works_in_snapshot=len(unique_movie_works & snapshot_works),
            unique_movie_works_new=len(unique_movie_works - snapshot_works),
            series_like_products=len(series_like),
            relaxed_recovery=dict(relaxed_recover),
            relaxed_note='仅用于估计"零匹配中因版本后缀未剥离而可回收的量"，不进入主状态，不作为确认依据',
        ),
        review_metrics=metrics,
        conversion_rate_reference=dict(
            note='历史 T1 主标题口径：9,806 / 88,559 = 11.07%；含 title.akas：10,806 / 88,559 = 12.20%',
            source='docs/evidence/analysis/classification-coverage-analysis.json + v4-candidate-summary.json',
            denominator=88559,
            t1_primary_products=9806,
            t1_akas_products=10806,
            t1_primary_rate=round(9806 / 88559, 4),
            t1_akas_rate=round(10806 / 88559, 4),
        ),
        sql=sql_seen,
        caveats=[
            '新增标题仅是候选证据，不构成 confirmed；只有 strict_status=unique_movie 进入电影候选统计。',
            '2006 目录无 IMDb 类型信息，TV 过滤完全依赖 IMDb titleType 与年份约束。',
            '2023 元数据含 Prime Video 数字商品，物理 DVD ASIN 覆盖率需按实测结果解读。',
            '同 ASIN 多来源标题冲突时保留全部候选，不做择优覆盖。',
        ],
    )

    add_matching_summary(summary, detail_rows)
    (out / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    write_comparison(out, summary)
    write_products(out, detail_rows)
    print(json.dumps({
        'new_products_union': len(union_new),
        'new_2023': len(new_2023), 'new_2006': len(new_2006),
        'new_products_with_normalized_key': len(matched),
        'status_counts': dict(status_counts),
        'metrics': metrics,
        'out': str(out),
    }, ensure_ascii=False, indent=2))
    return summary


def replay_summary(previous, rows):
    """仅沿用历史目录命中总数及原始评论量，不沿用任何作品判定或去重增量。"""
    from experiments.external_catalog_selfcheck import dual_source_consistency

    joint = {k: previous['joint'][k] for k in (
        'hits_union_all_sources', 'new_products_union', 'new_valid_reviews_union',
        'overlap_2006_2023', 'only_2006', 'only_2023')}
    if (len(rows) != joint['new_products_union']
            or sum(r['valid_reviews'] for r in rows) != joint['new_valid_reviews_union']):
        raise ValueError('离线复算商品或评论数与原始清单不符')
    dual, _ = dual_source_consistency(rows)
    if dual['products_both_sources'] != joint['overlap_2006_2023']:
        raise ValueError('离线复算双源覆盖数与原始清单不符')
    joint['new_products_title_conflict_across_sources'] = dual['different_normalized_title']
    summary = dict(
        rule_version=RULE,
        scope='离线复算。沿用原始清单商品、评论数和各目录覆盖总数。两新目录全体待确认商品并集未知。'
              '没有执行跨 ASIN 去重或修改正式分类。双源同一作品数除以全部双源商品数，不代表查准率。',
        per_source={v: {k: section[k] for k in ('hits', 'new_products', 'new_valid_reviews')}
                    for v, section in previous['per_source'].items()},
        joint=joint, dual_source=dual,
        imdb_matching=dict(
            products=len(rows),
            series_like_products=sum(r['series_like'] in (True, 'True') for r in rows),
            relaxed_recovery=dict(Counter(r['relaxed_status'] for r in rows if r['relaxed_status']))))
    add_matching_summary(summary, rows)
    return summary


def replay(previous_dir, out):
    """复用归档的 ASIN 及评论计数，重新读取两个商品目录和 IMDb，无需数据库。"""
    from experiments.external_catalog_selfcheck import load_products

    if previous_dir.resolve() == out.resolve():
        raise ValueError('复算结果必须与原始证据分目录保存')
    previous = json.loads((previous_dir / 'summary.json').read_text(encoding='utf-8'))
    with (previous_dir / 'new-title-products.csv').open(encoding='utf-8-sig', newline='') as stream:
        population = {r['asin']: {k: int(r[k]) for k in ('raw_reviews', 'valid_reviews')}
                      for r in csv.DictReader(stream)}
    wanted = set(population)
    snap, _, _ = parse_2006(CATALOG_2006, wanted)
    direct, parents, _ = parse_2023(CATALOG_2023, wanted)
    rows, _ = match_catalogs(population, wanted, snap, direct, parents)
    out.mkdir(parents=True, exist_ok=True)
    write_products(out, rows)
    summary = replay_summary(previous, load_products(out / 'new-title-products.csv'))
    write_comparison(out, summary)
    (out / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n',
                                      encoding='utf-8')
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description='外部商品目录补全实验（只读）')
    parser.add_argument('--db', default='etl')
    parser.add_argument('--replay', type=Path, help='从旧证据目录离线重算，不连接数据库')
    parser.add_argument('--out', default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    if args.replay:
        replay(args.replay, Path(args.out))
    else:
        run(args.db, args.out)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
